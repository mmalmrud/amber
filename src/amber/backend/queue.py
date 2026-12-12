"""Per-source queues for the shell's QUEUE screen (no mixed queue: each source keeps its own, the UI is the same).

Provider interface (one per source, `QueueHub` picks it by source name):
    async def get() -> Queue
    async def jump(index=None, id=None) / remove(index=None, id=None) / move(frm, to) / clear()      (raise QueueError when unsupported)
Queue = {"source", "current": Item|None, "previous": [Item], "upcoming": [Item],
         "capabilities": {"remove", "move", "clear", "jump", "add"}, "context"?: {"uri", "name"}, "note"?: str}
Item = the browse Item shape (id, uri, type "track", name, subtitle, image, duration_ms, browsable, playable) plus
       "origin": "queue" (added by a user) | "context" (the rest of the album/playlist) | "autoplay",
       "index": position in `upcoming` (0-based; `previous` counts -n..-1, chronological, -1 = the track before the current one;
       the current item has index None) and "jumpable": whether JUMP HERE works for this very item.

Spotify: Spotify's own Connect queue (shared with phones). Soloist's `queue_changed` events ({previous, upcoming} entries
{uid, source, item}) are kept by SoloistClient; when they are empty the Web API `GET /me/player/queue` is used. Spotify only
supports ADDING to the queue (browse.play next/queue), so remove/move/clear raise "not supported for Spotify"; jump works only for
items of the current album/playlist context (Web API play with context_uri + offset {uri}), never for user-queued ones.
NAS: stub until the MPD milestone (capabilities all true, empty lists, a note).
"""
from __future__ import annotations

import logging
import re
from typing import Any, Awaitable, Callable, Protocol

from amber.backend.spotify import _get, parse_item

log = logging.getLogger("amber.queue")

CONTEXT_URI = re.compile(r"^spotify:(album|playlist):[A-Za-z0-9]{1,64}$")
ORIGINS = ("queue", "context", "autoplay")
ALL_NO = {"remove": False, "move": False, "clear": False, "jump": False, "add": False}


class QueueError(Exception):
    pass


class QueueProvider(Protocol):
    async def get(self) -> dict: ...
    async def jump(self, index: int | None = None, id: str | None = None) -> None: ...
    async def remove(self, index: int | None = None, id: str | None = None) -> None: ...
    async def move(self, frm: int, to: int) -> None: ...
    async def clear(self) -> None: ...


def make_queue(source: str, current: dict | None, previous: list[dict], upcoming: list[dict], capabilities: dict, **extra: Any) -> dict:
    return {"source": source, "current": current, "previous": previous, "upcoming": upcoming,
            "capabilities": {**ALL_NO, **capabilities}, **{k: v for k, v in extra.items() if v is not None}}


def origin_of(entry: Any) -> str:
    """Soloist entry `source` -> origin. Real Soloist marks context entries "context" (fixture); the marker for user-queued tracks and
    autoplay is not captured in the fixture, so the names are matched loosely (verify on the Pi: docs/ARCHITECTURE.md S4)."""
    src = str(entry.get("source") or "").lower() if isinstance(entry, dict) else ""
    if "autoplay" in src or "radio" in src or "recommend" in src or "station" in src or "smart" in src:
        return "autoplay"
    if "queue" in src or src in ("user", "queued", "added"):
        return "queue"
    return "context"


def _image(item: Any) -> str | None:
    covers = _get(item, "decorations", "visual_identity", "cover")
    if isinstance(covers, list):
        by = {c.get("size"): c.get("url") for c in covers if isinstance(c, dict) and c.get("url")}
        for size in ("default", "small", "large", "xlarge"):        # rows show a 56 px cover: the 300 px one is plenty
            if by.get(size):
                return by[size]
        return next(iter(by.values()), None)
    return None


def make_entry(entry: Any, index: int, *, context_ok: bool) -> dict | None:
    """One Soloist queue entry {uid, source, item} -> queue Item (None when it has no uri)."""
    item = entry.get("item") if isinstance(entry, dict) and isinstance(entry.get("item"), dict) else entry
    p = parse_item(item)
    uri = p.get("uri")
    if not uri:
        return None
    origin = origin_of(entry)
    album = p.get("album")
    artist = p.get("artist", "")
    return {"id": (entry.get("uid") if isinstance(entry, dict) else None) or f"{uri}#{index}", "uri": uri, "type": "track",
            "name": p.get("title", ""), "subtitle": " · ".join(x for x in (artist, album) if x), "image": _image(item) or p.get("cover_url"),
            "duration_ms": int(p["duration"] * 1000) if p.get("duration") else None, "browsable": False, "playable": True,
            "origin": origin, "index": index, "jumpable": context_ok and origin == "context"}


def current_item(now: dict | None) -> dict | None:
    if not now or not (now.get("title") or now.get("uri")):
        return None
    return {"id": now.get("uri") or "current", "uri": now.get("uri"), "type": "track", "name": now.get("title") or "",
            "subtitle": " · ".join(x for x in (now.get("artist"), now.get("album")) if x), "image": now.get("cover_url"),
            "duration_ms": int(now["duration"] * 1000) if now.get("duration") else None, "browsable": False, "playable": True,
            "origin": "context", "index": None, "jumpable": False}


class SpotifyQueue:
    """Spotify's Connect queue. `soloist` is the SoloistClient (queue/context_name/now), `web` a SpotifyWeb (fallback + sign-in),
    `jump_fn(context_uri, track_uri)` starts a context at a track."""
    name = "SPOTIFY"
    capabilities = {"remove": False, "move": False, "clear": False, "jump": True, "add": True}

    def __init__(self, soloist: Any, web: Any, jump_fn: Callable[[str, str], Awaitable[None]]):
        self.soloist, self.web, self.jump_fn = soloist, web, jump_fn

    def _now(self) -> dict:
        return dict(getattr(self.soloist, "now", None) or {})

    def _context(self) -> dict | None:
        uri = self._now().get("context_uri")
        return {"uri": uri, "name": getattr(self.soloist, "context_name", None)} if uri else None

    async def get(self) -> dict:
        if getattr(self.soloist, "active", None) is False:          # another Connect device plays: that is not Amber's queue
            return make_queue("spotify", None, [], [], self.capabilities, note="PLAYING ON ANOTHER DEVICE")
        now = self._now()
        raw = getattr(self.soloist, "queue", None) or {}
        ctx_uri = now.get("context_uri")
        ctx_ok = bool(ctx_uri and CONTEXT_URI.match(ctx_uri))
        previous = [e for e in (make_entry(x, i, context_ok=ctx_ok) for i, x in enumerate(raw.get("previous") or [])) if e]
        previous.reverse()                                   # Soloist lists the nearest track first (fixture): show chronologically
        for i, e in enumerate(previous):
            e["index"], e["jumpable"] = i - len(previous), False
        upcoming = [e for e in (make_entry(x, i, context_ok=ctx_ok) for i, x in enumerate(raw.get("upcoming") or [])) if e]
        # The track changed after this queue arrived (Soloist's refresh is on its way): the track that just started is still its first
        # upcoming entry. Hide it instead of showing the playing track twice for a moment.
        qu = getattr(self.soloist, "queue_uri", None)
        if upcoming and qu and now.get("uri") and qu != now["uri"] and upcoming[0]["uri"] == now["uri"]:
            upcoming = upcoming[1:]
            for i, e in enumerate(upcoming):
                e["index"] = i
        current = current_item(now)
        note = None
        if not upcoming and self.web is not None and getattr(self.web, "signed_in", False):
            try:
                d = await self.web.queue_get()
            except Exception as e:                           # SpotifyApiError and friends: the Soloist view (empty) stays
                log.info("queue: Web API fallback failed: %s", e)
            else:
                upcoming = [{**c, "id": f"{c['uri']}#{i}", "type": "track", "browsable": False, "playable": True, "origin": "context",
                             "index": i, "jumpable": False} for i, c in enumerate(d["items"])]
                current = current or (current_item({"uri": d["current"]["uri"], "title": d["current"]["name"]}) if d.get("current") else None)
                note = "web"
        return make_queue("spotify", current, previous, upcoming, self.capabilities, context=self._context(), note=note)

    def _find(self, queue: dict, index: int | None, id: str | None) -> dict:
        for it in queue["upcoming"]:
            if (id is not None and it["id"] == id) or (id is None and index is not None and it["index"] == index):
                return it
        raise QueueError("that track is no longer in the queue")

    async def jump(self, index: int | None = None, id: str | None = None) -> None:
        q = await self.get()
        it = self._find(q, index, id)
        ctx = (q.get("context") or {}).get("uri")
        if it["origin"] != "context" or not it["jumpable"] or not ctx:
            raise QueueError("JUMP only works for tracks of the playing album or playlist")
        await self.jump_fn(ctx, it["uri"])

    async def remove(self, index: int | None = None, id: str | None = None) -> None:
        raise QueueError("not supported for Spotify")

    async def move(self, frm: int, to: int) -> None:
        raise QueueError("not supported for Spotify")

    async def clear(self) -> None:
        raise QueueError("not supported for Spotify")


class NasQueue:
    """Stub until the NAS milestone: the MPD queue (`playlistinfo`, `playid`, `deleteid`, `moveid`, `clear`; items from MPD songs with
    origin "queue", `current` from `currentsong`, jump = `playid`). Capabilities are what MPD will support."""
    name = "NAS"
    capabilities = {"remove": True, "move": True, "clear": True, "jump": True, "add": True}
    NOTE = "NAS QUEUE ARRIVES WITH THE MPD MILESTONE"

    async def get(self) -> dict:
        return make_queue("nas", None, [], [], self.capabilities, note=self.NOTE)

    async def _todo(self, *a: Any, **k: Any) -> None:
        raise QueueError("the NAS queue is not built yet")

    jump = remove = move = clear = _todo


class QueueHub:
    """source -> provider. Sources without a queue (Bluetooth, YouTube) answer an empty queue with no capabilities."""

    def __init__(self, providers: dict[str, QueueProvider]):
        self.providers = providers

    def has(self, source: str) -> bool:
        return source in self.providers

    async def get(self, source: str) -> dict:
        p = self.providers.get(source)
        if p is None:
            return make_queue(source, None, [], [], {}, note="NO QUEUE FOR THIS SOURCE")
        return await p.get()

    async def act(self, source: str, action: str, a: dict) -> None:
        p = self.providers.get(source)
        if p is None:
            raise QueueError(f"{source} has no queue")
        idx, ident = a.get("index"), a.get("id")
        if idx is not None and (isinstance(idx, bool) or not isinstance(idx, int)):
            raise QueueError("index must be a number")
        if action in ("jump", "remove"):
            if idx is None and ident is None:
                raise QueueError(f"queue.{action} needs index or id")
            return await getattr(p, action)(index=idx, id=ident)
        if action == "move":
            frm, to = a.get("from"), a.get("to")
            if not all(isinstance(v, int) and not isinstance(v, bool) for v in (frm, to)):
                raise QueueError("queue.move needs from and to")
            return await p.move(frm, to)
        if action == "clear":
            return await p.clear()
        raise QueueError(f"unknown queue action {action!r}")


__all__ = ["QueueHub", "SpotifyQueue", "NasQueue", "QueueError", "make_entry", "origin_of"]
