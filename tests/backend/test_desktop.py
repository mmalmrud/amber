"""Window matching, sway command building, OSK D-Bus calls, and the removed web-player endpoints."""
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
    assert [w["con_id"] for w in wm.find_windows(TREE, r"^chrome-open\.spotify\.com__")] == [11]
    assert wm.find_windows(TREE, r"^chrome-www\.youtube\.com__") == []
    assert wm.find_windows(TREE, "SomeX11")[0]["con_id"] == 12       # XWayland class fallback
    assert sorted(wm.app_ids(TREE)) == ["SomeX11", "chrome-127.0.0.1__-Default", "chrome-open.spotify.com__-Default"]


def test_focus_commands():
    assert wm.focus_commands(11, "2") == ["[con_id=11] move container to workspace 2",
                                          "[con_id=11] focus"]


def test_osk_args_and_parse_visible():
    assert wm.osk_args("show")[-3:] == ["SetVisible", "b", "true"]
    assert wm.osk_args("hide")[-3:] == ["SetVisible", "b", "false"]
    assert "sm.puri.OSK0" in wm.osk_args("show") and "--user" in wm.osk_args("show")
    with pytest.raises(ValueError):
        wm.osk_args("explode")
    assert wm.parse_visible("b true\n") is True and wm.parse_visible("b false") is False
    assert wm.parse_visible("") is None and wm.parse_visible("s x") is None


@pytest.mark.asyncio
async def test_osk_uses_busctl_and_toggle_reads_visible(monkeypatch):
    calls, state = [], {"visible": False, "rc": 0}

    async def fake(*args):
        calls.append(args)
        if "get-property" in args:
            return state["rc"], f"b {'true' if state['visible'] else 'false'}\n", ""
        return state["rc"], "", ""
    monkeypatch.setattr(wm, "_busctl", fake)
    assert await wm.osk("show") and calls[-1][-3:] == ("SetVisible", "b", "true")
    assert await wm.osk("toggle") and calls[-1][-1] == "true"          # hidden -> show
    state["visible"] = True
    assert await wm.osk("toggle") and calls[-1][-1] == "false"         # visible -> hide
    n = len(calls)
    state["rc"] = 1
    assert await wm.osk("hide") is False
    assert await wm.osk("toggle") is False and len(calls) == n + 2     # failed read: no SetVisible


def test_session_bus_env(monkeypatch):
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    assert wm.session_bus_env()["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/run/user/1000/bus"


@pytest.mark.asyncio
async def test_sway_launch_focuses_existing_else_execs(monkeypatch):
    sent = []
    sway = wm.Sway(lambda: None)

    async def msg(*a, timeout=5.0):
        sent.append(a)
        return json.dumps(TREE) if a[0] == "-t" else ""
    monkeypatch.setattr(sway, "msg", msg)
    assert await sway.launch("chromium.sh --app=x", r"^chrome-open\.spotify\.com__", "2")
    assert ("exec", "chromium.sh --app=x") not in sent and ("[con_id=11] focus",) in sent
    sent.clear()
    assert await sway.launch("cmd", r"^chrome-www\.youtube\.com__", "2", wait_s=0.6) is False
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
        await ctrl.handle_cmd(None, "osk.show", {})
        await ctrl.handle_cmd(None, "app.home", {})
        await ctrl.on_input("long", None)
        assert [c for c in ctrl.desktop.calls if c[0] != "display"] == [("osk", "show"), ("home",), ("home",)]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_web_player_leftovers_are_gone(env):
    """The Chromium extension's endpoints, its settings and the app launcher were removed with the web player (S5)."""
    from amber import paths
    ctrl, client = await make()
    try:
        assert (await client.post("/api/cmd", data=json.dumps({"cmd": "osk.show"}))).status in (404, 405)
        assert (await client.get("/api/apps/spotify")).status in (404, 405)
        assert (await client.options("/api/cmd")).status in (404, 405)
        with pytest.raises(Exception, match="unknown command"):
            await ctrl.handle_cmd(None, "app.launch", {"app": "spotify"})
        assert not hasattr(ctrl.desktop, "launch")
        assert set(ctrl.cfg["apps"]) == {"_comment", "launcher", "shell", "spotify_login"}
        assert not (paths.ROOT / "shell" / "extension").exists()
        chromium_sh = (paths.ROOT / "system/home/.config/amber/chromium.sh").read_text()
        assert "load-extension" not in chromium_sh and "user-agent" not in chromium_sh and "USER_AGENT" not in chromium_sh
    finally:
        await client.close()
