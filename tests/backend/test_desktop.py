"""Window matching, sway command building, OSK signals, and the extension endpoints."""
import json
import signal

import pytest
from aiohttp.test_utils import TestClient, TestServer

from amber import settings
from amber.backend import wm
from amber.backend.app import create_app
from amber.backend.camilla import MockCamilla
from amber.backend.controller import Controller
from amber.backend.mpd import MockMpd



def win(i, app_id, **kw):
    return {"id": i, "type": "con", "app_id": app_id, "pid": 100 + i, "nodes": [], "floating_nodes": [], **kw}


TREE = {"id": 1, "type": "root", "nodes": [{"id": 2, "type": "output", "nodes": [
    {"id": 3, "type": "workspace", "nodes": [win(10, "chrome-127.0.0.1__-Default", name="AMBER")], "floating_nodes": []},
    {"id": 4, "type": "workspace", "nodes": [], "floating_nodes": [win(11, "chrome-open.spotify.com__-Default")]},
    {"id": 5, "type": "workspace", "nodes": [], "floating_nodes": []},
    {"id": 6, "type": "workspace", "nodes": [{"id": 12, "type": "con", "pid": 7, "app_id": None, "nodes": [], "floating_nodes": [],
                                              "window_properties": {"class": "SomeX11"}}], "floating_nodes": []},
]}], "floating_nodes": []}
D = settings.load_defaults()["apps"]


def test_find_windows_by_default_patterns():
    assert [w["con_id"] for w in wm.find_windows(TREE, D["shell"]["app_id"])] == [10]
    assert [w["con_id"] for w in wm.find_windows(TREE, D["spotify"]["app_id"])] == [11]
    assert wm.find_windows(TREE, D["youtube"]["app_id"]) == []
    assert wm.find_windows(TREE, "SomeX11")[0]["con_id"] == 12       # XWayland class fallback
    assert sorted(wm.app_ids(TREE)) == ["SomeX11", "chrome-127.0.0.1__-Default", "chrome-open.spotify.com__-Default"]


def test_focus_commands():
    assert wm.focus_commands(11, "2") == ["[con_id=11] move container to workspace 2",
                                          "[con_id=11] fullscreen enable", "[con_id=11] focus"]
    assert wm.focus_commands(10, "1", fullscreen=False)[-1] == "[con_id=10] focus"


def test_osk_signals():
    assert wm.osk_signal("hide") == signal.SIGUSR1 and wm.osk_signal("show") == signal.SIGUSR2
    assert wm.osk_signal("toggle") == signal.SIGRTMIN
    with pytest.raises(ValueError):
        wm.osk_signal("explode")


@pytest.mark.asyncio
async def test_sway_launch_focuses_existing_else_execs(monkeypatch):
    sent = []
    sway = wm.Sway(lambda: None)

    async def msg(*a, timeout=5.0):
        sent.append(a)
        return json.dumps(TREE) if a[0] == "-t" else ""
    monkeypatch.setattr(sway, "msg", msg)
    assert await sway.launch("chromium.sh --app=x", D["spotify"]["app_id"], "2")
    assert ("exec", "chromium.sh --app=x") not in sent and ("[con_id=11] focus",) in sent
    sent.clear()
    assert await sway.launch("cmd", D["youtube"]["app_id"], "2", wait_s=0.6) is False
    assert ("exec", "cmd") in sent


async def make(mock_desktop=True):
    ctrl = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t")
    client = TestClient(TestServer(create_app(ctrl, mock=True)))
    await client.start_server()
    return ctrl, client


@pytest.mark.asyncio
async def test_controller_commands_reach_desktop(env):
    ctrl, client = await make()
    try:
        await ctrl.handle_cmd(None, "app.launch", {"app": "spotify"})
        await ctrl.handle_cmd(None, "osk.show", {})
        await ctrl.handle_cmd(None, "app.home", {})
        await ctrl.on_input("long", None)
        assert ctrl.desktop.calls == [("launch", "spotify"), ("osk", "show"), ("home",), ("home",)]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_api_cmd_allowlist_and_origin(env):
    ctrl, client = await make()
    ext = f"chrome-extension://{ctrl.cfg['apps']['extension_id']}"
    try:
        post = lambda body, origin=None: client.post("/api/cmd", data=json.dumps(body), headers={"Origin": origin} if origin else {})
        r = await post({"cmd": "osk.toggle"}, ext)
        assert r.status == 200 and r.headers["Access-Control-Allow-Origin"] == ext
        assert (await post({"cmd": "osk.show"}, "https://open.spotify.com")).status == 200
        assert (await post({"cmd": "app.home"})).status == 200                # no Origin: local tool
        assert ctrl.desktop.calls == [("osk", "toggle"), ("osk", "show"), ("home",)]
        assert (await post({"cmd": "osk.toggle"}, "https://evil.example")).status == 403
        assert (await post({"cmd": "osk.toggle"}, "chrome-extension://" + "a" * 32)).status == 403
        assert (await post({"cmd": "system.poweroff", "args": {"confirm": True}}, ext)).status == 403
        assert (await post({"cmd": "volume.set", "args": {"db": 0}}, ext)).status == 403
        assert (await client.post("/api/cmd", data="nonsense", headers={"Origin": ext})).status == 400
        r = await client.options("/api/cmd", headers={"Origin": ext})
        assert r.status == 204 and r.headers["Access-Control-Allow-Origin"] == ext
        assert (await client.options("/api/cmd", headers={"Origin": "https://evil.example"})).status == 403
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_api_apps_spotify(env):
    ctrl, client = await make()
    ext = f"chrome-extension://{ctrl.cfg['apps']['extension_id']}"
    try:
        r = await client.get("/api/apps/spotify", headers={"Origin": ext})
        body = await r.json()
        assert body["zoom"] == 1.5 and "grayscale" in body["filter"] and set(body) == {"filter", "zoom", "zoom_mode", "osk_on_focus"}
        assert (await client.get("/api/apps/spotify", headers={"Origin": "https://evil.example"})).status == 403
        assert (await client.get("/api/apps/youtube", headers={"Origin": ext})).status == 404
    finally:
        await client.close()


def test_extension_manifest_id_matches_config():
    import base64, hashlib
    from amber import paths
    m = json.loads((paths.ROOT / "shell/extension/manifest.json").read_text())
    h = hashlib.sha256(base64.b64decode(m["key"])).hexdigest()[:32]
    assert "".join(chr(ord("a") + int(c, 16)) for c in h) == D["extension_id"]
    assert m["manifest_version"] == 3
