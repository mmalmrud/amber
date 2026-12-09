"""MPD client (python-mpd2, asyncio). Polls status once a second; absence is normal.

`MockMpd` plays a few fake tracks so the UI can be developed without a music server.
"""
from __future__ import annotations

import asyncio
import logging
import time

try:
    from mpd.asyncio import MPDClient as _MPDClient
except ImportError:                    # pragma: no cover
    _MPDClient = None

log = logging.getLogger("amber.mpd")


def empty_now(source: str = "nas") -> dict:
    return {"source": source, "title": "", "artist": "", "album": "", "duration": 0, "position": 0,
            "updated_at": 0, "playing": False, "cover_url": None}


def _num(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


class MpdService:
    def __init__(self, host: str = "127.0.0.1", port: int = 6600):
        self.host, self.port = host, port
        self.connected = False
        self._c = None
        self._warned = False

    async def _connect(self) -> bool:
        if _MPDClient is None:
            if not self._warned:
                log.warning("python-mpd2 is not installed; running without MPD")
                self._warned = True
            return False
        c = _MPDClient()
        try:
            await asyncio.wait_for(c.connect(self.host, self.port), 3)
        except Exception as e:
            if not self._warned:
                log.info("MPD not reachable at %s:%s (%s); will keep trying", self.host, self.port, e)
                self._warned = True
            return False
        self._c, self.connected, self._warned = c, True, False
        log.info("connected to MPD")
        return True

    async def _drop(self) -> None:
        self.connected = False
        c, self._c = self._c, None
        if c is not None:
            try:
                c.disconnect()
            except Exception:
                pass

    async def poll(self) -> dict | None:
        """Return a `now` fragment (without source) or None when MPD is unreachable."""
        if not self.connected and not await self._connect():
            return None
        try:
            st = await asyncio.wait_for(self._c.status(), 3)
            song = await asyncio.wait_for(self._c.currentsong(), 3)
        except Exception as e:
            log.warning("MPD poll failed (%s)", e)
            await self._drop()
            return None
        return {
            "title": song.get("title") or song.get("file", "").rsplit("/", 1)[-1],
            "artist": song.get("artist", ""), "album": song.get("album", ""),
            "duration": _num(st.get("duration", song.get("duration"))),
            "position": _num(st.get("elapsed")),
            "updated_at": time.time(), "playing": st.get("state") == "play", "cover_url": None,
        }

    async def command(self, name: str) -> None:
        """play | pause | toggle | next | prev"""
        if not self.connected:
            return
        try:
            if name == "toggle":
                st = await self._c.status()
                name = "pause" if st.get("state") == "play" else "play"
            if name == "play":
                await self._c.play()
            elif name == "pause":
                await self._c.pause(1)
            elif name == "next":
                await self._c.next()
            elif name == "prev":
                await self._c.previous()
        except Exception as e:
            log.warning("MPD command %s failed (%s)", name, e)
            await self._drop()

    async def close(self) -> None:
        await self._drop()


class MockMpd:
    TRACKS = [("Mock Track One", "The Fakes", "Test Album", 215.0),
              ("Mock Track Two", "The Fakes", "Test Album", 187.0),
              ("Another Mock", "Dev Quartet", "Bench Sessions", 342.0)]

    def __init__(self):
        self.connected = True
        self.index = 0
        self.playing = False
        self._pos = 0.0
        self._t0 = time.monotonic()

    def _position(self) -> float:
        if self.playing:
            self._pos += time.monotonic() - self._t0
        self._t0 = time.monotonic()
        dur = self.TRACKS[self.index][3]
        if self._pos >= dur:
            self._pos, self.index = 0.0, (self.index + 1) % len(self.TRACKS)
        return self._pos

    async def poll(self) -> dict | None:
        pos = self._position()
        title, artist, album, dur = self.TRACKS[self.index]
        return {"title": title, "artist": artist, "album": album, "duration": dur, "position": pos,
                "updated_at": time.time(), "playing": self.playing, "cover_url": None}

    async def command(self, name: str) -> None:
        self._position()
        if name == "toggle":
            self.playing = not self.playing
        elif name == "play":
            self.playing = True
        elif name == "pause":
            self.playing = False
        elif name in ("next", "prev"):
            self.index = (self.index + (1 if name == "next" else -1)) % len(self.TRACKS)
            self._pos = 0.0

    async def close(self) -> None:
        pass
