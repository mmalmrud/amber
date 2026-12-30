"""browse.play actions (now/next/queue/from_here + shuffle) and browse.recent_queries, against a fake Soloist."""
import asyncio

import pytest
import pytest_asyncio

from amber.backend import controller as C
from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd
from amber.backend.spotify_api import NeedsReauth, SpotifyApiError

pytestmark = pytest.mark.asyncio
TRACKS = [f"spotify:track:t{i}" for i in range(80)]


class Solo:
    """Fake Soloist: records commands."""
    connected, logged_in = True, True

    def __init__(self):
        self.sent, self.now = [], {"uri": None}

    async def send(self, command, **args):
        self.sent.append((command, args))
        return True

    async def run(self): pass
    async def close(self): pass


class Web:
    """Fake SpotifyWeb player API: records calls; `fail` makes every call raise it."""
    signed_in, display_name, on_change = True, "X", None
    needs_reauth = False

    def __init__(self):
        self.calls, self.fail, self.moved = [], None, False

    async def play(self, device, **kw):
        self.calls.append(("play", device, kw))
        if self.fail:
            raise self.fail

    async def ensure_active(self, device, play=False):
        self.calls.append(("ensure_active", device, play))
        return self.moved

    async def skip(self, device, direction):
        self.calls.append(("skip", device, direction))

    async def queue(self, device, uri):
        self.calls.append(("queue", device, uri))
        if self.fail:
            raise self.fail

    async def close(self): pass


class Hub:
    async def open(self, path, offset=0):
        n = 60 if path == "spotify:playlist:big" else 3
        items = [{"type": "track", "uri": TRACKS[i], "name": str(i)} for i in range(offset, min(n, offset + 20))]
        return {"items": items, "next_offset": offset + 20 if offset + 20 < n else None}


@pytest_asyncio.fixture
async def ctrl(env, monkeypatch):
    c = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t")
    c.spotify = Solo()
    c.browse = Hub()
    c.spotify_web = Web()
    c.sleeps, c.notices = [], []

    async def nosleep(t):                       # the feeder's pacing and 429 waits: recorded, not waited
        c.sleeps.append(t)
        await asyncio.sleep(0)
    c.queue_feed._sleep = nosleep
    c.queue_feed._notify = c.notices.append
    yield c
    c.spotify = None
    await c.writer.flush()


async def play(c, **a):
    return await c.handle_cmd(None, "browse.play", a)


async def drained(c):
    """Wait for the background queue worker (tracks after the first of an album/playlist add)."""
    if c.queue_feed.task is not None:
        await c.queue_feed.task


async def test_now_plays_context_through_the_web_api(ctrl):
    assert await play(ctrl, path="spotify:album:al1", action="now") == {"action": "now"}
    assert await play(ctrl, path="spotify:album:al1", action="now", shuffle=True) == {"action": "now"}
    await play(ctrl, path="spotify:track:t1")
    assert ctrl.spotify_web.calls == [
        ("play", "Amber", {"shuffle": False, "context_uri": "spotify:album:al1", "offset": None, "fallback_offset": None}),
        ("play", "Amber", {"shuffle": True, "context_uri": "spotify:album:al1", "offset": None, "fallback_offset": None}),
        ("play", "Amber", {"shuffle": False, "uris": ["spotify:track:t1"]})]
    assert ctrl.spotify.sent == []                       # Soloist is not driven when the Web API works
    with pytest.raises(CommandError):
        await play(ctrl, path="spotify:album:al1", shuffle="yes")
    with pytest.raises(CommandError):
        await play(ctrl, path="spotify:album:al1", action="explode")


async def test_queue_and_next_use_the_web_queue(ctrl):
    r = await play(ctrl, uri="spotify:track:t5", action="queue")
    assert r == {"action": "queue", "added": 1, "capped": False}
    r = await play(ctrl, uri="spotify:album:al1", action="next")
    assert r["added"] == 3 and not r["capped"]
    await drained(ctrl)
    assert [c[2] for c in ctrl.spotify_web.calls if c[0] == "queue"] == ["spotify:track:t5", *TRACKS[:3]]
    assert ctrl.spotify.sent == []


async def test_queue_falls_back_to_soloist_and_is_capped(ctrl):
    ctrl.spotify_web.fail = SpotifyApiError("boom", 500)
    r = await play(ctrl, uri="spotify:playlist:big", action="queue")
    assert r == {"action": "queue", "added": 50, "capped": True}
    await drained(ctrl)
    assert len(ctrl.spotify_web.calls) == 1               # the Web API is not retried for every track once it failed
    assert len(ctrl.spotify.sent) == 50 and ctrl.spotify.sent[0] == ("add_to_queue", {"uri": TRACKS[0]})
    with pytest.raises(CommandError):
        await play(ctrl, uri="spotify:artist:a1", action="queue")
    ctrl.spotify = None
    with pytest.raises(CommandError, match="not connected"):
        await play(ctrl, uri="spotify:track:t1", action="queue")


async def test_queue_replies_before_any_track_and_keeps_the_order(ctrl):
    gate = asyncio.Event()
    web = ctrl.spotify_web
    orig = web.queue

    async def slow(device, uri):
        await orig(device, uri)
        if len(web.calls) == 1:                           # hold the feeder on its first track
            await gate.wait()
    web.queue = slow
    r = await play(ctrl, uri="spotify:playlist:big", action="queue")
    assert r == {"action": "queue", "added": 50, "capped": True}
    await asyncio.sleep(0.01)
    assert len(web.calls) == 1                            # replied before the feeder added anything, it is held on the first
    r = await play(ctrl, uri="spotify:track:t79", action="next")
    assert r == {"action": "next", "added": 1, "capped": False}   # queued behind the pending tracks, not before them
    gate.set()
    await drained(ctrl)
    assert [c[2] for c in web.calls] == [*TRACKS[:50], TRACKS[79]]
    assert not ctrl.queue_feed.busy and not ctrl.queue_feed.pending


async def test_queue_worker_drops_the_rest_when_soloist_goes_away(ctrl):
    ctrl.spotify_web.fail = SpotifyApiError("boom", 500)
    sent = ctrl.spotify.sent

    async def send(command, **args):
        sent.append((command, args))
        return len(sent) < 3
    ctrl.spotify.send = send
    r = await play(ctrl, uri="spotify:album:al1", action="queue")
    assert r["added"] == 3
    await drained(ctrl)
    assert len(sent) == 3 and not ctrl.queue_feed.busy and not ctrl.queue_feed.pending


async def test_from_here_plays_context_with_offset(ctrl):
    r = await play(ctrl, path="spotify:playlist:pl1", action="from_here", from_item_id=TRACKS[70], index=70)
    assert r == {"action": "from_here", "mode": "context"}
    assert ctrl.spotify_web.calls == [("play", "Amber", {"shuffle": False, "context_uri": "spotify:playlist:pl1",
                                                         "offset": {"uri": TRACKS[70]}, "fallback_offset": {"position": 70}})]
    ctrl.spotify_web.calls.clear()
    await play(ctrl, path="spotify:album:al1", action="from_here", from_item_id=TRACKS[2])
    assert ctrl.spotify_web.calls[0][2]["fallback_offset"] is None and ctrl.spotify.sent == []


async def test_from_here_without_a_context_plays_the_track_alone(ctrl):
    r = await play(ctrl, path="spotify:saved_tracks", action="from_here", from_item_id=TRACKS[1], index=1)
    assert r == {"action": "from_here", "mode": "alone"}
    assert ctrl.spotify_web.calls == [("play", "Amber", {"shuffle": None, "uris": [TRACKS[1]]})]


async def test_device_name_comes_from_settings(ctrl):
    ctrl.cfg["spotify"]["device_name"] = "Other"
    await play(ctrl, path="spotify:album:al1")
    assert ctrl.spotify_web.calls[0][1] == "Other"


async def test_falls_back_to_soloist_context_only_without_web_api(ctrl):
    ctrl.spotify_web.signed_in = False
    r = await play(ctrl, path="spotify:playlist:pl1", action="from_here", from_item_id=TRACKS[4], index=4)
    assert r == {"action": "from_here", "mode": "context"} and ctrl.spotify_web.calls == []
    assert ctrl.spotify.sent == [("play", {"uri": "spotify:playlist:pl1"}), ("set_shuffle", {"enabled": False})]


async def test_needs_reauth_is_reported_and_playback_still_starts(ctrl):
    ctrl.spotify_web.fail = NeedsReauth("403", 403)
    r = await play(ctrl, path="spotify:album:al1", action="now", shuffle=True)
    assert r == {"action": "now", "needs_reauth": True}
    assert ("play", {"uri": "spotify:album:al1"}) in ctrl.spotify.sent and ("set_shuffle", {"enabled": True}) in ctrl.spotify.sent
    r = await play(ctrl, uri="spotify:track:t5", action="queue")
    assert r["needs_reauth"] is True


async def test_web_error_falls_back_without_reauth(ctrl):
    ctrl.spotify_web.fail = SpotifyApiError("device not found", 404)
    r = await play(ctrl, path="spotify:album:al1")
    assert r == {"action": "now"} and ctrl.spotify.sent[0] == ("play", {"uri": "spotify:album:al1"})


async def test_recent_queries_dedupe_prefixes_cap_and_persist(ctrl):
    cmd = lambda **a: ctrl.handle_cmd(None, "browse.recent_queries", a)   # noqa: E731
    assert await cmd() == []
    await cmd(add="mil")
    assert await cmd(add="  Miles   Davis ") == ["Miles Davis"]          # extends "mil": replaces it, whitespace squeezed
    for i in range(10):
        r = await cmd(add=f"q{i}")
    assert len(r) == 8 and r[0] == "q9"
    assert (await cmd(add="q5"))[0] == "q5" and len(await cmd()) == 8
    await ctrl.writer.flush(ctrl._persisted())
    from amber.backend import state
    assert state.load()["recent_queries"][0] == "q5"
    assert await cmd(clear=True) == []


async def test_played_contexts_are_recorded_capped_and_persisted(ctrl, monkeypatch):
    monkeypatch.setattr(C, "CONTEXT_PLAYED_CAP", 3)
    await play(ctrl, path="spotify:album:al1")
    await play(ctrl, path="spotify:track:t1")                    # a lone track is not a context
    assert list(ctrl.context_played) == ["spotify:album:al1"]
    for i in range(4):
        ctrl._touch_context(f"spotify:playlist:p{i}")
        ctrl.context_played[f"spotify:playlist:p{i}"] = 1000 + i  # deterministic order for the cap
    ctrl._touch_context("spotify:playlist:p9")
    assert len(ctrl.context_played) == 3 and "spotify:playlist:p2" not in ctrl.context_played and "spotify:playlist:p3" in ctrl.context_played   # oldest dropped
    assert ctrl._persisted()["context_played"] is ctrl.context_played
    # Soloist events (context/track change while playing) count too
    await ctrl._on_spotify({"playing": True, "context_uri": "spotify:album:zz", "title": "T", "source": "spotify"})
    assert "spotify:album:zz" in ctrl.context_played


async def test_pause_never_touches_the_web_api(ctrl):
    ctrl.now = {**ctrl.now, "source": "spotify", "playing": True}
    await ctrl.transport("pause")
    assert ctrl.spotify_web.calls == [] and ctrl.spotify.sent == [("pause", {})]


async def test_transfer_hook_quiets_and_pins_soloist(ctrl):
    quiets = []
    ctrl.spotify.quiet = lambda: quiets.append(1)
    await ctrl._on_spotify_transfer("before")
    await ctrl._on_spotify_transfer("after")
    assert len(quiets) == 2 and ctrl.spotify.sent == [("set_volume", {"volume": 100})]


# ---- impl-queue: PLAY FROM HERE plays what the list shows (REVERSE), also without the Web API
async def test_from_here_reversed_plays_the_track_then_queues_the_following_in_shown_order(ctrl):
    following = [TRACKS[3], TRACKS[2], TRACKS[1], TRACKS[0]]
    r = await play(ctrl, path="spotify:playlist:pl1", action="from_here", from_item_id=TRACKS[4], index=4, following=following, order="reverse")
    assert r == {"action": "from_here", "mode": "order", "queued": 4}
    await drained(ctrl)
    calls = ctrl.spotify_web.calls
    assert calls[0] == ("play", "Amber", {"shuffle": False, "uris": [TRACKS[4]]})       # the track alone, not the context (that is not reversible)
    assert [c[2] for c in calls[1:]] == following


async def test_from_here_without_web_api_plays_the_track_and_queues_what_follows_not_the_context_start(ctrl):
    ctrl.spotify_web.signed_in = False
    r = await play(ctrl, path="spotify:playlist:pl1", action="from_here", from_item_id=TRACKS[4], index=4, following=[TRACKS[5], TRACKS[6]])
    assert r["mode"] == "order"
    await drained(ctrl)
    assert ctrl.spotify.sent == [("play", {"uri": TRACKS[4]}), ("set_shuffle", {"enabled": False}),
                                 ("add_to_queue", {"uri": TRACKS[5]}), ("add_to_queue", {"uri": TRACKS[6]})]


async def test_from_here_following_is_validated_and_capped(ctrl):
    r = await play(ctrl, path="spotify:playlist:pl1", action="from_here", from_item_id=TRACKS[1], index=1, order="reverse",
                   following=["x", 5, "spotify:album:a", *TRACKS[2:80]])
    assert r["queued"] == 50
    await drained(ctrl)
    assert [c[2] for c in ctrl.spotify_web.calls[1:]] == TRACKS[2:52]


async def test_youtube_recent_searches_are_separate_capped_at_20_and_persist(ctrl):
    cmd = lambda **a: ctrl.handle_cmd(None, "browse.recent_queries", a)   # noqa: E731
    await cmd(add="spotify thing")
    assert await cmd(source="youtube") == []                      # YouTube has its own list
    for i in range(25):
        r = await cmd(add=f"video{i}", source="youtube")
    assert len(r) == 20 and r[0] == "video24" and r[-1] == "video5"
    assert await cmd() == ["spotify thing"]
    await ctrl.writer.flush(ctrl._persisted())
    from amber.backend import state
    assert state.load()["recent_searches_youtube"][0] == "video24" and state.load()["recent_queries"] == ["spotify thing"]
    assert await cmd(clear=True, source="youtube") == [] and await cmd() == ["spotify thing"]
