"""The background queue feeder (queue_feed.py) behind browse.play action=queue|next: reply first, then paced adds with notices,
429 handling, cancellation and the repeated-tap guard. Uses the fake Soloist / Web API of test_browse_play."""
import asyncio

import pytest

from amber.backend.spotify_api import SpotifyApiError
from test_browse_play import TRACKS, ctrl, drained, play  # noqa: F401  (ctrl is a fixture)

pytestmark = pytest.mark.asyncio


async def test_queue_reply_is_immediate_and_progress_is_reported(ctrl):
    r = await play(ctrl, uri="spotify:playlist:big", action="queue")
    assert r == {"action": "queue", "added": 50, "capped": True} and ctrl.queue_feed.busy
    assert ctrl.spotify_web.calls == []                    # nothing added when the reply went out
    await drained(ctrl)
    assert [c[2] for c in ctrl.spotify_web.calls] == TRACKS[:50]
    assert ctrl.notices == ["QUEUED 10 OF 50", "QUEUED 20 OF 50", "QUEUED 30 OF 50", "QUEUED 40 OF 50", "ADDED 50 TRACKS TO QUEUE"]
    assert len(ctrl.sleeps) == 49 and set(ctrl.sleeps) == {ctrl.queue_feed.pace_s} and ctrl.queue_feed.pace_s > 0   # paced
    assert not ctrl.queue_feed.busy and ctrl.queue_feed.total == 0


async def test_single_track_is_added_before_the_reply(ctrl):
    assert (await play(ctrl, uri="spotify:track:t5", action="queue"))["added"] == 1
    assert [c[2] for c in ctrl.spotify_web.calls] == ["spotify:track:t5"] and ctrl.notices == []


async def test_429_waits_retry_after_and_retries_the_same_track(ctrl):
    web, orig, hits = ctrl.spotify_web, ctrl.spotify_web.queue, []

    async def limited(device, uri):
        hits.append(uri)
        if len(hits) in (2, 3):                            # the second track is refused twice
            e = SpotifyApiError("slow down", 429)
            e.retry_after = 7.0
            raise e
        await orig(device, uri)
    web.queue = limited
    await play(ctrl, uri="spotify:album:al1", action="queue")
    await drained(ctrl)
    assert [c[2] for c in web.calls] == TRACKS[:3]         # in order, nothing lost or doubled
    assert hits == [TRACKS[0], TRACKS[1], TRACKS[1], TRACKS[1], TRACKS[2]]
    assert ctrl.sleeps.count(7.0) == 2 and ctrl.spotify.sent == []      # waited out, no Soloist fallback
    assert ctrl.notices == ["ADDED 3 TRACKS TO QUEUE"]


async def test_429_that_never_ends_stops_with_a_partial_result(ctrl):
    web, orig = ctrl.spotify_web, ctrl.spotify_web.queue

    async def limited(device, uri):
        if uri != TRACKS[0]:
            raise SpotifyApiError("slow down", 429)
        await orig(device, uri)
    web.queue = limited
    await play(ctrl, uri="spotify:album:al1", action="queue")
    await drained(ctrl)
    assert [c[2] for c in web.calls] == [TRACKS[0]] and ctrl.spotify.sent == []
    assert ctrl.notices == ["QUEUED 1 OF 3 - SPOTIFY RATE LIMIT"] and not ctrl.queue_feed.busy


async def test_a_repeated_tap_does_not_double_queue(ctrl):
    r1 = await play(ctrl, uri="spotify:album:al1", action="queue")
    r2 = await play(ctrl, uri="spotify:album:al1", action="queue")        # while running
    assert "duplicate" not in r1 and r2["duplicate"] is True
    await drained(ctrl)
    r3 = await play(ctrl, uri="spotify:album:al1", action="queue")        # an instant after it finished
    assert r3["duplicate"] is True and ctrl.queue_feed.task is None
    assert [c[2] for c in ctrl.spotify_web.calls] == TRACKS[:3]
    ctrl.queue_feed._clock = lambda: 1e9                                   # much later: a deliberate second add
    assert "duplicate" not in await play(ctrl, uri="spotify:album:al1", action="queue")
    await drained(ctrl)
    assert len(ctrl.spotify_web.calls) == 6


async def test_play_now_cancels_the_pending_tracks(ctrl):
    web, orig, gate = ctrl.spotify_web, ctrl.spotify_web.queue, asyncio.Event()

    async def slow(device, uri):                           # the first call is still in flight when play now arrives
        await gate.wait()
        await orig(device, uri)
    web.queue = slow
    await play(ctrl, uri="spotify:playlist:big", action="queue")
    await asyncio.sleep(0.01)
    await play(ctrl, path="spotify:album:al1", action="now")
    gate.set()
    await asyncio.sleep(0.01)
    assert [c for c in web.calls if c[0] == "queue"] == []                 # the in-flight call and the other 49 were dropped
    assert not ctrl.queue_feed.busy and not ctrl.queue_feed.pending
    assert ctrl.notices == ["QUEUE: 0 OF 50 ADDED, REST CANCELLED"]


async def test_a_queue_jump_cancels_the_pending_tracks(ctrl):
    """queue.jump on Spotify skips ahead through Soloist (_queue_jump); Spotify has no other queue edit."""
    skipped = []

    async def skip_next_n(n):
        skipped.append(n)
        return n
    ctrl.spotify.skip_next_n = skip_next_n
    await play(ctrl, uri="spotify:playlist:big", action="queue")
    await asyncio.sleep(0)
    ctrl.jump_wait_s = 0
    await ctrl._queue_jump(2)
    assert skipped == [2]
    assert not ctrl.queue_feed.busy and not ctrl.queue_feed.pending
    n = len([c for c in ctrl.spotify_web.calls if c[0] == "queue"])
    await asyncio.sleep(0.02)
    assert len([c for c in ctrl.spotify_web.calls if c[0] == "queue"]) == n


async def test_a_different_add_waits_behind_the_running_one(ctrl):
    await play(ctrl, uri="spotify:album:al1", action="queue")
    await play(ctrl, uri="spotify:track:t79", action="queue")
    await drained(ctrl)
    assert [c[2] for c in ctrl.spotify_web.calls] == [*TRACKS[:3], TRACKS[79]]


async def test_the_same_single_track_can_be_queued_several_times(ctrl):
    asked = []

    async def request_queue(now=False):
        asked.append(now)
    ctrl.spotify.request_queue = request_queue
    r1 = await play(ctrl, uri="spotify:track:t5", action="queue")
    r2 = await play(ctrl, uri="spotify:track:t5", action="queue")
    r3 = await play(ctrl, uri="spotify:track:t5", action="queue")
    assert all("duplicate" not in r for r in (r1, r2, r3))
    assert [c[2] for c in ctrl.spotify_web.calls] == ["spotify:track:t5"] * 3
    assert len(asked) == 3                # Soloist's queue is re-read after each add: that is the one truth


async def test_single_tracks_behind_a_running_album_add_are_not_dropped_as_duplicates(ctrl):
    await play(ctrl, uri="spotify:album:al1", action="queue")
    r1 = await play(ctrl, uri="spotify:track:t5", action="queue")
    r2 = await play(ctrl, uri="spotify:track:t5", action="queue")
    assert "duplicate" not in r1 and "duplicate" not in r2
    await drained(ctrl)
    assert [c[2] for c in ctrl.spotify_web.calls].count("spotify:track:t5") == 2