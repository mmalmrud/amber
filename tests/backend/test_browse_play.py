"""browse.play actions (now/next/queue/from_here + shuffle) and browse.recent_queries, against a fake Soloist."""
import asyncio

import pytest
import pytest_asyncio

from amber.backend import controller as C
from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd

pytestmark = pytest.mark.asyncio
TRACKS = [f"spotify:track:t{i}" for i in range(80)]


class Solo:
    """Fake Soloist: skip_next advances through TRACKS like a context playing from its first track."""
    connected, logged_in = True, True

    def __init__(self):
        self.sent, self.now, self.pos = [], {"uri": None}, 0

    async def send(self, command, **args):
        self.sent.append((command, args))
        if command == "play":
            self.pos = 0
            self.now = {"uri": TRACKS[0]}
        elif command == "skip_next":
            self.pos += 1
            self.now = {"uri": TRACKS[self.pos]}
        return True

    async def run(self): pass
    async def close(self): pass


class Hub:
    async def open(self, path, offset=0):
        n = 60 if path == "spotify:playlist:big" else 3
        items = [{"type": "track", "uri": TRACKS[i], "name": str(i)} for i in range(offset, min(n, offset + 20))]
        return {"items": items, "next_offset": offset + 20 if offset + 20 < n else None}


@pytest_asyncio.fixture
async def ctrl(env, monkeypatch):
    monkeypatch.setattr(C, "SKIP_SETTLE_S", 0)
    c = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t")
    c.spotify = Solo()
    c.browse = Hub()
    yield c
    c.spotify = None
    await c.writer.flush()


async def play(c, **a):
    return await c.handle_cmd(None, "browse.play", a)


async def test_now_with_shuffle(ctrl):
    assert await play(ctrl, path="spotify:album:al1", action="now", shuffle=True) == {"action": "now"}
    assert ctrl.spotify.sent == [("play", {"uri": "spotify:album:al1"}), ("set_shuffle", {"enabled": True})]
    ctrl.spotify.sent.clear()
    await play(ctrl, path="spotify:track:t1")
    assert ctrl.spotify.sent == [("play", {"uri": "spotify:track:t1"})]
    with pytest.raises(CommandError):
        await play(ctrl, path="spotify:album:al1", shuffle="yes")
    with pytest.raises(CommandError):
        await play(ctrl, path="spotify:album:al1", action="explode")


async def test_queue_and_next_are_add_to_queue(ctrl):
    r = await play(ctrl, uri="spotify:track:t5", action="queue")
    assert r == {"action": "queue", "added": 1, "capped": False}
    r = await play(ctrl, uri="spotify:album:al1", action="next")
    assert r["added"] == 3 and not r["capped"]
    assert [a for c, a in ctrl.spotify.sent if c == "add_to_queue"] == [{"uri": "spotify:track:t5"}, *({"uri": t} for t in TRACKS[:3])]
    assert not any(c == "play" for c, _ in ctrl.spotify.sent)


async def test_queue_of_a_playlist_is_capped_at_50(ctrl):
    ctrl.spotify.sent.clear()
    r = await play(ctrl, uri="spotify:playlist:big", action="queue")
    assert r == {"action": "queue", "added": 50, "capped": True}
    assert len(ctrl.spotify.sent) == 50
    with pytest.raises(CommandError):
        await play(ctrl, uri="spotify:artist:a1", action="queue")
    ctrl.spotify = None
    with pytest.raises(CommandError, match="not connected"):
        await play(ctrl, uri="spotify:track:t1", action="queue")


async def test_from_here_skips_to_the_track(ctrl):
    r = await play(ctrl, path="spotify:playlist:pl1", action="from_here", from_item_id=TRACKS[4], index=4)
    assert r == {"action": "from_here", "mode": "context"}
    await ctrl._from_here
    sent = ctrl.spotify.sent
    assert sent[0] == ("play", {"uri": "spotify:playlist:pl1"}) and ("set_shuffle", {"enabled": False}) in sent
    assert [c for c, _ in sent].count("skip_next") == 4 and ctrl.spotify.now["uri"] == TRACKS[4]


async def test_from_here_without_index_stops_when_matched(ctrl):
    await play(ctrl, path="spotify:album:al1", action="from_here", from_item_id=TRACKS[2])
    await ctrl._from_here
    assert [c for c, _ in ctrl.spotify.sent].count("skip_next") == 2


async def test_from_here_too_far_or_no_context_plays_track_alone(ctrl):
    r = await play(ctrl, path="spotify:playlist:big", action="from_here", from_item_id=TRACKS[70], index=70)
    assert r["mode"] == "alone" and ctrl.spotify.sent == [("play", {"uri": TRACKS[70]})]
    ctrl.spotify.sent.clear()
    r = await play(ctrl, path="spotify:saved_tracks", action="from_here", from_item_id=TRACKS[1], index=1)
    assert r["mode"] == "alone" and ctrl.spotify.sent == [("play", {"uri": TRACKS[1]})]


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
