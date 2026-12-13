"""The NAS browse provider and the resolution of NAS uris to playable tracks.

Paths (every component is percent-encoded, so a name may hold ":" or "/"):
    nas:home                                the servers (one server: its own page)
    nas:server:<id>                         SMB/NFS: ARTISTS | ALBUMS | FOLDERS; DLNA: the server's root container
    nas:artists:<id>   nas:albums:<id>      library lists over MPD's database
    nas:artist:<id>:<artist>                the albums of an artist
    nas:album:<id>:<artist>:<album>         the tracks of an album (artist may be empty)
    nas:dir:<id>:<path>                     a folder of the share
    nas:file:<id>:<path>                    a track of the share
    nas:dlna:<id>:<object id>               a ContentDirectory container
    nas:item:<id>:<object id>               a ContentDirectory audio item
SMB/NFS data comes from MPD (lsinfo / list / find / search over the mount nas-<id>), DLNA data from the server's ContentDirectory.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any
from urllib.parse import quote, unquote

from amber.backend import nas_dlna as dlna
from amber.backend.browse import BrowseError, make_folder, make_page
from amber.backend.mpd import MpdError
from amber.backend.nas import NasError, NasManager, art_url, mount_name

log = logging.getLogger("amber.nas")

PAGE = 100
SEARCH_N = 10
SEARCH_WINDOW = "0:400"
PLAY_CAP = 500
DLNA_PLAY_CAP = 300
SEARCH_TTL_S = 30.0
NAS_URI = re.compile(r"^nas:(file|album|artist|dir|item|dlna):[A-Za-z0-9._%~-]+(:[A-Za-z0-9._%~/-]*)*$")


def enc(s: str, safe: str = "") -> str:
    return quote(s, safe=safe)


def fq(s: str) -> str:
    """Escape a value for an MPD filter expression."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


def parts(path: str) -> list[str]:
    return [unquote(p) for p in path.split(":")[1:]]


def _num(x: Any) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def _tn(s: dict) -> tuple[int, int]:
    def n(v):
        m = re.match(r"\d+", str(v or ""))
        return int(m[0]) if m else 0
    return n(s.get("disc")), n(s.get("track"))


def song_item(sid: str, s: dict, album_view: bool = False) -> dict:
    full = s["file"]
    rel = full[len(mount_name(sid)) + 1:]
    uri = f"nas:file:{enc(sid)}:{enc(rel, '/')}"
    sub = s.get("artist", "") if album_view else " · ".join(x for x in (s.get("artist"), s.get("album")) if x)
    dur = _num(s.get("duration") or s.get("time"))
    return {"id": uri, "uri": uri, "type": "track", "name": s.get("title") or rel.rsplit("/", 1)[-1], "subtitle": sub,
            "image": art_url(sid, rel), "duration_ms": int(dur * 1000) if dur else None, "browsable": False, "playable": True}


def _folder(uri: str, name: str, subtitle: str = "", typ: str = "folder", playable: bool = False, image: str | None = None, **extra: Any) -> dict:
    return {"id": uri, "uri": uri, "type": typ, "name": name, "subtitle": subtitle, "image": image, "duration_ms": None,
            "browsable": True, "playable": playable, **extra}


class NasProvider:
    def __init__(self, nas: NasManager, mpd: Any):
        self.nas, self.mpd = nas, mpd
        self._search: dict[str, tuple[float, dict]] = {}

    # ------------------------------------------------------------ helpers
    def _server(self, sid: str) -> dict:
        try:
            return self.nas.get(sid)
        except NasError as e:
            raise BrowseError(str(e)) from e

    def _ready(self, s: dict) -> None:
        st = self.nas.status.get(s["id"], {})
        if st.get("status") != "ok":
            raise BrowseError((s["name"] + ": " + (st.get("error") or "OFFLINE")).upper()[:60])

    async def _mpd(self, name: str, *args: Any) -> Any:
        try:
            return await self.mpd.call(name, *args)
        except MpdError as e:
            raise BrowseError(str(e)[:60]) from e

    @staticmethod
    def _rows(rows: Any) -> list[dict]:
        """python-mpd2 folds repeated keys of one group into a list (`list album ... group albumartist` answers
        {albumartist: X, album: [A, B]}): one flat row per value, the group tags repeated."""
        out = []
        for r in rows or []:
            lists = {k: v for k, v in r.items() if isinstance(v, list)}
            if not lists:
                out.append(r)
                continue
            for k, vals in lists.items():
                out += [{**{a: b for a, b in r.items() if a not in lists}, k: v} for v in vals]
        return out

    async def _by_artist(self, cmd: str, sid: str, artist: str, *pre: Any, extra: str = "") -> list[dict]:
        """MPD 0.24 filters have no OR: artist and albumartist are two queries, merged here (songs deduped by file, other rows by value)."""
        out, seen = [], set()
        for tag in ("artist", "albumartist"):
            conds = [self._base(sid), *([extra] if extra else []), f'({tag} == "{fq(artist)}")']
            for r in self._rows(await self._mpd(cmd, *pre, "(" + " AND ".join(conds) + ")")):
                key = r.get("file") or tuple(sorted(r.items()))
                if key not in seen:
                    seen.add(key)
                    out.append(r)
        return out

    def _base(self, sid: str) -> str:
        return f'(base "{fq(mount_name(sid))}")'

    @staticmethod
    def _slice(items: list[dict], offset: int) -> tuple[list[dict], int | None]:
        page = items[offset:offset + PAGE]
        return page, offset + PAGE if offset + PAGE < len(items) else None

    def _empty_notice(self) -> list[dict]:
        return [{"title": "SCANNING THE LIBRARY..." if self.nas.scanning else "NOTHING HERE YET", "items": [], "notice": True}]

    # ------------------------------------------------------------ browse
    async def browse(self, path: str, offset: int = 0) -> dict:
        kind = path.split(":", 2)[1] if path.count(":") else ""
        p = parts(path)
        if path.startswith("nas:search"):
            raise BrowseError("use browse.search")
        if kind == "home":
            return await self._home(offset)
        if kind == "server" and len(p) >= 2:
            return await self._server_page(p[1], offset)
        if kind in ("artists", "albums") and len(p) >= 2:
            return await (self._artists if kind == "artists" else self._albums)(p[1], offset)
        if kind == "artist" and len(p) >= 3:
            return await self._artist(p[1], p[2], offset)
        if kind == "album" and len(p) >= 4:
            return await self._album(p[1], p[2], p[3])
        if kind == "dir" and len(p) >= 2:
            return await self._dir(p[1], p[2] if len(p) > 2 else "", offset)
        if kind == "dlna" and len(p) >= 3:
            return await self._container(p[1], p[2], offset)
        raise BrowseError(f"bad NAS path {path!r}")

    async def _home(self, offset: int) -> dict:
        servers = self.nas.servers
        if not servers:
            return make_page("NAS", [], None, sections=[{"title": "NAS NOT CONFIGURED", "items": [], "notice": True}])
        if len(servers) == 1:
            return await self._server_page(servers[0]["id"], offset)
        items = []
        for s in servers:
            st = self.nas.status.get(s["id"], {}).get("status", "offline")
            sub = {"smb": "SAMBA", "nfs": "NFS", "dlna": "DLNA"}[s["type"]] + ("" if st == "ok" else " · " + st.upper())
            items.append(_folder(f"nas:server:{enc(s['id'])}", s["name"].upper(), sub))
        return make_page("NAS", items, None)

    async def _server_page(self, sid: str, offset: int) -> dict:
        s = self._server(sid)
        self._ready(s)
        if s["type"] == "dlna":
            return await self._container(sid, "0", offset, title=s["name"])
        e = enc(sid)
        items = [_folder(f"nas:artists:{e}", "ARTISTS", "FROM THE LIBRARY TAGS", label=True), _folder(f"nas:albums:{e}", "ALBUMS", "FROM THE LIBRARY TAGS", label=True),
                 _folder(f"nas:dir:{e}:", "FOLDERS", "AS THEY ARE ON THE SHARE", label=True)]
        return make_page(s["name"], items, None, sections=None, note=("SCANNING THE LIBRARY..." if self.nas.scanning else None))

    async def _artists(self, sid: str, offset: int) -> dict:
        s = self._server(sid)
        self._ready(s)
        names = []
        for tag in ("albumartist", "artist"):
            rows = self._rows(await self._mpd("list", tag, self._base(sid)))
            names = sorted({r.get(tag, "") for r in rows if r.get(tag)}, key=str.lower)
            if names:
                break
        items = [_folder(f"nas:artist:{enc(sid)}:{enc(n)}", n, "", "artist", True) for n in names]
        page, nxt = self._slice(items, offset)
        return make_page("ARTISTS", page, nxt, sections=None if page else self._empty_notice())

    async def _albums(self, sid: str, offset: int) -> dict:
        s = self._server(sid)
        self._ready(s)
        rows = self._rows(await self._mpd("list", "album", self._base(sid), "group", "albumartist"))
        pairs = sorted({(r.get("albumartist", ""), r.get("album", "")) for r in rows if r.get("album")}, key=lambda x: (x[1].lower(), x[0].lower()))
        items = [self._album_item(sid, a, al) for a, al in pairs]
        page, nxt = self._slice(items, offset)
        return make_page("ALBUMS", page, nxt, sections=None if page else self._empty_notice())

    @staticmethod
    def _album_item(sid: str, artist: str, album: str) -> dict:
        return _folder(f"nas:album:{enc(sid)}:{enc(artist)}:{enc(album)}", album, artist, "album", True)

    async def _artist(self, sid: str, artist: str, offset: int) -> dict:
        s = self._server(sid)
        self._ready(s)
        rows = await self._by_artist("list", sid, artist, "album")
        albums = sorted({r.get("album", "") for r in rows if r.get("album")}, key=str.lower)
        items = [self._album_item(sid, artist, a) for a in albums]
        page, nxt = self._slice(items, offset)
        hdr = _folder(f"nas:artist:{enc(sid)}:{enc(artist)}", artist, "", "artist", True)
        return make_page(artist, page, nxt, header=hdr)

    async def album_songs(self, sid: str, artist: str, album: str) -> list[dict]:
        cond = f'(album == "{fq(album)}")'
        if artist:
            songs = await self._by_artist("find", sid, artist, extra=cond)
        else:
            songs = await self._mpd("find", f"({self._base(sid)} AND {cond})")
        return sorted(songs, key=lambda x: (_tn(x), x["file"]))

    async def _album(self, sid: str, artist: str, album: str) -> dict:
        s = self._server(sid)
        self._ready(s)
        songs = await self.album_songs(sid, artist, album)
        items = [song_item(sid, x, True) for x in songs]
        first = items[0]["image"] if items else None
        hdr = {**self._album_item(sid, artist, album), "image": first, "subtitle": artist or (songs[0].get("artist", "") if songs else "")}
        return make_page(album, items, None, header=hdr)

    async def _dir(self, sid: str, path: str, offset: int) -> dict:
        s = self._server(sid)
        self._ready(s)
        full = mount_name(sid) + ("/" + path.strip("/") if path.strip("/") else "")
        rows = await self._mpd("lsinfo", full)
        dirs, files = [], []
        for r in rows:
            if "directory" in r:
                name = r["directory"].rsplit("/", 1)[-1]
                rel = r["directory"][len(mount_name(sid)) + 1:]
                dirs.append(_folder(f"nas:dir:{enc(sid)}:{enc(rel, '/')}", name, "", "folder", True))
            elif "file" in r:
                files.append(song_item(sid, r))
        dirs.sort(key=lambda i: i["name"].lower())
        files.sort(key=lambda i: i["uri"])
        page, nxt = self._slice(dirs + files, offset)
        title = path.strip("/").rsplit("/", 1)[-1] or s["name"]
        hdr = _folder(f"nas:dir:{enc(sid)}:{enc(path.strip('/'), '/')}", title, "", "folder", True) if path.strip("/") and files and not dirs else None
        return make_page(title, page, nxt, header=hdr, sections=None if page else self._empty_notice())

    # ---- DLNA
    def _dlna_item(self, sid: str, o: dict, top: bool = False) -> dict | None:
        if dlna.is_non_audio_container(o, top):
            return None
        self.nas.dlna_objects[(sid, o["id"])] = o
        if len(self.nas.dlna_objects) > 6000:
            for k in list(self.nas.dlna_objects)[:1000]:
                del self.nas.dlna_objects[k]
        image = art_url(sid, o["art"]) if o.get("art") else None
        if o["kind"] == "container":
            album = dlna.is_album_like(o)
            return _folder(f"nas:dlna:{enc(sid)}:{enc(o['id'])}", o["title"], o["artist"] if album else (f"{o['children']} ITEMS" if o.get("children") else ""),
                           "album" if album else "folder", album, image)
        if not dlna.is_audio(o):
            return None
        dur = o.get("duration")
        uri = f"nas:item:{enc(sid)}:{enc(o['id'])}"
        return {"id": uri, "uri": uri, "type": "track", "name": o["title"], "subtitle": " · ".join(x for x in (o["artist"], o["album"]) if x), "image": image,
                "duration_ms": int(dur * 1000) if dur else None, "browsable": False, "playable": True}

    async def _container(self, sid: str, oid: str, offset: int, title: str | None = None) -> dict:
        s = self._server(sid)
        self._ready(s)
        try:
            c = await self.nas.ensure_dlna(sid)
            objs, n, total = await c.browse(oid, offset, PAGE)
            head = None
            if oid != "0":
                head = self.nas.dlna_objects.get((sid, oid))
                if head is None:
                    meta, _, _ = await c.browse(oid, 0, 1, "BrowseMetadata")
                    head = meta[0] if meta else None
        except (NasError, dlna.DlnaError) as e:
            raise BrowseError(str(e).upper()[:60]) from e
        items = [i for i in (self._dlna_item(sid, o, oid == "0") for o in objs) if i]
        nxt = offset + n if n and offset + n < total else None
        hdr = self._dlna_item(sid, head) if head and dlna.is_album_like(head) else None
        return make_page(title or (head["title"] if head else s["name"]), items, nxt, header=hdr, sections=None if items else self._empty_notice())

    # ------------------------------------------------------------ search
    async def search(self, q: str, types: list[str], offset: int = 0) -> dict:
        q = " ".join(q.split())[:80]
        types = [t for t in types if t in ("track", "album", "artist")] or ["track", "album", "artist"]
        title = "SEARCH: " + q.upper() if q else "SEARCH"
        if not self.nas.servers:
            return make_page(title, [], None, sections=[{"title": "NAS NOT CONFIGURED", "items": [], "notice": True}])
        if not q:
            return make_page(title, [], None, sections=[])
        res = self._search.get(q)
        if res is None or time.monotonic() - res[0] > SEARCH_TTL_S:
            res = (time.monotonic(), await self._search_all(q))
            self._search = {k: v for k, v in self._search.items() if time.monotonic() - v[0] < SEARCH_TTL_S}
            self._search[q] = res
        r = res[1]
        if len(types) == 1:
            allv = r[types[0]]
            return make_page(title, allv[offset:offset + SEARCH_N], offset + SEARCH_N if offset + SEARCH_N < len(allv) else None)
        secs = [{"title": t.upper() + "S", "items": r[t][:SEARCH_N]} for t in types]
        more = any(len(r[t]) > SEARCH_N for t in types)
        return make_page(title, [], SEARCH_N if more else None, sections=[s for s in secs if s["items"]])

    async def _search_all(self, q: str) -> dict:
        out: dict[str, list[dict]] = {"track": [], "album": [], "artist": []}
        jobs = [(s, self._search_mpd(s, q) if s["type"] != "dlna" else self._search_dlna(s, q)) for s in self.nas.servers
                if self.nas.status.get(s["id"], {}).get("status") == "ok"]
        results = await asyncio.gather(*(j for _, j in jobs), return_exceptions=True)
        errors = 0
        for (s, _), r in zip(jobs, results):
            if isinstance(r, BaseException):
                errors += 1
                log.info("search on %s failed: %s", s["id"], r)
                continue
            for t in out:
                out[t].extend(r[t])
        if jobs and errors == len(jobs):
            raise BrowseError("SEARCH FAILED")
        for t in out:
            seen, uniq = set(), []
            for i in out[t]:
                if i["uri"] not in seen:
                    seen.add(i["uri"])
                    uniq.append(i)
            out[t] = uniq
        return out

    async def _search_mpd(self, s: dict, q: str) -> dict:
        sid, base = s["id"], self._base(s["id"])
        w = ("window", SEARCH_WINDOW)
        by_title, by_album, by_art, by_albart = await asyncio.gather(
            self.mpd.call("search", f'({base} AND (title contains "{fq(q)}"))', *w),
            self.mpd.call("search", f'({base} AND (album contains "{fq(q)}"))', *w),
            self.mpd.call("search", f'({base} AND (artist contains "{fq(q)}"))', *w),
            self.mpd.call("search", f'({base} AND (albumartist contains "{fq(q)}"))', *w))
        by_artist = list({x["file"]: x for x in [*by_art, *by_albart]}.values())      # no OR in MPD 0.24 filters: two queries, one list
        tracks = [song_item(sid, x) for x in sorted(by_title, key=lambda x: x["file"])]
        albums = {}
        for x in by_album:
            a, al = x.get("albumartist") or x.get("artist", ""), x.get("album", "")
            if al:
                albums.setdefault((a, al), x)
        artists = {}
        for x in by_artist:
            for a in (x.get("albumartist"), x.get("artist")):
                if a and q.lower() in a.lower():
                    artists.setdefault(a, x)
        return {"track": tracks,
                "album": [{**self._album_item(sid, a, al), "image": art_url(sid, x["file"][len(mount_name(sid)) + 1:])} for (a, al), x in sorted(albums.items(), key=lambda kv: kv[0][1].lower())],
                "artist": [_folder(f"nas:artist:{enc(sid)}:{enc(a)}", a, "", "artist", True) for a in sorted(artists, key=str.lower)]}

    async def _search_dlna(self, s: dict, q: str) -> dict:
        sid = s["id"]
        c = await self.nas.ensure_dlna(sid)
        caps = await c.search_capabilities()
        if "dc:title" not in caps:
            raise BrowseError("THIS SERVER CANNOT SEARCH")
        out: dict[str, list[dict]] = {}
        for kind in ("track", "album", "artist"):
            objs, _n, _t = await c.search(dlna.search_criteria(q, kind), 0, 60)
            items = [i for i in (self._dlna_item(sid, o) for o in objs) if i]
            out[kind] = [i for i in items if (i["type"] == "track") == (kind == "track")]      # tracks: audio items only; albums and artists: containers
        return out

    # ------------------------------------------------------------ playable tracks
    async def tracks_of(self, uri: str) -> tuple[list[dict], bool]:
        """A nas: uri -> ([{url, uri, meta?}], capped). `url` is what MPD adds: a path in the mount, or the DLNA item's http url."""
        if not NAS_URI.match(uri):
            raise BrowseError(f"not playable: {uri!r}")
        kind, p = uri.split(":", 2)[1], parts(uri)
        sid = p[1] if len(p) > 1 else ""
        s = self._server(sid)
        self._ready(s)
        if kind == "file":
            rel = p[2] if len(p) > 2 else ""
            return [{"url": f"{mount_name(sid)}/{rel}", "uri": uri}], False
        if kind == "album" and len(p) >= 4:
            songs = await self.album_songs(sid, p[2], p[3])
            return [{"url": x["file"], "uri": song_item(sid, x)["uri"]} for x in songs[:PLAY_CAP]], len(songs) > PLAY_CAP
        if kind == "artist" and len(p) >= 3:
            songs = await self._by_artist("find", sid, p[2])
            songs = sorted(songs, key=lambda x: (x.get("album", "").lower(), _tn(x), x["file"]))
            return [{"url": x["file"], "uri": song_item(sid, x)["uri"]} for x in songs[:PLAY_CAP]], len(songs) > PLAY_CAP
        if kind == "dir":
            rel = (p[2] if len(p) > 2 else "").strip("/")
            base = mount_name(sid) + ("/" + rel if rel else "")
            songs = sorted(await self._mpd("find", f'(base "{fq(base)}")'), key=lambda x: x["file"])
            return [{"url": x["file"], "uri": song_item(sid, x)["uri"]} for x in songs[:PLAY_CAP]], len(songs) > PLAY_CAP
        if kind in ("item", "dlna") and s["type"] == "dlna":
            return await self._dlna_tracks(sid, p[2] if len(p) > 2 else "", kind == "dlna")
        raise BrowseError(f"not playable: {uri!r}")

    async def _dlna_tracks(self, sid: str, oid: str, container: bool) -> tuple[list[dict], bool]:
        try:
            c = await self.nas.ensure_dlna(sid)
            out: list[dict] = []
            capped = False

            async def walk(cid: str, depth: int) -> None:
                nonlocal capped
                start = 0
                while len(out) < DLNA_PLAY_CAP:
                    objs, n, total = await c.browse(cid, start, PAGE)
                    for o in objs:
                        if len(out) >= DLNA_PLAY_CAP:
                            capped = True
                            return
                        if dlna.is_audio(o):
                            self._dlna_item(sid, o)
                            out.append(self._dlna_track(sid, o))
                        elif o["kind"] == "container" and depth < 3:
                            await walk(o["id"], depth + 1)
                    start += n
                    if not n or start >= total:
                        return
                capped = True

            if container:
                await walk(oid, 0)
            else:
                o = self.nas.dlna_objects.get((sid, oid))
                if o is None:
                    meta, _, _ = await c.browse(oid, 0, 1, "BrowseMetadata")
                    o = meta[0] if meta else None
                if not o or not dlna.is_audio(o):
                    raise BrowseError("THAT ITEM CANNOT BE PLAYED")
                out.append(self._dlna_track(sid, o))
            return out, capped
        except (NasError, dlna.DlnaError) as e:
            raise BrowseError(str(e).upper()[:60]) from e

    @staticmethod
    def _dlna_track(sid: str, o: dict) -> dict:
        return {"url": o["url"], "uri": f"nas:item:{enc(sid)}:{enc(o['id'])}",
                "meta": {"server": sid, "title": o["title"], "artist": o["artist"], "album": o["album"], "duration": o.get("duration"), "art": o.get("art"), "object": o["id"]}}
