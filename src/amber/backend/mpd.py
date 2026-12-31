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
CALL_TIMEOUT_S = 15
POLL_TIMEOUT_S = 3
CONNECT_TIMEOUT_S = 3
SEEK_TIMEOUT_S = 8          # shorter than a call: a seek on a stalled HTTP stream wedges MPD, and the panel gives up after 8 s anyway


class MpdError(Exception):
    """An MPD command failed or MPD is not reachable (the message is safe to show)."""


def empty_now(source: str | None = "nas") -> dict:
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
        self.queue_sig: tuple | None = None            # (playlist version, songid, random, repeat) of the last poll: the NAS queue follows it
        self.cover_fn = None                           # song dict -> cover url (set by the NAS manager)
        self.client_factory = _MPDClient               # tests inject a fake
        self._connect_lock = asyncio.Lock()            # one connect at a time: the poll and a browse call used to race and leak a connection
        self._busy = 0                                 # commands in flight on the shared connection (the poll queues behind them)
        self._last_frag: dict | None = None

    async def call(self, name: str, *args, timeout: float | None = None):
        """Run one MPD command (lsinfo, find, list, addid, mount, ...) on the shared connection and return python-mpd2's result.
        MPD answers one command at a time per connection, so a slow command (seekcur on a stalled stream, a scan) holds the line
        for everything queued behind it: `timeout` (default CALL_TIMEOUT_S) bounds that."""
        if not self.connected and not await self._connect():
            raise MpdError("MPD is not reachable")
        c = self._c
        if c is None:                                   # dropped between the check and here
            raise MpdError("MPD is not reachable")
        self._busy += 1
        try:
            return await asyncio.wait_for(getattr(c, name)(*args), timeout or CALL_TIMEOUT_S)
        except asyncio.TimeoutError:
            await self._drop(c)
            raise MpdError(f"MPD {name} timed out") from None
        except Exception as e:
            if type(e).__name__ == "CommandError":     # MPD refused the command: the connection is fine
                raise MpdError(str(e)) from e
            await self._drop(c)
            raise MpdError(f"MPD {name} failed ({e})") from e
        finally:
            self._busy -= 1

    async def _connect(self) -> bool:
        if self.client_factory is None:
            if not self._warned:
                log.warning("python-mpd2 is not installed; running without MPD")
                self._warned = True
            return False
        async with self._connect_lock:
            if self.connected:                          # another caller connected while we waited
                return True
            c = self.client_factory()
            try:
                await asyncio.wait_for(c.connect(self.host, self.port), CONNECT_TIMEOUT_S)
            except Exception as e:
                if not self._warned:
                    log.info("MPD not reachable at %s:%s (%s); will keep trying", self.host, self.port, e)
                    self._warned = True
                try:
                    c.disconnect()
                except Exception:
                    pass
                return False
            self._c, self.connected, self._warned = c, True, False
            log.info("connected to MPD")
            return True

    async def _drop(self, only: object | None = None) -> None:
        """Forget the connection. `only`: act only on this client (another caller may already have replaced the shared one)."""
        if only is not None and self._c is not only:
            try:
                only.disconnect()
            except Exception:
                pass
            return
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
        c = self._c
        if c is None:
            return None
        try:
            st = await asyncio.wait_for(c.status(), POLL_TIMEOUT_S)
            song = await asyncio.wait_for(c.currentsong(), POLL_TIMEOUT_S)
        except Exception as e:
            if self._busy and isinstance(e, asyncio.TimeoutError):
                # our status is queued behind a slow command of someone else (a seek, a browse): that command has its own timeout
                # and drops the connection if MPD is really stuck. Dropping here would kill it (and the browse behind it) at once.
                log.debug("MPD poll waited behind a running command (%d in flight)", self._busy)
                return dict(self._last_frag) if self._last_frag else None
            log.warning("MPD poll failed (%s)", e or type(e).__name__)
            await self._drop(c)
            return None
        self.queue_sig = (st.get("playlist"), st.get("songid"), st.get("random"), st.get("repeat"), st.get("single"))
        cover = None
        if self.cover_fn is not None and song:
            try:
                cover = self.cover_fn(song)
            except Exception:
                log.exception("cover lookup failed")
        self._last_frag = {
            "title": song.get("title") or song.get("file", "").rsplit("/", 1)[-1],
            "artist": song.get("artist", ""), "album": song.get("album", ""),
            "duration": _num(st.get("duration", song.get("duration"))),
            "position": _num(st.get("elapsed")),
            "updated_at": time.time(), "playing": st.get("state") == "play", "cover_url": cover,
        }
        return dict(self._last_frag)

    async def command(self, name: str) -> None:
        """play | pause | toggle | next | prev. Every await has a timeout: a hung MPD must not hang the caller."""
        if not self.connected:
            return
        c = self._c
        self._busy += 1
        try:
            if name == "toggle":
                st = await asyncio.wait_for(c.status(), CALL_TIMEOUT_S)
                name = "pause" if st.get("state") == "play" else "play"
            if name == "play":
                await asyncio.wait_for(c.play(), CALL_TIMEOUT_S)
            elif name == "pause":
                await asyncio.wait_for(c.pause(1), CALL_TIMEOUT_S)
            elif name == "next":
                await asyncio.wait_for(c.next(), CALL_TIMEOUT_S)
            elif name == "prev":
                await asyncio.wait_for(c.previous(), CALL_TIMEOUT_S)
        except Exception as e:
            log.warning("MPD command %s failed (%s)", name, repr(e))
            await self._drop(c)                        # only if the poll has not already replaced the client
        finally:
            self._busy -= 1

    async def seek(self, position: float) -> None:
        """Seek within the current song (MPD `seekcur`, absolute seconds)."""
        await self.call("seekcur", f"{max(0.0, float(position)):.3f}", timeout=SEEK_TIMEOUT_S)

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
        from amber.backend.mpd_fake import FakeMpdLibrary       # the NAS side (mounts, library, queue): see mpd_fake.py
        self.lib = FakeMpdLibrary()
        self.cover_fn = None

    @property
    def queue_sig(self) -> tuple:
        return (self.lib.version, self.lib.cur, self.lib.random, self.lib.repeat, self.lib.single)

    async def call(self, name: str, *args):
        before = self.lib.cur
        self._position()
        r = await self.lib.call(name, *args)
        if name in ("play", "playid", "stop", "clear", "deleteid", "delete"):
            self.playing = self.lib.state == "play"
        if self.lib.cur != before:
            self._pos, self._t0 = 0.0, time.monotonic()
        return r

    def _lib_song(self) -> dict | None:
        lib = self.lib
        return lib.queue[lib.cur] if lib.cur is not None and lib.cur < len(lib.queue) else None

    def _position(self) -> float:
        if self.playing:
            self._pos += time.monotonic() - self._t0
        self._t0 = time.monotonic()
        song = self._lib_song()
        dur = float(song.get("duration") or 0) if song else self.TRACKS[self.index][3]
        if dur and self._pos >= dur:
            self._pos = 0.0
            if song:
                self.lib.cur = (self.lib.cur + 1) % len(self.lib.queue)
            else:
                self.index = (self.index + 1) % len(self.TRACKS)
        return self._pos

    async def poll(self) -> dict | None:
        pos = self._position()
        song = self._lib_song()
        if song:
            cover = self.cover_fn(song) if self.cover_fn else None
            return {"title": song.get("title") or song["file"].rsplit("/", 1)[-1], "artist": song.get("artist", ""), "album": song.get("album", ""),
                    "duration": float(song.get("duration") or 0), "position": pos, "updated_at": time.time(), "playing": self.playing, "cover_url": cover}
        title, artist, album, dur = self.TRACKS[self.index]
        return {"title": title, "artist": artist, "album": album, "duration": dur, "position": pos,
                "updated_at": time.time(), "playing": self.playing, "cover_url": None}

    async def seek(self, position: float) -> None:
        self._position()
        self._pos = max(0.0, float(position))

    async def command(self, name: str) -> None:
        self._position()
        if name == "toggle":
            self.playing = not self.playing
        elif name == "play":
            self.playing = True
        elif name == "pause":
            self.playing = False
        elif name in ("next", "prev"):
            step = 1 if name == "next" else -1
            if self._lib_song():
                self.lib.cur = (self.lib.cur + step) % len(self.lib.queue)
                self.lib._bump()
            else:
                self.index = (self.index + step) % len(self.TRACKS)
            self._pos = 0.0
        self.lib.state = "play" if self.playing else "pause"

    async def close(self) -> None:
        pass
