"""Spotify playing on another Connect device (a phone): Amber shows nothing, does not wake, never controls it.
A real SoloistClient is fed Soloist-shaped frames (it mirrors the whole account; `is_active` says whether Amber is the player)."""
import json

import pytest
import pytest_asyncio

from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd
from amber.backend.spotify import SoloistClient

pytestmark = pytest.mark.asyncio


class WS:
    closed = False

    def __init__(self):
        self.out = []

    async def send_str(self, s):
        self.out.append(json.loads(s))

    async def close(self): pass


class Web:
    signed_in, display_name, on_change, needs_reauth = True, "X", None, False

    def __init__(self):
        self.calls = []
        self.active = {"id": "phone", "name": "iPhone"}      # the account's active device (None: nothing active, 204)
        self.reads = 0

    async def active_player(self):
        self.reads += 1
        return self.active

    async def play(self, device, **kw):
        self.calls.append(("play", device, kw))

    async def ensure_active(self, device, play=False):
        self.calls.append(("ensure_active", device, play))
        return True

    async def skip(self, device, d):
        self.calls.append(("skip", device, d))

    async def queue(self, device, uri):
        self.calls.append(("queue", device, uri))

    async def close(self): pass


def state(active, status="playing", title="Song"):
    return {"type": "playback_state", "status": status, "is_active": active, "volume": 100,
            "item": {"uri": "spotify:track:abc", "decorations": {"identity": {"name": title}}},
            "context": {"uri": "spotify:playlist:p1"}, "position": {"position_ms": 1000, "timestamp_ms": 0}}


@pytest_asyncio.fixture
async def rig(env):
    sc = SoloistClient()
    sc.connected, sc._ws = True, WS()
    c = Controller(MockCamilla(), MockMpd(), spotify=sc, throttle_s=0.01, state_delay_s=0.01, version="t")
    c.spotify_web = Web()
    c.now = {**c.now, "source": "spotify"}
    c.events = []
    c.event = lambda name, data=None: c.events.append((name, data))
    yield c, sc
    c.spotify = None
    await c.writer.flush()


def sent(sc):
    return [m["command"] for m in sc._ws.out]


async def test_other_device_active_shows_nothing_and_does_not_wake(rig):
    c, sc = rig
    await sc.handle(state(False))
    assert c.now["source"] == "spotify" and not c.now["playing"] and not c.now["title"] and not c.now.get("uri")
    assert c.idle.playing is False


async def test_phone_playing_while_source_is_nas_is_ignored(rig):
    c, sc = rig
    c.now = {**c.now, "source": "nas"}
    await sc.handle(state(False))
    assert c.now["source"] == "nas" and not c.idle.playing


async def test_amber_active_shows_and_keeps_awake(rig):
    c, sc = rig
    await sc.handle(state(True))
    assert c.now["playing"] and c.now["title"] == "Song" and c.idle.playing


async def test_transfer_to_amber_appears_and_away_drops_at_once(rig):
    c, sc = rig
    await sc.handle(state(False))
    assert not c.now["playing"]
    await sc.handle(state(True))                      # phone -> Amber: same frame, only the flag flips
    assert c.now["playing"] and c.now["title"] == "Song" and c.idle.playing
    await sc.handle(state(False))                     # Amber -> phone
    assert not c.now["playing"] and not c.now["title"] and not c.idle.playing


async def test_flag_flip_alone_re_decides(rig):
    c, sc = rig
    await sc.handle(state(False))
    await sc.handle({"type": "auth_state", "logged_in": True, "is_active": True, "device_name": "Renamed"})
    assert c.now["playing"] and sc.device_name == "Renamed" and c._device_name() == "Renamed"
    await sc.handle({"type": "auth_state", "logged_in": True, "is_active": False})
    assert not c.now["playing"]


async def test_unknown_activity_counts_as_here(rig):
    c, sc = rig
    frame = state(True)
    del frame["is_active"]
    await sc.handle(frame)
    assert sc.active is None and c.now["playing"]


async def test_transport_and_seek_are_not_sent_to_the_other_device(rig):
    c, sc = rig
    await sc.handle(state(False))
    sc._ws.out.clear()
    for a in ("play", "pause", "next", "prev", "toggle"):
        await c.transport(a)
    with pytest.raises(CommandError):
        await c.handle_cmd(None, "transport.seek", {"position": 5})
    assert sent(sc) == [] and c.spotify_web.calls == []
    assert ("notice", {"text": "SPOTIFY IS PLAYING ON IPHONE", "key": "SPOTIFY IS PLAYING ON {device}", "params": {"device": "IPHONE"}}) in c.events
    assert not any(n == "toast" for n, _ in c.events)
    assert c.spotify_web.reads == 5                    # one /me/player read per command, no polling
    assert c.snapshot()["now"]["playing"] is False      # the top bar's play state follows state.now


async def test_transport_on_an_idle_amber_resumes_when_no_device_is_active(rig):
    c, sc = rig
    await sc.handle(state(False, status="paused"))
    c.spotify_web.active = None                        # 204: nothing active anywhere
    sc._ws.out.clear()
    await c.transport("toggle")
    await c.transport("next")
    assert sent(sc) == ["play", "skip_next"] and not any(n == "notice" for n, _ in c.events)
    c.spotify_web.active = {"id": "x", "name": "Amber"}   # Amber already active in the API, Soloist not flagged yet
    sc._ws.out.clear()
    await c.transport("prev")
    assert sent(sc) == ["skip_prev"]


async def test_legacy_spotify_play_blocked_only_while_another_device_is_active(rig):
    c, sc = rig
    await sc.handle(state(False))
    sc._ws.out.clear()
    with pytest.raises(CommandError):
        await c.handle_cmd(None, "spotify.play", {"uri": "spotify:album:alb"})
    assert sent(sc) == []
    c.spotify_web.active = None
    await c.handle_cmd(None, "spotify.play", {"uri": "spotify:album:alb"})
    assert sent(sc) == ["play"]


async def test_transport_works_when_amber_is_active(rig):
    c, sc = rig
    await sc.handle(state(True))
    sc._ws.out.clear()
    await c.transport("next")
    await c.transport("toggle")
    assert sent(sc) == ["skip_next", "pause"] and c.spotify_web.calls == []


async def test_queue_add_refused_and_queue_view_empty_when_elsewhere(rig):
    c, sc = rig
    await sc.handle(state(False))
    sc.queue = {"previous": [], "upcoming": [{"uid": "u", "item": {"uri": "spotify:track:zzz"}}]}
    with pytest.raises(CommandError):
        await c.handle_cmd(None, "browse.play", {"uri": "spotify:track:abc", "action": "queue"})
    assert c.spotify_web.calls == []
    q = await c.queues.get("spotify")
    assert q["upcoming"] == [] and q["current"] is None


async def test_browse_play_targets_amber_even_when_phone_is_active(rig):
    c, sc = rig
    await sc.handle({"type": "auth_state", "logged_in": True, "is_active": False, "device_name": "Amber"})
    await sc.handle(state(False))
    r = await c.handle_cmd(None, "browse.play", {"uri": "spotify:album:alb", "action": "now"})
    assert r["action"] == "now"
    (name, device, kw), = c.spotify_web.calls
    assert (name, device, kw["context_uri"]) == ("play", "Amber", "spotify:album:alb")
    assert not c.now["playing"]                       # shown only once Soloist says Amber is the player
    await sc.handle(state(True, title="Album track"))
    assert c.now["playing"] and c.now["title"] == "Album track"


async def test_phone_slider_while_elsewhere_does_not_move_amber_volume(rig):
    c, sc = rig
    await sc.handle(state(False))
    await c._on_spotify_volume(40)
    assert sent(sc) == []
