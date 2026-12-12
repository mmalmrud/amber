"""Favourite Spotify playlists: the only playlists the library shows (a BROWSE > ADD picker chooses them).

One file, data/spotify-favourites.json, per Spotify account (the account id from /me):
    {"last": "<account id>", "accounts": {"<account id>": [{"uri", "id", "name", "subtitle", "image"}, ...]}}
The name, subtitle and cover url are cached so the tile grid draws without any Web API call (it works offline and the library
opens at once). The picker refreshes the cache whenever it lists a favourite. Order = the order they were added.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from amber import jsonio, paths

log = logging.getLogger("amber.favourites")

PLAYLIST_URI = re.compile(r"^spotify:playlist:([A-Za-z0-9]{1,64})$")
MAX_FAVOURITES = 200
FIELDS = ("name", "subtitle", "image")


class FavouritesError(Exception):
    pass


def _clean(uri: str, meta: dict | None) -> dict:
    m = PLAYLIST_URI.match(uri) if isinstance(uri, str) else None
    if not m:
        raise FavouritesError(f"not a Spotify playlist: {uri!r}")
    meta = meta or {}
    out: dict[str, Any] = {"uri": uri, "id": m.group(1)}
    for k in FIELDS:
        v = meta.get(k)
        out[k] = v[:300] if isinstance(v, str) else None
    out["name"] = out["name"] or ""
    out["subtitle"] = out["subtitle"] or ""
    return out


class FavouritesStore:
    def __init__(self, path: Path | None = None):
        self._path = path
        self._data: dict | None = None

    @property
    def path(self) -> Path:
        return self._path or paths.DATA / "spotify-favourites.json"

    def _load(self) -> dict:
        if self._data is None:
            try:
                d = jsonio.read_json(self.path, {})
            except (ValueError, OSError):
                log.warning("favourites file is unreadable; starting empty")
                d = {}
            d = d if isinstance(d, dict) else {}
            accts = d.get("accounts") if isinstance(d.get("accounts"), dict) else {}
            self._data = {"last": d["last"] if isinstance(d.get("last"), str) else None,
                          "accounts": {a: [i for i in lst if isinstance(i, dict) and PLAYLIST_URI.match(str(i.get("uri")))]
                                       for a, lst in accts.items() if isinstance(lst, list)}}
        return self._data

    def _save(self) -> None:
        jsonio.atomic_write_json(self.path, self._data)

    @property
    def last_account(self) -> str | None:
        return self._load()["last"]

    def remember_account(self, account: str) -> None:
        d = self._load()
        if d["last"] != account:
            d["last"] = account
            self._save()

    def list(self, account: str) -> list[dict]:
        return [dict(i) for i in self._load()["accounts"].get(account, [])]

    def has(self, account: str, uri: str) -> bool:
        return any(i["uri"] == uri for i in self._load()["accounts"].get(account, []))

    def add(self, account: str, uri: str, meta: dict | None = None) -> bool:
        """True if it was added (False: already a favourite; its cached fields are refreshed)."""
        item = _clean(uri, meta)
        lst = self._load()["accounts"].setdefault(account, [])
        for i in lst:
            if i["uri"] == uri:
                self.refresh(account, [item])
                return False
        if len(lst) >= MAX_FAVOURITES:
            raise FavouritesError("TOO MANY FAVOURITES")
        lst.append(item)
        self._save()
        return True

    def remove(self, account: str, uri: str) -> bool:
        lst = self._load()["accounts"].get(account, [])
        keep = [i for i in lst if i["uri"] != uri]
        if len(keep) == len(lst):
            return False
        self._load()["accounts"][account] = keep
        self._save()
        return True

    def refresh(self, account: str, items: list[dict]) -> None:
        """Update the cached name/subtitle/cover of the favourites among `items` (Item dicts); writes only on a change."""
        by = {i["uri"]: i for i in self._load()["accounts"].get(account, [])}
        changed = False
        for it in items:
            cur = by.get(it.get("uri"))
            if not cur:
                continue
            for k in FIELDS:
                v = it.get(k)
                if isinstance(v, str) and v and cur.get(k) != v:
                    cur[k] = v[:300]
                    changed = True
        if changed:
            self._save()
