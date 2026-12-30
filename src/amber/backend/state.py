"""Persistent runtime state (data/state.json): remembered volumes, source, standby.

Writes are debounced and run in a worker thread so the event loop never blocks on fsync.
"""
from __future__ import annotations

import asyncio
import logging

from amber import jsonio, paths

log = logging.getLogger("amber.state")

DEFAULT = {"speakers_db": None, "headphones_db": None, "source": "nas", "standby": False, "recent_queries": [], "recent_searches_youtube": [],
           "context_played": {}}     # spotify context uri -> last played (epoch s), newest 500


def load() -> dict:
    try:
        data = jsonio.read_json(paths.STATE, {}) or {}
    except ValueError:
        log.warning("state.json is corrupt; starting fresh")
        data = {}
    return {**DEFAULT, **{k: v for k, v in data.items() if k in DEFAULT}}


class StateWriter:
    def __init__(self, delay: float = 1.0):
        self.delay = delay
        self._data: dict | None = None
        self._handle: asyncio.TimerHandle | None = None
        self._lock = asyncio.Lock()

    def request(self, data: dict) -> None:
        """Schedule a write of `data` (latest wins)."""
        self._data = dict(data)
        if self._handle is None:
            self._handle = asyncio.get_running_loop().call_later(
                self.delay, lambda: asyncio.get_running_loop().create_task(self.flush()))

    async def flush(self, data: dict | None = None) -> None:
        if data is not None:
            self._data = dict(data)
        if self._handle:
            self._handle.cancel()
            self._handle = None
        if self._data is None:
            return
        data, self._data = self._data, None
        async with self._lock:
            try:
                await asyncio.to_thread(jsonio.atomic_write_json, paths.STATE, data)
            except OSError as e:
                log.error("could not write state.json: %s", e)
