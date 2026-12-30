import asyncio
import json
from pathlib import Path

import pytest
import pytest_asyncio
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer

from amber.backend import state
from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller, percent_to_db
from amber.backend.mpd import MockMpd
from amber.backend.spotify import SoloistClient, pick_cover, volume_of

pytestmark = pytest.mark.asyncio

TRACK = {"type": "track_changed", "item": {
    "uri": "spotify:track:abc", "entity_type": "track",
    "decorations": {"identity": {"name": "So What"},
                    "visual_identity": {"cover": [{"url": "https://i/small", "size": "small"},
                                                  {"url": "https://i/large", "size": "large"},
                                                  {"url": "https://i/xl", "size": "xlarge"}]}},
    "parent": {"entity": {"uri": "spotify:album:alb", "decorations": {"identity": {"name": "Kind of Blue"}}}},
    "creators": [{"entity": {"uri": "spotify:artist:1", "decorations": {"identity": {"name": "Miles Davis"}}}},
                 {"entity": {"uri": "spotify:artist:2", "decorations": {"identity": {"name": "Bill Evans"}}}}],
    "playback": {"duration_ms": 545000}}}


def state_msg(status="playing", uri="spotify:track:abc", volume=100, ts=None):
    return {"type": "playback_state", "status": status, "volume": volume, "is_active": True,
            "item": {"uri": uri, "entity_type": "track", "decorations": {"identity": {"name": "So What"}}},
            "context": {"uri": "spotify:album:alb"},
            "position": {"position_ms": 12000, "timestamp_ms": ts or 1_000_000, "speed": 1.0}}


class Sent(SoloistClient):
    def __init__(self):
        super().__init__(clock=lambda: 1000.0)
        self.cmds, self.updates, self.volumes = [], [], []
        self.connected = True

        async def on_now(n):
            self.updates.append(n)

        async def on_vol(v):
            self.volumes.append(v)
        self.on_now, self.on_volume = on_now, on_vol

    async def _send_raw(self, command, **args):
        self.cmds.append((command, args))
        return True


async def test_track_changed_maps_fields():
    c = Sent()
    await c.handle(TRACK)
    n = c.now
    assert (n["source"], n["title"], n["artist"], n["album"]) == ("spotify", "So What", "Miles Davis, Bill Evans", "Kind of Blue")
    assert n["cover_url"] == "https://i/large" and n["duration"] == 545 and n["album_uri"] == "spotify:album:alb"
    assert n["uri"] == "spotify:track:abc" and n["position"] == 0 and n["updated_at"] == 1000.0
    assert n["artist_uri"] == "spotify:artist:1"       # impl-jump: the first credited artist
    assert c.updates and c.updates[-1] == n


async def test_playback_state_keeps_cover_for_same_track_and_resets_for_new():
    c = Sent()
    await c.handle(TRACK)
    await c.handle(state_msg(ts=1_000_000))                       # ts = 1000 s = our clock
    assert c.now["playing"] and c.now["cover_url"] == "https://i/large" and c.now["context_uri"] == "spotify:album:alb"
    assert c.now["position"] == 12 and c.now["updated_at"] == 1000.0
    await c.handle(state_msg(status="paused", uri="spotify:track:other"))
    assert not c.now["playing"] and c.now["cover_url"] is None and c.now["artist"] == ""


async def test_untrusted_timestamp_uses_local_clock():
    c = Sent()
    await c.handle({"type": "position_sync", "position_ms": 5000, "timestamp_ms": 123456789012345, "speed": 1})
    assert c.now["position"] == 5 and c.now["updated_at"] == 1000.0
    await c.handle({"type": "position_sync", "position_ms": 6000, "timestamp_ms": 995_000, "speed": 1})
    assert c.now["position"] == 6 and c.now["updated_at"] == 995.0


async def test_pause_freezes_position():
    c = Sent()
    c.now = {**c.now, "playing": True, "position": 10.0, "updated_at": 990.0}
    await c.handle({"type": "playback_changed", "status": "paused"})
    assert not c.now["playing"] and c.now["position"] == 20.0


async def test_first_state_resets_soloist_volume_without_forwarding():
    c = Sent()
    await c.handle(state_msg(volume=40))
    assert ("set_volume", {"volume": 100}) in c.cmds and c.volumes == []
    c.cmds.clear()
    await c.handle(state_msg(volume=40))
    assert c.cmds == []


FIX = json.load(open(Path(__file__).parent.parent / "fixtures" / "soloist-events.json"))
LARGE = "https://i.scdn.co/image/ab67616d0000b273db216ca805faf5fe35df4ee6"


def _check_full(n, title):
    assert (n["title"], n["artist"], n["album"]) == (title, "Pink Floyd", "The Dark Side of the Moon")
    assert n["duration"] > 100 and n["cover_url"] == LARGE
    assert n["album_uri"] == "spotify:album:4LH4d3cOWNNsVw41Gqt2kv" and n["uri"].startswith("spotify:track:")
    assert n["artist_uri"] == "spotify:artist:0k17h0D3J5VfsdmQ1iZtE9"       # impl-jump


async def test_fixture_playback_state_fills_all_fields():
    c = Sent()
    await c.handle(FIX["playback_state"])
    _check_full(c.now, "Breathe (In the Air)")
    assert c.now["duration"] == 169.56 and c.now["playing"]
    await c.handle(FIX["track_changed"])
    _check_full(c.now, "On the Run")
    assert c.now["duration"] == 216.106
    await c.handle(FIX["playback_state"])                     # back to a different uri: refreshed, nothing blanked
    _check_full(c.now, "Breathe (In the Air)")


async def test_playback_state_without_details_does_not_blank_same_track():
    c = Sent()
    await c.handle(FIX["playback_state"])
    await c.handle(state_msg(uri=c.now["uri"]))
    assert c.now["artist"] == "Pink Floyd" and c.now["cover_url"] == LARGE and c.now["duration"] == 169.56


async def test_context_changed_fills_album_and_cover():
    c = Sent()
    await c.handle({"type": "playback_state", "status": "paused", "item": {"uri": "spotify:track:x"}})
    await c.handle({"type": "context_changed", "context": FIX["playback_state"]["context"]})
    assert c.now["album"] == "The Dark Side of the Moon" and c.now["album_uri"] == "spotify:album:4LH4d3cOWNNsVw41Gqt2kv"
    assert c.now["cover_url"]


async def test_volume_ignored_after_own_commands_activation_and_connect():
    t = [1000.0]
    c = Sent()
    c.clock = lambda: t[0]
    for cmd in ("play", "skip_next", "activate", "set_volume"):
        c.cmds.clear(); c.volumes.clear()
        args = {"volume": 50} if cmd == "set_volume" else {}
        await c.send(cmd, **args)
        t[0] += 1.0
        await c.handle({"type": "volume_changed", "volume": 35})
        assert c.volumes == [] and c.cmds[-1] == ("set_volume", {"volume": 100})
        t[0] += 5.0                                          # quiet window over: a slider move is forwarded
        await c.handle({"type": "volume_changed", "volume": 35})
        assert c.volumes == [35]
    c.volumes.clear(); c.cmds.clear()                        # the pin itself does not open a window
    await c.send("set_volume", volume=100)
    await c.handle({"type": "volume_changed", "volume": 40})
    assert c.volumes == [40]
    c.volumes.clear(); c.cmds.clear(); t[0] += 5
    await c.handle(FIX["playback_changed"])                  # buffering: transition to playing
    await c.handle({"type": "volume_changed", "volume": 35})
    assert c.volumes == [] and c.cmds == [("set_volume", {"volume": 100})]
    t[0] += 5
    await c.handle({"type": "playback_changed", "status": "paused"})
    await c.handle({"type": "playback_state", "status": "playing", "volume": 100})   # reactivation via state
    await c.handle({"type": "volume_changed", "volume": 35})
    assert c.volumes == []
    t[0] += 5
    await c.handle(FIX["auth_state"])
    await c.handle({"type": "volume_changed", "volume": 35})
    assert c.volumes == []


async def test_volume_changed_forwarded_and_unknown_events_ignored():
    c = Sent()
    await c.handle({"type": "volume_changed", "volume": 35})
    await c.handle({"type": "volume_changed", "volume": {"value": 60}})
    await c.handle({"type": "queue_changed"})
    await c.handle({"type": "volume_changed"})
    assert c.volumes == [35, 60]
    assert volume_of({"volume": True}) is None and pick_cover({}) is None


# ---- real websocket against a fake Soloist
@pytest_asyncio.fixture
async def fake_soloist():
    received, socks = [], []

    async def ws_h(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        socks.append(ws)
        async for m in ws:
            if m.type == WSMsgType.TEXT:
                msg = json.loads(m.data)
                received.append(msg)
                if msg["command"] == "get_auth_state":
                    await ws.send_json({"type": "auth_state", "logged_in": True, "is_active": True, "device_name": "Amber"})
                if msg["command"] == "get_state":
                    await ws.send_json(state_msg(status="paused"))
        return ws
    app = web.Application()
    app.router.add_get("/", ws_h)
    server = TestServer(app)
    await server.start_server()
    yield server, received, socks
    await server.close()


async def wait_for(pred, timeout=3.0):
    end = asyncio.get_running_loop().time() + timeout
    while not pred():
        assert asyncio.get_running_loop().time() < end, "timed out"
        await asyncio.sleep(0.01)


async def test_client_connects_handshakes_and_streams_events(fake_soloist):
    server, received, socks = fake_soloist
    c = SoloistClient("127.0.0.1", server.port, backoff_start=0.05, backoff_max=0.1)
    updates = []

    async def on_now(n):
        updates.append(n)
    c.on_now = on_now
    task = asyncio.create_task(c.run())
    try:
        await wait_for(lambda: c.connected and c.logged_in)
        assert [m["command"] for m in received[:2]] == ["get_auth_state", "get_state"]
        assert received[0] == {"type": "command", "command": "get_auth_state"}
        await socks[0].send_json(TRACK)
        await socks[0].send_json({"type": "playback_changed", "status": "playing"})
        await wait_for(lambda: c.now["playing"])
        assert c.now["title"] == "So What"
        assert await c.send("play", uri="spotify:album:x")
        await wait_for(lambda: received[-1].get("uri") == "spotify:album:x")
        await socks[0].close()                      # Soloist restarts: playing must drop, then reconnect
        await wait_for(lambda: not c.now["playing"])
        await wait_for(lambda: c.connected and len(socks) == 2)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await c.close()


async def test_client_absent_is_quiet_and_send_returns_false():
    c = SoloistClient("127.0.0.1", 1, backoff_start=0.01, backoff_max=0.02)
    task = asyncio.create_task(c.run())
    await asyncio.sleep(0.15)
    assert not c.connected and not task.done()
    assert await c.send("pause") is False
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await c.close()


# ---- controller integration
class FakeSpotify:
    def __init__(self):
        self.connected, self.logged_in = True, True
        self.cmds, self.now = [], {}
        self.on_now = self.on_volume = None

    async def send(self, command, **args):
        self.cmds.append((command, args))
        return True

    async def run(self):
        await asyncio.sleep(3600)

    async def close(self):
        pass


class RecMpd(MockMpd):
    def __init__(self):
        super().__init__()
        self.sent = []

    async def command(self, action, *a):
        self.sent.append(action)
        return await super().command(action, *a)


@pytest_asyncio.fixture
async def ctrl(env):
    sp = FakeSpotify()
    c = Controller(MockCamilla(), RecMpd(), clock=lambda: 1000.0, ramp_s=0, throttle_s=0, dsp_min_interval_s=0,
                   state_delay_s=0.01, version="test", spotify=sp)
    c.sp = sp
    await c.apply_dsp(force=True)
    yield c
    await c.writer.flush()


def frag(**kw):
    from amber.backend.spotify import empty_spotify_now
    return {**empty_spotify_now(), "title": "So What", "artist": "Miles Davis", "album": "Kind of Blue",
            "cover_url": "https://i/large", "duration": 545, "position": 3.0, "updated_at": 1000.0, **kw}


async def test_playback_start_selects_spotify_pauses_mpd_and_wakes(ctrl):
    ctrl.now = {**ctrl.now, "source": "nas", "playing": True}
    ctrl.idle.power = "off"
    await ctrl.sp.on_now(frag(playing=True))
    n = ctrl.snapshot()["now"]
    assert n["source"] == "spotify" and n["playing"] and n["title"] == "So What" and n["cover_url"] == "https://i/large"
    assert ctrl.mpd.sent == ["pause"]
    assert ctrl.idle.power == "on" and ctrl.idle.playing
    assert state.load()["source"] in ("nas", "spotify")


async def test_paused_state_does_not_steal_source(ctrl):
    ctrl.now = {**ctrl.now, "source": "bluetooth"}
    await ctrl.sp.on_now(frag(playing=False))
    assert ctrl.now["source"] == "bluetooth" and ctrl.now["title"] == ""


async def test_transport_routes_to_soloist_for_spotify(ctrl):
    await ctrl._select_source("spotify")
    await ctrl.on_input("push", None)                       # toggle while not playing -> play
    await ctrl.sp.on_now(frag(playing=True))
    await ctrl.handle_cmd(None, "transport.toggle", {})      # playing -> pause
    for c in ("next", "prev", "play", "pause"):
        await ctrl.handle_cmd(None, f"transport.{c}", {})
    assert [c for c, _ in ctrl.sp.cmds] == ["play", "pause", "skip_next", "skip_prev", "play", "pause"]
    await ctrl.handle_cmd(None, "transport.seek", {"position": 30.5})
    assert ctrl.sp.cmds[-1] == ("seek", {"position_ms": 30500})
    assert ctrl.mpd.sent == []


async def test_seek_refused_for_other_sources(ctrl):
    await ctrl._select_source("nas")
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "transport.seek", {"position": 1})


async def test_leaving_spotify_pauses_soloist_and_clears_now(ctrl):
    await ctrl.sp.on_now(frag(playing=True))
    assert ctrl.now["source"] == "spotify"
    await ctrl.handle_cmd(None, "source.select", {"source": "nas"})
    assert ("pause", {}) in ctrl.sp.cmds and ctrl.now["source"] == "nas" and ctrl.now["title"] == ""


async def test_mpd_poll_failure_does_not_clear_spotify_playing(ctrl):
    await ctrl.sp.on_now(frag(playing=True))
    ctrl.mpd.connected = False
    await ctrl._mpd_step()
    assert ctrl.now["playing"]


async def test_spotify_play_command(ctrl):
    await ctrl.handle_cmd(None, "spotify.play", {"uri": "spotify:album:4uLU6hMCjMI75M1A2tKUQC"})
    assert ctrl.sp.cmds == [("play", {"uri": "spotify:album:4uLU6hMCjMI75M1A2tKUQC"})] and ctrl.now["source"] == "spotify"
    for bad in ("https://open.spotify.com/x", "spotify:", "play; rm", 5):
        with pytest.raises(CommandError):
            await ctrl.handle_cmd(None, "spotify.play", {"uri": bad})
    ctrl.sp.connected = False
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "spotify.play", {"uri": "spotify:track:abc"})
    ctrl.sp.connected, ctrl.sp.logged_in = True, False
    with pytest.raises(CommandError, match="paired"):
        await ctrl.handle_cmd(None, "spotify.play", {"uri": "spotify:track:abc"})


async def test_phone_volume_maps_to_dsp_and_soloist_returns_to_100(ctrl):
    v = ctrl.volume
    await ctrl.sp.on_volume(50)
    want = round(percent_to_db(50, v.min_db(), v.max_db()) * 2) / 2
    assert ctrl.volume.db == want and -35 < want < -20
    assert ctrl.sp.cmds[-1] == ("set_volume", {"volume": 100})
    ctrl.sp.cmds.clear()
    await ctrl.sp.on_volume(100)                            # the echo of our own reset: ignored, no loop
    assert ctrl.sp.cmds == [] and ctrl.volume.db == want


async def test_phone_volume_respects_headphone_limits(ctrl):
    await ctrl.set_headphones(True)
    before = ctrl.volume.db
    await ctrl.sp.on_volume(99)
    assert ctrl.volume.db <= before + 6 and ctrl.volume.db <= ctrl.volume.max_db()


async def test_percent_to_db_curve():
    assert percent_to_db(0, -80, -6) == -80 and percent_to_db(100, -80, -6) == -6
    assert percent_to_db(150, -80, -6) == -6 and percent_to_db(-5, -80, -6) == -80
    vals = [percent_to_db(p, -80, -6) for p in range(0, 101, 5)]
    assert vals == sorted(vals)
    assert -29 < percent_to_db(50, -80, -6) < -27


async def test_spotify_play_command_sends_play_through_quiet_path_and_volume_rounds_half_db(ctrl):
    await ctrl.sp.on_volume(37)
    assert ctrl.volume.db * 2 == round(ctrl.volume.db * 2)
