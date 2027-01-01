"""Queue provider (S4): Soloist queue_changed parsing/origins, the Web API fallback, capabilities, actions, WS broadcast."""
import asyncio
import json
from pathlib import Path

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from amber.backend import queue as Q
from amber.backend.app import create_app
from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd
from amber.backend.spotify import SoloistClient
from amber.backend.spotify_api import SpotifyApiError

pytestmark = pytest.mark.asyncio
FIXTURE = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "soloist-events.json").read_text())
ALBUM = "spotify:album:4LH4d3cOWNNsVw41Gqt2kv"


def entry(n, source="context", uid=None):
    return {"uid": uid or f"u{n}", "source": source, "item": {
        "uri": f"spotify:track:t{n}", "entity_type": "track",
        "decorations": {"identity": {"name": f"Song {n}"}, "creators": [{"entity": {"decorations": {"identity": {"name": "Band"}}}}],
                        "parent": {"entity": {"uri": ALBUM, "decorations": {"identity": {"name": "LP"}}}},
                        "visual_identity": {"cover": [{"url": "https://i/s", "size": "small"}, {"url": "https://i/d", "size": "default"}]},
                        "playback": {"duration_ms": 200000}}}}


class Solo(SoloistClient):
    def __init__(self, **kw):
        super().__init__(clock=lambda: 1000.0, queue_debounce_s=0.02, **kw)
        self.cmds, self.connected = [], True

    async def run(self):
        """Controller.start() runs this. The real run() dials Soloist on 127.0.0.1:9090: on a machine with a live Soloist (the Pi)
        its messages (is_active false, its own queue) leak into the test. A fake never connects; the tests feed it events."""
        await asyncio.Event().wait()

    async def _send_raw(self, command, **args):
        self.cmds.append((command, args))
        return True


class Web:
    signed_in, display_name, on_change, needs_reauth = True, "X", None, False

    def __init__(self):
        self.calls, self.api = [], {"current": None, "items": []}
        self.fail = None

    async def queue_get(self):
        if self.fail:
            raise self.fail
        return self.api

    async def play(self, device, **kw):
        self.calls.append(("play", device, kw))

    async def close(self): pass


@pytest_asyncio.fixture
async def ctrl(env):
    solo = Solo()
    solo.now = {**solo.now, "uri": "spotify:track:cur", "title": "Now Song", "artist": "Band", "context_uri": ALBUM, "cover_url": "https://i/l"}
    solo.context_name = "The LP"
    c = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t", spotify=solo, spotify_web=Web())
    c.queue_delay_s = 0.01
    yield c
    c.spotify = None
    await c.writer.flush()


async def test_real_fixture_parses_to_items():
    solo = Solo()
    await solo.handle(FIXTURE["queue_changed"])
    q = await Q.SpotifyQueue(solo, None, None).get()
    assert [i["name"] for i in q["upcoming"]][:2] == ["Time", "The Great Gig in the Sky"]
    first = q["upcoming"][0]
    assert first["origin"] == "context" and first["index"] == 0 and first["duration_ms"] == 423000 and first["type"] == "track"
    assert first["subtitle"] == "Pink Floyd · The Dark Side of the Moon" and first["image"].endswith("e02db216ca805faf5fe35df4ee6")
    assert [i["name"] for i in q["previous"]] == ["Speak to Me", "Breathe (In the Air)"] and q["previous"][-1]["index"] == -1
    assert q["capabilities"] == {"remove": False, "move": False, "clear": False, "jump": True, "add": True}


async def test_origins_and_groups(ctrl):
    ctrl.spotify.queue = {"previous": [], "upcoming": [entry(1, "queue"), entry(2, "queue"), entry(3), entry(4, "autoplay")]}
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "spotify"})
    assert [i["origin"] for i in q["upcoming"]] == ["queue", "queue", "context", "autoplay"]
    assert [i["jumpable"] for i in q["upcoming"]] == [True, True, True, True]      # every upcoming entry can be jumped to (skip_next), user-queued ones too
    assert q["current"]["name"] == "Now Song" and q["context"] == {"uri": ALBUM, "name": "The LP"}
    assert q["source"] == "spotify"


async def test_soloist_is_the_only_queue_the_web_api_is_not_consulted(ctrl):
    ctrl.spotify_web.api = {"current": None, "items": [{"uri": "spotify:track:w1", "id": "w1", "type": "track", "name": "Web One",
                                                       "subtitle": "A", "image": None, "duration_ms": 1000}]}
    await ctrl._select_source("nas")                            # a boot starts with no source (UX2-38)
    q = await ctrl.handle_cmd(None, "queue.get", {})            # source defaults to now.source ("nas" here)
    assert q["source"] == "nas"
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "spotify"})
    assert q["upcoming"] == []                                   # Soloist's queue is empty: so is the view, never the Web API's list
    ctrl.spotify.queue = {"previous": [], "upcoming": [entry(1, "queue"), entry(2)]}
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "spotify"})
    assert [i["name"] for i in q["upcoming"]] == ["Song 1", "Song 2"]


async def test_unsupported_actions_say_so(ctrl):
    ctrl.spotify.queue = {"previous": [], "upcoming": [entry(1)]}
    for cmd, args in [("queue.remove", {"index": 0}), ("queue.move", {"from": 0, "to": 1}), ("queue.clear", {})]:
        with pytest.raises(CommandError, match="not supported for Spotify"):
            await ctrl.handle_cmd(None, cmd, {"source": "spotify", **args})
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "queue.jump", {"source": "spotify"})               # needs index or id
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "queue.move", {"source": "spotify", "from": "a", "to": 1})


async def test_jump_skips_ahead_n_plus_one_times_for_any_entry(ctrl, monkeypatch):
    monkeypatch.setattr("amber.backend.spotify.SKIP_GAP_S", 0)
    ctrl.spotify.queue = {"previous": [], "upcoming": [entry(1, "queue"), entry(2), entry(3)]}
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "spotify"})
    assert all(i["jumpable"] for i in q["upcoming"])             # user-queued ones too
    await ctrl.handle_cmd(None, "queue.jump", {"source": "spotify", "index": 2})
    assert ctrl.spotify.cmds.count(("skip_next", {})) == 3 and ctrl.spotify_web.calls == []      # Soloist only, no Web API
    assert ctrl.now["source"] == "spotify"
    ctrl.spotify.cmds.clear()
    await ctrl.handle_cmd(None, "queue.jump", {"source": "spotify", "id": "u2"})
    assert ctrl.spotify.cmds == [("skip_next", {})] * 2          # u2 is upcoming index 1: two skips


async def test_jump_by_id_and_index_edge_cases(ctrl, monkeypatch):
    monkeypatch.setattr("amber.backend.spotify.SKIP_GAP_S", 0)
    ctrl.spotify.queue = {"previous": [], "upcoming": [entry(1, "queue"), entry(2), entry(3)]}
    await ctrl.handle_cmd(None, "queue.jump", {"source": "spotify", "index": 0})
    assert ctrl.spotify.cmds == [("skip_next", {})]
    with pytest.raises(CommandError, match="no longer"):
        await ctrl.handle_cmd(None, "queue.jump", {"source": "spotify", "index": 9})


async def test_jump_needs_soloist_connected(ctrl):
    ctrl.spotify.queue = {"previous": [], "upcoming": [entry(1)]}
    async def down(command, **args):
        return False
    ctrl.spotify._send_raw = down
    with pytest.raises(CommandError, match="not connected"):
        await ctrl.handle_cmd(None, "queue.jump", {"source": "spotify", "index": 0})


async def test_nas_queue_is_mpds_and_sources_without_a_queue(ctrl):
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "nas"})
    assert q["capabilities"] == {"remove": True, "move": True, "clear": True, "jump": True, "add": True}
    assert q["upcoming"] == [] and q["current"] is None and q["modes"] == {"random": False, "repeat": "off"}
    await ctrl.handle_cmd(None, "queue.clear", {"source": "nas"})              # an empty MPD queue clears fine
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "bluetooth"})
    assert not any(q["capabilities"].values()) and q["note"] == "NO QUEUE FOR THIS SOURCE"


async def test_soloist_requests_full_queue_debounced():
    s = Solo()
    await s.request_queue(now=True)
    assert s.cmds == [("get_queue", {"limit": 0})]
    s.cmds.clear()
    await s.handle({"type": "track_changed", "item": entry(1)["item"]})
    await s.handle({"type": "context_changed", "context": {"uri": ALBUM, "decorations": {"identity": {"name": "The LP"}}}})
    await s.handle({"type": "track_changed", "item": entry(2)["item"]})
    assert s.cmds == []                                          # debounced
    await asyncio.sleep(0.08)
    assert s.cmds == [("get_queue", {"limit": 0})] and s.context_name == "The LP"


async def test_capped_broadcast_triggers_full_request_but_full_reply_does_not_loop():
    s = Solo()
    seen = []
    s.on_queue = lambda: seen.append(len(s.queue["upcoming"]))
    ten = {"type": "queue_changed", "previous": [], "upcoming": [entry(i) for i in range(10)]}
    await s.handle(ten)                                          # a broadcast with 10 entries: probably capped
    await asyncio.sleep(0.08)
    assert s.cmds == [("get_queue", {"limit": 0})]
    await s.handle({**ten, "upcoming": [entry(i) for i in range(10)]})   # the reply to our request, exactly 10 long: accepted as full
    await asyncio.sleep(0.08)
    assert s.cmds == [("get_queue", {"limit": 0})] and seen == [10, 10]


async def test_queue_message_is_broadcast_on_change(env):
    solo = Solo()
    ctrl = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t", spotify=solo, spotify_web=Web())
    ctrl.queue_delay_s = 0.01
    client = TestClient(TestServer(create_app(ctrl, mock=True)))
    await client.start_server()
    try:
        ws = await client.ws_connect("/ws")
        await ws.receive_json(); await ws.receive_json()
        await solo.handle({"type": "queue_changed", "previous": [], "upcoming": [entry(1, "queue"), entry(2)]})
        msg = None
        for _ in range(10):
            m = await asyncio.wait_for(ws.receive_json(), 2)
            if m["type"] == "queue":
                msg = m
                break
        assert msg and msg["data"]["source"] == "spotify" and [i["origin"] for i in msg["data"]["upcoming"]] == ["queue", "context"]
        assert "queue" not in (await (await client.get("/api/state")).json())          # not part of the state snapshot
        await ws.send_json({"type": "cmd", "id": 7, "cmd": "queue.get", "args": {"source": "spotify"}})
        while True:
            r = await asyncio.wait_for(ws.receive_json(), 2)
            if r["type"] == "reply":
                break
        assert r["ok"] and len(r["result"]["upcoming"]) == 2
        await ws.close()
    finally:
        await client.close()
        ctrl.spotify = None


async def test_fake_soloist_never_dials_a_real_one(env):
    """Regression: the broadcast test failed on the Pi only, because Controller.start() ran SoloistClient.run() against the live
    Soloist on :9090 (it reported is_active false -> "PLAYING ON ANOTHER DEVICE", empty queue). Any listener on the port stands in for it."""
    hits = []

    async def handler(request):
        hits.append(1)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "queue_changed", "is_active": False, "previous": [], "upcoming": []})
        await asyncio.sleep(0.3)
        return ws
    app = web.Application()
    app.router.add_get("/", handler)
    srv = TestServer(app)
    await srv.start_server()
    solo = Solo(port=srv.port)
    ctrl = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t", spotify=solo, spotify_web=Web())
    try:
        await ctrl.start()
        await asyncio.sleep(0.2)
        assert hits == [] and solo.active is None
    finally:
        await ctrl.stop()
        ctrl.spotify = None
        await srv.close()


# ------------------------------------------------------------------ S5 review fixes
async def test_payloads_carry_a_rising_rev_so_the_shell_can_drop_a_late_reply(ctrl):
    a = await ctrl.handle_cmd(None, "queue.get", {"source": "spotify"})
    b = await ctrl.handle_cmd(None, "queue.get", {"source": "nas"})
    assert isinstance(a["rev"], int) and b["rev"] == a["rev"] + 1
    slow_started = asyncio.Event()
    release = asyncio.Event()
    real_get = ctrl.queues.get

    async def slow_get(source):
        slow_started.set()
        await release.wait()
        return await real_get(source)
    ctrl.queues.get = slow_get
    slow = asyncio.create_task(ctrl.handle_cmd(None, "queue.get", {"source": "spotify"}))     # a slow reply (e.g. the Web API fallback) ...
    await slow_started.wait()
    ctrl.queues.get = real_get
    newer = await ctrl.handle_cmd(None, "queue.get", {"source": "spotify"})                   # ... overtaken by a newer broadcast
    release.set()
    older = await slow
    assert older["rev"] < newer["rev"]                                                        # store.js keeps `newer` (rev check)


async def test_the_just_started_track_is_not_listed_twice_while_the_queue_is_stale(ctrl):
    s = ctrl.spotify
    s.now = {**s.now, "uri": "spotify:track:t1", "title": "Song 1"}
    await s.handle({"type": "queue_changed", "previous": [], "upcoming": [entry(2), entry(3)]})     # queue as of track t1
    s.now = {**s.now, "uri": "spotify:track:t2", "title": "Song 2"}                                   # t2 starts; Soloist's refresh not there yet
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "spotify"})
    assert q["current"]["uri"] == "spotify:track:t2" and [i["uri"] for i in q["upcoming"]] == ["spotify:track:t3"]
    assert [i["index"] for i in q["upcoming"]] == [0]
    await s.handle({"type": "queue_changed", "previous": [entry(1)], "upcoming": [entry(3)]})        # the refresh arrives: nothing hidden any more
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "spotify"})
    assert [i["uri"] for i in q["upcoming"]] == ["spotify:track:t3"]
    await s.handle({"type": "queue_changed", "previous": [], "upcoming": [entry(2), entry(5)]})       # the same track really queued next: kept
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "spotify"})
    assert [i["uri"] for i in q["upcoming"]] == ["spotify:track:t2", "spotify:track:t5"]


async def test_a_failing_event_handler_does_not_drop_the_soloist_connection(env, caplog):
    import aiohttp
    from aiohttp import web

    async def ws_handler(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "playback_state", "status": "playing", "item": {"uri": "spotify:track:x"}})   # makes on_now raise
        await ws.send_json({"type": "auth_state", "logged_in": True})
        await asyncio.sleep(0.4)
        await ws.close()
        return ws
    app = web.Application()
    app.router.add_get("/", ws_handler)
    srv = TestServer(app)
    await srv.start_server()
    seen = []
    solo = SoloistClient("127.0.0.1", srv.port, backoff_start=0.01, backoff_max=0.02)

    async def bad_on_now(now):
        raise RuntimeError("boom in on_now")
    solo.on_now = bad_on_now
    run = asyncio.create_task(solo.run())
    try:
        for _ in range(100):
            if solo.logged_in:                       # the event AFTER the failing one was still handled, on the same connection
                break
            await asyncio.sleep(0.02)
        assert solo.logged_in is True and "handling Soloist event 'playback_state' failed" in caplog.text
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        await solo.close()
        await srv.close()
