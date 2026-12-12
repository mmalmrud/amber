"""The NAS queue is MPD's queue (full editing), and the NAS play actions that fill it.

Queue items: MPD songs (`playlistinfo`) turned into the shared Item shape. Songs from a share keep their `nas:file:` uri and cover
(MPD albumart through /nas/art); DLNA items are http streams in MPD whose title/artist/album were tagged on add (addtagid) and whose
cover and uri come from `NasManager.streams`.
"""
from __future__ import annotations

import logging
import random
from typing import Any

from amber.backend.browse import BrowseError
from amber.backend.mpd import MpdError
from amber.backend.nas import MOUNT_PREFIX, NasManager, art_url
from amber.backend.nas_browse import NasProvider, enc
from amber.backend.queue import QueueError, make_queue

log = logging.getLogger("amber.nas")

PREVIOUS_SHOWN = 10
UPCOMING_MAX = 500
MODES = ("off", "all", "one")


def _int(x: Any) -> int | None:
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


class NasQueue:
    name = "NAS"
    capabilities = {"remove": True, "move": True, "clear": True, "jump": True, "add": True}

    def __init__(self, mpd: Any, nas: NasManager):
        self.mpd, self.nas = mpd, nas

    async def _call(self, name: str, *args: Any) -> Any:
        try:
            return await self.mpd.call(name, *args)
        except MpdError as e:
            raise QueueError(str(e)[:60]) from e

    def _item(self, s: dict, index: int | None, origin: str = "queue") -> dict:
        f = s.get("file", "")
        meta = self.nas.streams.get(f)
        image = uri = None
        title, artist, album = s.get("title"), s.get("artist"), s.get("album")
        if f.startswith(MOUNT_PREFIX) and "/" in f:
            sid, _, rel = f[len(MOUNT_PREFIX):].partition("/")
            uri, image = f"nas:file:{enc(sid)}:{enc(rel, '/')}", art_url(sid, rel)
        elif meta:
            uri = f"nas:item:{enc(meta['server'])}:{enc(meta['object'])}"
            image = art_url(meta["server"], meta["art"]) if meta.get("art") else None
            title, artist, album = title or meta.get("title"), artist or meta.get("artist"), album or meta.get("album")
        else:
            uri = f
        try:
            dur = float(s.get("duration") or s.get("time") or (meta or {}).get("duration") or 0)
        except (TypeError, ValueError):
            dur = 0.0
        return {"id": s["id"], "uri": uri, "type": "track", "name": title or f.rsplit("/", 1)[-1], "subtitle": " · ".join(x for x in (artist, album) if x),
                "image": image, "duration_ms": int(dur * 1000) if dur else None, "browsable": False, "playable": True,
                "origin": origin, "index": index, "jumpable": True}

    async def _snapshot(self) -> tuple[list[dict], int | None, dict]:
        songs = await self._call("playlistinfo")
        st = await self._call("status")
        return songs, _int(st.get("song")), st

    async def get(self) -> dict:
        try:
            songs, cur, st = await self._snapshot()
        except QueueError as e:
            return make_queue("nas", None, [], [], {}, note=str(e).upper())
        current = self._item(songs[cur], None) if cur is not None and cur < len(songs) else None
        before = songs[:cur] if current else []
        after = songs[cur + 1:] if current else songs
        previous = [self._item(s, i - len(before[-PREVIOUS_SHOWN:])) for i, s in enumerate(before[-PREVIOUS_SHOWN:])]
        upcoming = [self._item(s, i) for i, s in enumerate(after[:UPCOMING_MAX])]
        repeat = ("one" if st.get("single") == "1" else "all") if st.get("repeat") == "1" else "off"
        return make_queue("nas", current, previous, upcoming, self.capabilities, modes={"random": st.get("random") == "1", "repeat": repeat},
                          total=len(after) if len(after) > UPCOMING_MAX else None)

    async def _find(self, index: int | None, ident: str | None) -> tuple[dict, list[dict], int | None]:
        songs, cur, _ = await self._snapshot()
        start = cur + 1 if cur is not None else 0
        for i, s in enumerate(songs):
            if (ident is not None and s["id"] == str(ident)) or (ident is None and index is not None and i == start + index):
                return s, songs, cur
        raise QueueError("that track is no longer in the queue")

    async def jump(self, index: int | None = None, id: str | None = None) -> None:
        s, _, _ = await self._find(index, id)
        await self._call("playid", s["id"])

    async def remove(self, index: int | None = None, id: str | None = None) -> None:
        s, _, _ = await self._find(index, id)
        await self._call("deleteid", s["id"])

    async def move(self, frm: int, to: int) -> None:
        songs, cur, _ = await self._snapshot()
        start = cur + 1 if cur is not None else 0
        n = len(songs) - start
        if not (0 <= frm < n and 0 <= to < n):
            raise QueueError("that move is outside the queue")
        await self._call("moveid", songs[start + frm]["id"], start + to)

    async def clear(self) -> None:
        songs, cur, _ = await self._snapshot()
        if cur is None or cur >= len(songs):
            await self._call("clear")
        elif cur + 1 < len(songs):
            await self._call("delete", f"{cur + 1}:{len(songs)}")

    async def set_random(self, on: bool) -> None:
        await self._call("random", 1 if on else 0)

    async def set_repeat(self, mode: str) -> None:
        if mode not in MODES:
            raise QueueError("repeat must be off, all or one")
        await self._call("repeat", 0 if mode == "off" else 1)
        await self._call("single", 1 if mode == "one" else 0)


class NasPlayer:
    """browse.play for nas: uris: now | next | queue | from_here, on top of MPD."""

    def __init__(self, mpd: Any, nas: NasManager, provider: NasProvider):
        self.mpd, self.nas, self.provider = mpd, nas, provider

    async def _call(self, name: str, *args: Any) -> Any:
        try:
            return await self.mpd.call(name, *args)
        except MpdError as e:
            raise BrowseError(str(e)[:60]) from e

    async def _add(self, tracks: list[dict], pos: int | None) -> list[str]:
        ids = []
        for i, t in enumerate(tracks):
            r = await self._call("addid", t["url"], *([] if pos is None else [pos + i]))
            sid = r["id"] if isinstance(r, dict) else str(r)
            ids.append(sid)
            meta = t.get("meta")
            if meta:
                self.nas.remember_stream(t["url"], meta)
                for tag, key in (("Title", "title"), ("Artist", "artist"), ("Album", "album")):
                    if meta.get(key):
                        try:
                            await self.mpd.call("addtagid", sid, tag, meta[key])
                        except MpdError:
                            break                           # tagging is cosmetic: the stream plays without it
        return ids

    async def play(self, a: dict) -> dict:
        action = a.get("action") or ("from_here" if a.get("from_item_id") else "now")
        shuffle = a.get("shuffle")
        if action == "from_here":
            tracks, capped = await self.provider.tracks_of(a.get("path") or "")
            want = a.get("from_item_id")
            idx = next((i for i, t in enumerate(tracks) if t["uri"] == want), None)
            if idx is None:
                tracks, capped = await self.provider.tracks_of(want or "")
                idx, mode = 0, "alone"
            else:
                mode = "queue"
            await self._call("clear")
            await self._call("random", 1 if shuffle else 0)
            ids = await self._add(tracks, None)
            await self._call("playid", ids[idx])
            return {"action": action, "added": len(ids), "capped": capped, "mode": mode}
        tracks, capped = await self.provider.tracks_of(a.get("uri") or a.get("path") or "")
        if not tracks:
            raise BrowseError("NOTHING TO PLAY HERE")
        if action == "now":
            await self._call("clear")
            await self._call("random", 1 if shuffle else 0)
            ids = await self._add(tracks, None)
            await self._call("playid", random.choice(ids) if shuffle else ids[0])
            return {"action": action, "added": len(ids), "capped": capped}
        st = await self._call("status")
        cur = _int(st.get("song"))
        n = _int(st.get("playlistlength")) or 0
        pos = cur + 1 if action == "next" and cur is not None else None
        ids = await self._add(tracks, pos if pos is not None and pos < n else None)
        return {"action": action, "added": len(ids), "capped": capped}
