"""Source-agnostic browse data for the shell's single browser (Spotify, and the NAS: SMB/NFS over MPD, DLNA over ContentDirectory).

Provider interface (one per source, selected by the path's namespace, the text before the first ":"):
    async def browse(path: str, offset: int = 0) -> Page
    async def search(q: str, types: list[str], offset: int = 0) -> Page
Page = {"title", "items": [Item], "next_offset": int|None, "sections"?: [{"title", "items"}], "unavailable"?: [str], "header"?: Item}
Item = {"id", "uri", "type": album|playlist|artist|track|folder|section, "name", "subtitle", "image", "duration_ms",
        "browsable", "playable"}
Paths: "spotify:home", "spotify:playlists" (the FAVOURITE playlists only, page view "tiles"), "spotify:playlists_all" (the ADD picker: every playlist,
each with `favourite`), "spotify:playlist:<id>", "spotify:album:<id>", "spotify:artist:<id>",
"spotify:saved_tracks", "spotify:saved_albums", "spotify:artists", "spotify:recent", "spotify:search?q=..&types=track,album";
NAS (nas_browse.py): "nas:home", "nas:server:<id>", "nas:artists:<id>", "nas:artist:<id>:<name>", "nas:album:<id>:<artist>:<album>",
"nas:dir:<id>:<path>", "nas:dlna:<id>:<object>" (components percent-encoded).
"""
from __future__ import annotations

import re
from typing import Any, Protocol
from urllib.parse import parse_qs

from amber.backend.favourites import FavouritesError, FavouritesStore
from amber.backend.spotify_api import SEARCH_TYPES, NotSignedIn, SpotifyApiError, SpotifyWeb

CURSOR_MAX = 64
BROWSABLE = ("album", "playlist", "artist", "folder")
PLAYABLE = ("album", "playlist", "artist", "track")
_SP_PATH = re.compile(r"^spotify:(playlist|album|artist):([A-Za-z0-9]{1,64})$")


class BrowseError(Exception):
    pass


class BrowseProvider(Protocol):
    async def browse(self, path: str, offset: int = 0) -> dict: ...
    async def search(self, q: str, types: list[str], offset: int = 0) -> dict: ...


def make_item(c: dict) -> dict | None:
    """Spotify compact item -> shared Item (episodes show up as tracks; shows and unknown types are dropped)."""
    t = "track" if c.get("type") == "episode" else c.get("type")
    if t not in ("album", "playlist", "artist", "track"):
        return None
    item = {"id": c["uri"], "uri": c["uri"], "type": t, "name": c.get("name", ""), "subtitle": c.get("subtitle", ""),
            "image": c.get("image"), "duration_ms": c.get("duration_ms"), "browsable": t in BROWSABLE,
            "playable": t in PLAYABLE and not c.get("unplayable")}
    if c.get("unplayable"):
        item["unplayable"] = True          # local file / unavailable: shown dimmed, keeps its position in the list
    return item


def make_folder(path: str, name: str, subtitle: str = "") -> dict:
    """A synthetic browsable row (library shortcuts on the home page)."""
    return {"id": path, "uri": path, "type": "folder", "name": name, "subtitle": subtitle, "image": None,
            "duration_ms": None, "browsable": True, "playable": False, "label": True}      # label: name and subtitle are panel text (the shell translates them)


def make_items(cs: list[dict] | None) -> list[dict]:
    return [i for i in (make_item(c) for c in (cs or [])) if i]


def make_page(title: str, items: list[dict] | None = None, next_offset: int | None = None, **extra: Any) -> dict:
    return {"title": title, "items": items or [], "next_offset": next_offset, **{k: v for k, v in extra.items() if v is not None}}


class SpotifyProvider:
    TITLES = {"home": "SPOTIFY", "playlists": "PLAYLISTS", "saved_tracks": "LIKED SONGS", "saved_albums": "SAVED ALBUMS",
              "artists": "FOLLOWED ARTISTS", "recent": "RECENTLY PLAYED"}

    def __init__(self, web: SpotifyWeb, favourites: FavouritesStore | None = None):
        self.web = web
        self.favs = favourites                        # None: PLAYLISTS lists every playlist (no favourites)
        self._cursors: dict[int, str] = {}            # followed artists are cursor-paged: map our offset -> `after`

    @staticmethod
    def parse(path: str) -> tuple[str, str | None, dict]:
        """'spotify:album:ID' -> ('album', 'ID', {}); 'spotify:search?q=x&types=a,b' -> ('search', None, {q, types})."""
        if not path.startswith("spotify:"):
            raise BrowseError(f"not a Spotify path: {path!r}")
        rest, _, query = path[len("spotify:"):].partition("?")
        what, _, ident = rest.partition(":")
        return what, ident or None, {k: v[0] for k, v in parse_qs(query).items()}

    async def _account(self) -> str:
        """The Spotify account id the favourites belong to (the last known one when /me cannot be reached)."""
        try:
            acc = (await self.web.me()).get("id")
        except (SpotifyApiError, AttributeError):
            acc = None
        if acc:
            self.favs.remember_account(acc)
            return acc
        return self.favs.last_account or "default"

    @staticmethod
    def _fav_item(f: dict) -> dict:
        return {**make_item({**f, "type": "playlist"}), "favourite": True}

    async def favourites_page(self) -> dict:
        if not getattr(self.web, "signed_in", True):
            raise NotSignedIn("not signed in to Spotify")
        acc = await self._account()
        items = [self._fav_item(f) for f in self.favs.list(acc)]
        return make_page(self.TITLES["playlists"], items, None, view="tiles", add_path="spotify:playlists_all")

    async def picker_page(self, offset: int) -> dict:
        acc = await self._account()
        r = await self.web.browse("playlists", None, offset)
        items = make_items(r["items"])
        self.favs.refresh(acc, items)
        have = {f["uri"] for f in self.favs.list(acc)}
        for i in items:
            i["favourite"] = i["uri"] in have
            i["browsable"] = False                    # a row toggles the favourite; it does not open
        return make_page("ADD PLAYLISTS", items, r.get("next_offset"), picker=True, unavailable=r.get("unavailable") or None)

    async def set_favourite(self, uri: str, on: bool | None = None, meta: dict | None = None) -> dict:
        """browse.favourite: on=True add, False remove, None toggle. -> {"favourite": bool, "count": n}."""
        if self.favs is None:
            raise BrowseError("favourites are not available")
        acc = await self._account()
        on = (not self.favs.has(acc, uri)) if on is None else bool(on)
        try:
            if on:
                self.favs.add(acc, uri, meta)
            else:
                self.favs.remove(acc, uri)
        except FavouritesError as e:
            raise BrowseError(str(e)) from e
        return {"favourite": on, "count": len(self.favs.list(acc))}

    async def browse(self, path: str, offset: int = 0) -> dict:
        what, ident, q = self.parse(path)
        if self.favs is not None:
            if what == "playlists":
                return await self.favourites_page()
            if what == "playlists_all":
                return await self.picker_page(offset)
        if what == "search":
            return await self.search(q.get("q", ""), [t for t in q.get("types", "").split(",") if t], offset)
        if what in ("playlist", "album", "artist") and not ident:
            raise BrowseError(f"{path!r} needs an id")
        after = None
        if what == "artists" and offset:
            after = self._cursors.get(offset)
            if after is None:
                offset = 0
        r = await self.web.browse(what, ident, offset, after=after)
        unavailable = r.get("unavailable") or None
        if what == "home":
            # "path" is the full list behind the section (the shell shows a few rows and an ALL row that opens it)
            secs = [{"title": s["title"], "path": f"spotify:{s['id']}", "items": make_items(s["items"])} for s in r["sections"]]
            if self.favs is not None:                  # YOUR PLAYLISTS = the favourites (an empty list points at the ADD flow)
                fav = (await self.favourites_page())["items"]
                for s in secs:
                    if s.get("path") == "spotify:playlists":
                        s["items"] = fav or [make_folder("spotify:playlists", "ADD FAVOURITE PLAYLISTS", "CHOOSE WHICH PLAYLISTS SHOW HERE")]
            lib = [make_folder("spotify:saved_tracks", "LIKED SONGS", "YOUR SAVED TRACKS")]
            if "saved_albums" not in (unavailable or []):
                lib.append(make_folder("spotify:saved_albums", "ALBUMS", "YOUR SAVED ALBUMS"))
            if "followed_artists" not in (unavailable or []):
                lib.append(make_folder("spotify:artists", "FOLLOWED ARTISTS", "ARTISTS YOU FOLLOW"))
            # UX2-23: the library shortcuts sit right under RECENTLY PLAYED (first when there are no recents)
            secs.insert(1 if secs and secs[0]["path"] == "spotify:recent" else 0, {"title": "LIBRARY", "items": lib})
            return make_page(self.TITLES["home"], [], None, sections=secs, unavailable=unavailable)
        nxt = r.get("next_offset")
        if what == "artists":
            items = make_items(r["items"])
            if r.get("next_after"):
                nxt = offset + len(items)
                self._cursors[nxt] = r["next_after"]
                while len(self._cursors) > CURSOR_MAX:           # only the latest pages are ever asked for again
                    del self._cursors[next(iter(self._cursors))]
        else:
            items = make_items(r["items"])
        hdr = make_item(r["header"]) if r.get("header") else None
        if hdr and what == "playlist" and self.favs is not None:
            hdr["favourite"] = self.favs.has(await self._account(), hdr["uri"])      # the page's FAVOURITE toggle
        title = hdr["name"] if hdr else self.TITLES.get(what, what.upper())
        return make_page(title, items, nxt, header=hdr, unavailable=unavailable)

    async def search(self, q: str, types: list[str], offset: int = 0) -> dict:
        types = [t for t in types if t in SEARCH_TYPES] or list(SEARCH_TYPES)
        res = await self.web.search(q, types, offset)
        secs = [{"title": t.upper() + "S", "items": make_items(res[t + "s"]["items"])} for t in types]
        more = any(res[t + "s"]["next_offset"] is not None for t in types)
        title = "SEARCH: " + q.strip().upper() if q.strip() else "SEARCH"
        nxt = offset + 10 if more else None
        if len(types) == 1:
            return make_page(title, secs[0]["items"], nxt)
        return make_page(title, [], nxt, sections=[s for s in secs if s["items"]])


class BrowseHub:
    def __init__(self, providers: dict[str, BrowseProvider]):
        self.providers = providers

    def _provider(self, source: str) -> BrowseProvider:
        p = self.providers.get(source)
        if p is None:
            raise BrowseError(f"unknown browse source {source!r}")
        return p

    async def open(self, path: str, offset: int = 0) -> dict:
        if not isinstance(path, str) or ":" not in path:
            raise BrowseError(f"bad browse path {path!r}")
        return await self._provider(path.split(":", 1)[0]).browse(path, max(0, int(offset or 0)))

    async def search(self, q: str, source: str, types: list[str] | None = None, offset: int = 0) -> dict:
        return await self._provider(source).search(q or "", list(types or []), max(0, int(offset or 0)))


def play_uri(path_or_uri: str) -> str:
    """The uri to play for a browse path/uri: a Spotify uri for Soloist, or a nas: uri (NasPlayer resolves it into MPD tracks)."""
    if isinstance(path_or_uri, str) and path_or_uri.startswith("nas:"):
        from amber.backend.nas_browse import NAS_URI
        if not NAS_URI.match(path_or_uri):
            raise BrowseError(f"not playable: {path_or_uri!r}")
        return path_or_uri
    if not isinstance(path_or_uri, str) or not re.match(r"^spotify:[a-z]+(:[A-Za-z0-9_.-]+)+$", path_or_uri):
        raise BrowseError(f"not playable: {path_or_uri!r}")
    return path_or_uri


__all__ = ["BrowseHub", "SpotifyProvider", "BrowseError", "SpotifyApiError", "play_uri", "make_item", "make_page"]
