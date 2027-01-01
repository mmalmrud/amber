import asyncio
import json

import pytest
import aiohttp
from aiohttp.test_utils import TestClient, TestServer

from amber import paths
from amber.backend.app import create_app
from amber.backend.camilla import MockCamilla
from amber.backend.controller import Controller
from amber.backend.mpd import MockMpd

pytestmark = pytest.mark.asyncio


@pytest.fixture
def shell(env, monkeypatch):
    d = env / "shell"
    d.mkdir()
    (d / "index.html").write_text("<h1>amber</h1>")
    (d / "app.js").write_text("export {}")
    monkeypatch.setattr(paths, "SHELL_DIR", d)
    return d


async def make_client(mock=True):
    ctrl = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, dsp_min_interval_s=0.01, state_delay_s=0.01, version="t")
    client = TestClient(TestServer(create_app(ctrl, mock=mock)))
    await client.start_server()
    return ctrl, client


class Conn:
    """Websocket wrapper that keeps every message, so waiting for one never loses another."""

    def __init__(self, ws):
        self.ws, self.msgs, self._seen = ws, [], 0
        self._cv = asyncio.Condition()
        self._task = asyncio.create_task(self._reader())

    async def _reader(self):
        async for msg in self.ws:
            async with self._cv:
                self.msgs.append(json.loads(msg.data))
                self._cv.notify_all()

    async def wait(self, pred, timeout=2.0):
        async def find():
            async with self._cv:
                while True:
                    for m in self.msgs:
                        if pred(m):
                            return m
                    await self._cv.wait()
        return await asyncio.wait_for(find(), timeout)

    async def call(self, id, cmd, **args):
        await self.ws.send_json({"type": "cmd", "id": id, "cmd": cmd, "args": args})
        return await self.wait(lambda m: m["type"] == "reply" and m["id"] == id)

    def event(self, name):
        return self.wait(lambda m: m["type"] == "event" and m["name"] == name)

    def state(self, pred):
        return self.wait(lambda m: m["type"] == "state" and pred(m["data"]))

    async def close(self):
        await self.ws.close()
        self._task.cancel()


async def connect(client):
    c = Conn(await client.ws_connect("/ws"))
    await c.wait(lambda m: m["type"] == "settings")
    return c


async def test_http_endpoints_and_static(shell):
    ctrl, client = await make_client()
    try:
        r = await client.get("/")
        assert r.status == 200 and "<h1>amber</h1>" in await r.text()
        assert (await client.get("/app.js")).status == 200
        assert (await client.get("/nope.js")).status == 404
        state = await (await client.get("/api/state")).json()
        assert state["volume"]["db"] == -40.0 and state["output"]["mode"] == "sub_off"
        s = await (await client.get("/api/settings")).json()
        assert s["schema"]["schema_version"] == 3 and s["values"]["display"]["glow"] == "medium"
        st = await (await client.get("/api/dsp-stats")).json()
        assert set(st) == {"sent", "skipped", "restarts", "ducks", "last_ms"}
        assert (await client.get("/cal")).status == 404
        assert (await client.post("/cal")).status == 404
    finally:
        await client.close()


async def test_index_404_without_shell(env, monkeypatch):
    monkeypatch.setattr(paths, "SHELL_DIR", env / "no-shell")
    ctrl, client = await make_client()
    try:
        assert (await client.get("/")).status == 404
    finally:
        await client.close()


async def test_websocket_round_trip(shell):
    ctrl, client = await make_client()
    try:
        ws = await connect(client)
        first, second = ws.msgs[0], ws.msgs[1]
        assert first["type"] == "state" and first["data"]["volume"]["output"] == "speakers"
        assert second["type"] == "settings" and "schema" in second["data"] and "values" in second["data"]

        r = await ws.call(1, "volume.step", steps=5)
        assert r == {"type": "reply", "id": 1, "ok": True, "result": {"db": -35.0}}
        assert (await ws.event("volume"))["data"]["db"] == -35.0
        assert (await ws.state(lambda d: d["volume"]["db"] == -35.0))["type"] == "state"

        r = await ws.call(2, "settings.set", key="display.glow", value="low")
        assert r["ok"] and r["result"] == "live"
        sm = await ws.wait(lambda m: m["type"] == "settings" and m["data"]["values"]["display"]["glow"] == "low")
        assert sm["data"]["schema"]["schema_version"] == 3

        r = await ws.call(3, "settings.set", key="hardware.dac_present", value=True)
        assert r["ok"] is False and "UI" in r["error"]
        assert (await ws.call(4, "no.such.cmd"))["ok"] is False
        assert (await ws.call(5, "volume.set"))["ok"] is False

        await ws.ws.send_str("not json")
        bad = await ws.wait(lambda m: m["type"] == "reply" and m["id"] is None)
        assert bad["ok"] is False

        assert (await ws.call(60, "source.select", source="nas"))["ok"]       # a boot starts with no source (UX2-38)
        assert (await ws.call(6, "transport.play"))["ok"]
        st = await ws.state(lambda d: d["now"]["playing"])
        assert st["data"]["now"]["title"] == "Mock Track One"
        await ws.close()
    finally:
        await client.close()


async def test_two_clients_get_broadcasts_and_encoder_grab(shell):
    ctrl, client = await make_client()
    try:
        a, b = await connect(client), await connect(client)
        await a.call(1, "input.grab", on=True)
        assert (await client.post("/mock/encoder?delta=2")).status == 200
        for w in (a, b):
            assert (await w.event("encoder"))["data"] == {"delta": 2}
        assert ctrl.volume.db == -40.0                       # grabbed: the page decides
        await a.close()
        await asyncio.sleep(0.05)
        await client.post("/mock/encoder?delta=2")           # grab released with the socket
        assert ctrl.volume.db == -38.0
        await b.close()
    finally:
        await client.close()


async def test_mock_headphones_and_screen_events(shell):
    ctrl, client = await make_client()
    ctrl.ramp_s = 0
    try:
        ws = await connect(client)
        await client.post("/mock/headphones?on=1")
        st = await ws.state(lambda d: d["output"]["headphones"] and d["volume"]["output"] == "headphones")
        assert st["data"]["volume"]["max_db"] == -20.0
        assert (await ws.call(1, "display.sleep"))["ok"]
        await ws.event("sleep")
        await ws.state(lambda d: d["display"]["power"] == "off")
        assert (await ws.call(2, "display.wake"))["ok"]
        await ws.event("wake")
        await ws.close()
    finally:
        await client.close()


async def test_startup_and_cleanup_hooks_run_loops(shell):
    ctrl, client = await make_client()
    assert len(ctrl._tasks) >= 3
    await client.close()
    assert all(t.done() for t in ctrl._tasks)


async def test_ws_rejects_foreign_origin_but_allows_local_and_missing(shell):
    import aiohttp
    ctrl, client = await make_client()
    try:
        for bad in ("http://evil.example", "http://127.0.0.1:9999", "null"):
            with pytest.raises(aiohttp.WSServerHandshakeError) as e:
                await client.ws_connect("/ws", headers={"Origin": bad})
            assert e.value.status == 403
        for good in ("http://127.0.0.1:8080", "http://localhost:8080"):
            ws = await client.ws_connect("/ws", headers={"Origin": good})
            await ws.close()
        ws = await client.ws_connect("/ws")                   # no Origin: local tools and tests
        await ws.close()
    finally:
        await client.close()


async def test_shutdown_closes_the_websockets_going_away_without_waiting_for_the_page(shell):
    """aiohttp would wait (60 s by default) for a page that does not hang up; the shell must learn at once that the backend restarts.
    Every wait is bounded, so a regression fails here instead of hanging the run."""
    ctrl, client = await make_client()
    ws = await client.ws_connect("/ws")
    try:
        await ws.receive(timeout=2)                                           # the state push
        await asyncio.wait_for(client.app.shutdown(), 5)                      # the on_shutdown hooks of a stopping server
        async with asyncio.timeout(5):                                        # state pushes may keep coming until the close frame
            msg = await ws.receive()
            while msg.type == aiohttp.WSMsgType.TEXT:
                msg = await ws.receive()
        assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED) and ws.close_code == aiohttp.WSCloseCode.GOING_AWAY
    finally:
        await ws.close()
        await asyncio.wait_for(client.close(), 5)
