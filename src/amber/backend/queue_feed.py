"""Background feeder for "add album/playlist to the Spotify queue".

Spotify's queue endpoint takes one uri per call, so a 50-track album is 50 calls: far longer than the panel's 8 s request
timeout. The controller replies at once with the track count; this feeder adds the tracks one by one afterwards, in order,
paced to stay inside Spotify's rate limit, and reports through short top-bar notices ("QUEUED 10 OF 50", then
"ADDED 50 TRACKS TO QUEUE", or what went wrong). A later "play now" or queue edit cancels what is still pending; the same
album tapped again while it is being added (or an instant after) is ignored.
"""
from __future__ import annotations

import asyncio
import collections
import logging
from typing import Awaitable, Callable

log = logging.getLogger("amber.queue_feed")

PACE_S = 0.25            # pause between two queue calls (about 4 per second)
PACE_MAX_S = 2.0         # the pause grows up to this after a 429
NOTICE_EVERY = 10        # progress notice after every N tracks
RATE_RETRIES = 3         # extra tries for one track after a 429 (Spotify's Retry-After is waited out each time)
DUP_WINDOW_S = 2.0       # the same uri again within this long after the first tap is a repeated tap, even if it already finished
RETRY_AFTER_MAX_S = 30.0


class RateLimited(Exception):
    """Spotify answered 429 even after the API client's own retries. `retry_after` in seconds."""

    def __init__(self, retry_after: float = 2.0):
        super().__init__(f"rate limited, retry after {retry_after:g}s")
        self.retry_after = retry_after


class QueueFeeder:
    """`add_one(uri, use_web) -> (use_web, needs_reauth)` adds one track (raises RateLimited on 429, any other exception, e.g. CommandError
    "not connected", when the sink is gone); `notify(text)` shows a top-bar note; `spawn(coro) -> Task` starts the worker."""

    def __init__(self, add_one: Callable[[str, bool], Awaitable[tuple[bool, bool]]], notify: Callable[[str], None],
                 spawn: Callable[[Awaitable], asyncio.Task], *, clock: Callable[[], float],
                 sleep: Callable[[float], Awaitable] = asyncio.sleep, pace_s: float = PACE_S,
                 notice_every: int = NOTICE_EVERY, dup_window_s: float = DUP_WINDOW_S):
        self._add_one, self._notify, self._spawn, self._clock, self._sleep = add_one, notify, spawn, clock, sleep
        self.pace_s, self._pace0, self.notice_every, self.dup_window_s = pace_s, pace_s, notice_every, dup_window_s
        self.pending: collections.deque[str] = collections.deque()
        self.task: asyncio.Task | None = None
        self.total = 0              # tracks accepted in the current run
        self.done = 0               # tracks added in the current run
        self._recent: dict[str, float] = {}      # key -> time of its tap (repeated-tap guard)
        self.use_web = True

    @property
    def busy(self) -> bool:
        return self.task is not None

    def duplicate(self, key: str) -> bool:
        now = self._clock()
        self._recent = {k: t for k, t in self._recent.items() if now - t < self.dup_window_s or (k == key and self.busy)}
        return key in self._recent

    def mark(self, key: str) -> bool:
        """Record a tap handled outside the feeder (one track added inline). False: a repeated tap, do nothing."""
        if self.duplicate(key):
            return False
        self._recent[key] = self._clock()
        return True

    def unmark(self, key: str) -> None:
        self._recent.pop(key, None)

    def submit(self, uris: list[str], key: str | None, use_web: bool = True) -> bool:
        """Queue `uris` behind whatever is pending. False: a repeated tap on `key`, nothing added. `key` None: no repeated-tap guard
        (a single track: the same one may be queued several times)."""
        if key is not None:
            if self.duplicate(key):
                return False
            self._recent[key] = self._clock()
        self.pending.extend(uris)
        self.total += len(uris)
        if self.task is None:
            self.use_web = use_web
            self.task = self._spawn(self._run())
        return True

    def cancel(self) -> bool:
        """Drop what is still pending (a play-now or a queue edit took over). True when something was dropped."""
        dropped = bool(self.pending) or self.task is not None
        left = len(self.pending)
        self.pending.clear()
        self._recent.clear()
        t, self.task = self.task, None
        if t is not None:
            t.cancel()
        if left:
            self._notify(f"QUEUE: {self.done} OF {self.total} ADDED, REST CANCELLED")
        self.total = self.done = 0
        self.pace_s = self._pace0
        return dropped

    async def _run(self) -> None:
        me = asyncio.current_task()
        problem = ""
        try:
            while self.pending:
                uri = self.pending[0]
                try:
                    await self._add(uri)
                except asyncio.CancelledError:
                    raise
                except RateLimited:
                    problem = "SPOTIFY RATE LIMIT"
                    break
                except Exception as e:
                    log.warning("spotify queue: %s; dropping %d pending tracks", e, len(self.pending))
                    problem = "SPOTIFY NOT CONNECTED" if "not connected" in str(e) else "SPOTIFY REFUSED"
                    break
                self.pending.popleft()
                self.done += 1
                if self.pending and self.total > 1 and self.done % self.notice_every == 0:
                    self._notify(f"QUEUED {self.done} OF {self.total}")
                if self.pending:
                    await self._sleep(self.pace_s)
            if self.total > 1 or problem:
                if problem:
                    self._notify(f"QUEUED {self.done} OF {self.total} - {problem}")
                else:
                    self._notify(f"ADDED {self.done} TRACKS TO QUEUE")
        finally:
            if self.task is me:                       # not when cancel() already started over
                self.pending.clear()
                self.task = None
                self.total = self.done = 0
                self.pace_s = self._pace0

    async def _add(self, uri: str) -> None:
        for attempt in range(RATE_RETRIES + 1):
            try:
                self.use_web, _ = await self._add_one(uri, self.use_web)
                return
            except RateLimited as e:
                if attempt == RATE_RETRIES:
                    raise
                log.info("spotify queue: 429, waiting %.1fs (try %d)", e.retry_after, attempt + 1)
                self.pace_s = min(PACE_MAX_S, self.pace_s * 2)
                await self._sleep(min(max(e.retry_after, 0.0), RETRY_AFTER_MAX_S))
