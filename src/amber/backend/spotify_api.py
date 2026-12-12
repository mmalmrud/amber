"""Spotify Web API: sign-in (Authorization Code + PKCE, no client secret) and a small read-only client for browsing.

Playback is Soloist's job (backend/spotify.py); this module only reads browse and library data.
Secrets: data/secrets/spotify.env (SPOTIFY_CLIENT_ID, SPOTIFY_REDIRECT_URI) and data/secrets/spotify-token.json (mode 600).
Tokens, authorization codes and the PKCE verifier are never logged.

`python -m amber.backend.spotify_api --probe` calls every endpoint once with the stored token and prints the HTTP
status per endpoint (which ones a Development Mode app may use).
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime
import hashlib
import logging
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode

import aiohttp

from amber import jsonio, paths

log = logging.getLogger("amber.spotify_api")
TRANSFER_POLLS = 6          # after a transfer, GET /me/player at most this many times ...
TRANSFER_POLL_S = 0.5       # ... this far apart (3 s in all) until Amber shows as the active device
SHUFFLE_REAPPLY_DELAY = 0.6  # seconds after PUT play before re-setting shuffle (tests patch this to 0)

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API_BASE = "https://api.spotify.com/v1"
SCOPES = ("user-library-read", "playlist-read-private", "playlist-read-collaborative",
          "user-read-recently-played", "user-follow-read", "user-read-playback-state",
          "user-modify-playback-state")
PLAYER_SCOPES = ("user-read-playback-state", "user-modify-playback-state")   # needed by the player endpoints (PLAY, queue)
PENDING_TTL_S = 600.0
PENDING_MAX = 8
REFRESH_MARGIN_S = 60.0
MAX_RETRY_AFTER_S = 30.0
MAX_429_RETRIES = 3
MAX_LIBRARY_PAGES = 10      # playlists / saved albums read for the recent-activity ordering (500 items)
TTL_LIST_S = 60.0           # library lists, recently played, search
TTL_ITEM_S = 600.0          # albums, playlists, artists
QUEUE_TTL_S = 3.0             # GET /me/player/queue (the fallback queue view)
CACHE_MAX = 256
PAGE = 50                   # most list endpoints allow 50
SEARCH_LIMIT = 10           # Development Mode: search limit max 10
SEARCH_TYPES = ("track", "album", "artist", "playlist")
OPTIONAL = ("saved_albums", "followed_artists")   # endpoints that may be unavailable to Development Mode apps
_ID = re.compile(r"^[A-Za-z0-9]{1,64}$")


class SpotifyApiError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class NotSignedIn(SpotifyApiError):
    pass


class NeedsReauth(SpotifyApiError):
    """The token lacks a scope (403 "Insufficient client scope", see reauth_403) or a player scope: the user must sign in again."""


def reauth_403(reason: str, message: str) -> bool:
    """Whether a 403 means "sign in again". Player refusals are 403s too and carry a reason code (NO_NEXT_TRACK,
    ALREADY_PAUSED, PREMIUM_REQUIRED, ...) or "Player command failed: ..." (often with reason UNKNOWN, e.g. Restriction
    violated): signing in again does not help those. A missing scope says so in the message, without a reason."""
    m = (message or "").lower()
    if "scope" in m:
        return True
    if reason or m.startswith("player command failed") or "not registered" in m:
        return False
    return True


# ---------------------------------------------------------------- PKCE (RFC 7636)
def make_verifier(nbytes: int = 64) -> str:
    """43..128 chars of [A-Za-z0-9-._~]: 64 random bytes -> 86 url-safe base64 chars."""
    return base64.urlsafe_b64encode(secrets.token_bytes(nbytes)).rstrip(b"=").decode("ascii")


def challenge_for(verifier: str) -> str:
    """S256: BASE64URL-ENCODE(SHA256(ASCII(verifier))) without padding."""
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


def make_state() -> str:
    return secrets.token_urlsafe(24)


def load_env(path: Path | None = None) -> dict[str, str]:
    """Parse KEY=VALUE lines (optional quotes, # comments). Missing file -> {}."""
    path = path or paths.DATA / "secrets" / "spotify.env"
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip("'\"")
    return out


# ---------------------------------------------------------------- token store
class TokenStore:
    def __init__(self, path: Path | None = None):
        self._path = path

    @property
    def path(self) -> Path:
        return self._path or paths.DATA / "secrets" / "spotify-token.json"

    def load(self) -> dict | None:
        try:
            d = jsonio.read_json(self.path)
        except (ValueError, OSError):
            log.warning("spotify token file is unreadable; treating as signed out")
            return None
        return d if isinstance(d, dict) and d.get("refresh_token") else None

    def save(self, tok: dict) -> None:
        jsonio.atomic_write_json(self.path, tok)       # mkstemp creates the temp file 0600
        os.chmod(self.path, 0o600)

    def delete(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


def tokens_from_response(resp: dict, old: dict | None, now: float) -> dict:
    """Token endpoint JSON -> stored form. A refresh may omit refresh_token/scope: keep the old ones."""
    old = old or {}
    return {
        "access_token": resp["access_token"],
        "refresh_token": resp.get("refresh_token") or old.get("refresh_token"),
        "expires_at": now + float(resp.get("expires_in", 3600)),
        "scope": resp.get("scope") or old.get("scope") or "",
        **({"display_name": old["display_name"]} if old.get("display_name") else {}),
    }


# ---------------------------------------------------------------- compact mappers
def pick_image(images: list | None) -> str | None:
    """Smallest image >= 160 px wide, else the largest; images without sizes: the first."""
    imgs = [i for i in (images or []) if isinstance(i, dict) and i.get("url")]
    if not imgs:
        return None
    sized = [i for i in imgs if isinstance(i.get("width"), int)]
    if not sized:
        return imgs[0]["url"]
    big = [i for i in sized if i["width"] >= 160]
    return (min(big, key=lambda i: i["width"]) if big else max(sized, key=lambda i: i["width"]))["url"]


def _names(objs: list | None) -> str:
    return ", ".join(o["name"] for o in (objs or []) if isinstance(o, dict) and o.get("name"))


def _total(obj: dict, *keys: str) -> int | None:
    """Playlists call their item count `tracks` (old) or `items` (Feb 2026 rename); both are {href, total}."""
    for k in keys:
        v = obj.get(k)
        if isinstance(v, dict) and isinstance(v.get("total"), int):
            return v["total"]
    return None


def compact(obj: dict | None, *, image_fallback: str | None = None) -> dict | None:
    """One Spotify object (track, album, artist, playlist, episode, show) -> {uri,id,type,name,subtitle,image[,duration_ms]}."""
    if not isinstance(obj, dict) or not obj.get("uri") or obj.get("is_local"):
        return None
    t = obj.get("type") or (obj["uri"].split(":") + ["", ""])[1]
    sub = ""
    if t == "track":
        sub = _names(obj.get("artists"))
    elif t == "album":
        sub = _names(obj.get("artists"))
    elif t == "artist":
        sub = ", ".join((obj.get("genres") or [])[:2])
    elif t == "playlist":
        n = _total(obj, "items", "tracks")
        owner = (obj.get("owner") or {}).get("display_name") or ""
        sub = " · ".join(p for p in (owner, f"{n} tracks" if n is not None else "") if p)
    elif t == "episode":
        sub = (obj.get("show") or {}).get("name") or ""
    elif t == "show":
        sub = obj.get("publisher") or ""
    img = pick_image(obj.get("images") or (obj.get("album") or {}).get("images") or (obj.get("show") or {}).get("images")) or image_fallback
    out = {"uri": obj["uri"], "id": obj.get("id") or obj["uri"].rsplit(":", 1)[-1], "type": t,
           "name": obj.get("name") or "", "subtitle": sub, "image": img}
    if t in ("track", "episode"):
        out["duration_ms"] = int(obj.get("duration_ms") or 0)
    return out


def compact_list(objs: list | None, **kw) -> list[dict]:
    return [c for c in (compact(o, **kw) for o in (objs or [])) if c]


def page(obj: dict | None, items: list[dict], offset: int) -> dict:
    """Paging wrapper for the UI: {items, total, offset, next_offset} (next_offset None at the end)."""
    obj = obj or {}
    total = obj.get("total") if isinstance(obj.get("total"), int) else offset + len(items)
    raw = len(obj.get("items") or [])
    nxt = offset + raw if obj.get("next") and raw else None
    return {"items": items, "total": total, "offset": offset, "next_offset": nxt}


def header(obj: dict) -> dict:
    h = compact(obj) or {}
    if obj.get("type") == "album":
        h["total_tracks"] = obj.get("total_tracks")
        h["year"] = (obj.get("release_date") or "")[:4] or None
    elif obj.get("type") == "playlist":
        h["total_tracks"] = _total(obj, "items", "tracks")
        h["description"] = obj.get("description") or ""
    return h


def playlist_entry(entry: dict | None) -> dict | None:
    """Playlist item: {added_at, item: {...}} (new) or {track: {...}} (old); null/removed entries are skipped."""
    if not isinstance(entry, dict):
        return None
    return compact(entry.get("item") or entry.get("track"))


def played_epoch(ts: Any) -> float | None:
    """Spotify `played_at` (ISO 8601 Z) -> epoch seconds."""
    if not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def playlist_row(entry: dict | None, position: int) -> dict:
    """Like playlist_entry but never drops a row (positions must match the context): local files, removed/unavailable tracks and
    other non-playable items become dimmed `unplayable` rows."""
    c = playlist_entry(entry)
    if c:
        return c
    obj = ((entry or {}).get("item") or (entry or {}).get("track")) if isinstance(entry, dict) else None
    obj = obj if isinstance(obj, dict) else {}
    local = bool(obj.get("is_local"))
    uri = obj.get("uri") or f"spotify:unavailable:{position}"
    return {"uri": uri, "id": uri, "type": "track", "name": obj.get("name") or ("LOCAL FILE" if local else "UNAVAILABLE"),
            "subtitle": (_names(obj.get("artists")) or ("LOCAL FILE" if local else "NOT AVAILABLE")), "image": None,
            "duration_ms": int(obj.get("duration_ms") or 0), "unplayable": True}


def recent_context_key(entry: dict) -> tuple[str, str] | None:
    """Context (album/playlist/artist) of a recently played entry, else the track's album."""
    ctx = entry.get("context") or {}
    track = entry.get("track") or {}
    if ctx.get("uri"):
        return ctx.get("type") or "", ctx["uri"]
    album = track.get("album") or {}
    return ("album", album["uri"]) if album.get("uri") else None


# ---------------------------------------------------------------- sign-in flow + client
class SpotifyWeb:
    def __init__(self, *, env_path: Path | None = None, store: TokenStore | None = None,
                 token_url: str = TOKEN_URL, authorize_url: str = AUTHORIZE_URL, api_base: str = API_BASE,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], Any] = asyncio.sleep,
                 session_factory: Callable[[], aiohttp.ClientSession] | None = None):
        self.env_path = env_path
        self.store = store or TokenStore()
        self.token_url, self.authorize_url, self.api_base = token_url, authorize_url, api_base
        self.clock, self.sleep = clock, sleep
        self._session_factory = session_factory or (lambda: aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)))
        self._session: aiohttp.ClientSession | None = None
        self._pending: dict[str, tuple[str, float]] = {}      # state -> (verifier, expires_at)
        self._tok: dict | None = self.store.load()
        self._refresh_lock = asyncio.Lock()
        self._save_lock = asyncio.Lock()
        self._cache: dict[tuple, tuple[float, Any]] = {}
        self.endpoint_status: dict[str, int] = {}             # logical endpoint -> last HTTP status seen
        self.unavailable: set[str] = set()                    # optional endpoints that answered 403/404
        self.on_change: Callable[[], None] | None = None      # signed-in state / name changed
        self.player_denied = False                            # a player call answered 403 with the current token
        self.local_activity: Callable[[], dict[str, float]] | None = None   # uri -> last played epoch, Amber's own record
        self._device: tuple[str, str] | None = None           # (device name, id) of the cached Soloist device
        self.on_transfer: Callable[[str], Any] | None = None  # "before"/"after" a transfer to Amber: lets the owner quiet Soloist's volume echo
        self.session_expired = False                          # the refresh token was rejected: signed out by Spotify, sign in again
        self.refresh_failed = False                           # the token endpoint answered an error (not a revoked token, not offline)
        self.online: bool | None = None                       # last network attempt reached Spotify (None: none yet)

    # ---- configuration
    def config(self) -> tuple[str, str]:
        env = load_env(self.env_path)
        cid, redirect = env.get("SPOTIFY_CLIENT_ID"), env.get("SPOTIFY_REDIRECT_URI")
        if not cid or not redirect:
            raise SpotifyApiError("Spotify sign-in is not configured: data/secrets/spotify.env needs "
                                  "SPOTIFY_CLIENT_ID and SPOTIFY_REDIRECT_URI")
        return cid, redirect

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = self._session_factory()
        return self._session

    # ---- status
    @property
    def signed_in(self) -> bool:
        return bool(self._tok and self._tok.get("refresh_token"))

    @property
    def display_name(self) -> str | None:
        return (self._tok or {}).get("display_name") or None

    def has_scopes(self, *wanted: str) -> bool:
        have = set(((self._tok or {}).get("scope") or "").split())
        return all(w in have for w in wanted)

    @property
    def needs_reauth(self) -> bool:
        """Signed in, but the token lacks a player scope (or a player call was refused): sign in again for the new permission."""
        return self.signed_in and (self.player_denied or not self.has_scopes(*PLAYER_SCOPES))

    @property
    def auth_state(self) -> str:
        """What the UI should say about the Web API account: ok | signed_out | expired (Spotify revoked the session) |
        reauth (the token lacks a player permission) | refresh_failed (the token endpoint refused the refresh)."""
        if not self.signed_in:
            return "expired" if self.session_expired else "signed_out"
        if self.refresh_failed:
            return "refresh_failed"
        return "reauth" if self.needs_reauth else "ok"

    def _set_online(self, ok: bool) -> None:
        if self.online is not ok:
            self.online = ok
            self._changed()

    def _set_refresh_failed(self, failed: bool) -> None:
        if self.refresh_failed != failed:
            self.refresh_failed = failed
            self._changed()

    def status(self) -> dict:
        t = self._tok or {}
        return {"signed_in": self.signed_in, "display_name": self.display_name, "needs_reauth": self.needs_reauth,
                "auth": self.auth_state, "online": self.online,
                "scopes": sorted((t.get("scope") or "").split()) if self.signed_in else [],
                "unavailable": sorted(self.unavailable), "endpoints": dict(sorted(self.endpoint_status.items()))}

    def _changed(self) -> None:
        if self.on_change:
            self.on_change()

    # ---- login
    def begin_login(self) -> str:
        """Create PKCE verifier + state (kept in memory for 10 min) and return the authorize URL."""
        cid, redirect = self.config()
        now = self.clock()
        self._pending = {s: v for s, v in self._pending.items() if v[1] > now}
        while len(self._pending) >= PENDING_MAX:                 # a stuck sign-in page must not grow this without bound
            del self._pending[next(iter(self._pending))]
        state, verifier = make_state(), make_verifier()
        self._pending[state] = (verifier, now + PENDING_TTL_S)
        q = {"client_id": cid, "response_type": "code", "redirect_uri": redirect, "scope": " ".join(SCOPES),
             "state": state, "code_challenge_method": "S256", "code_challenge": challenge_for(verifier)}
        return f"{self.authorize_url}?{urlencode(q)}"

    def take_pending(self, state: str | None) -> str:
        """Validate `state` (one-shot, unexpired) and return its verifier."""
        item = self._pending.pop(state or "", None)
        if item is None or item[1] <= self.clock():
            raise SpotifyApiError("sign-in state is unknown or expired; start again")
        return item[0]

    async def finish_login(self, state: str | None, code: str | None) -> None:
        verifier = self.take_pending(state)
        if not code:
            raise SpotifyApiError("no authorization code returned")
        cid, redirect = self.config()
        body = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
                "client_id": cid, "code_verifier": verifier}
        resp = await self._token_request(body)
        self._tok = tokens_from_response(resp, None, self.clock())
        self.player_denied = False
        self.session_expired = self.refresh_failed = False
        self._device = None
        self._cache.clear()
        self.unavailable.clear()
        self.endpoint_status.clear()
        await self._save_tok()
        log.info("spotify: signed in (scopes: %s)", self._tok["scope"])
        try:
            await self.me()                  # stores display_name
        except SpotifyApiError as e:
            log.warning("spotify: /me failed after sign-in: %s", e)
        self._changed()

    def logout(self, *, expired: bool = False) -> None:
        self._tok = None
        self.player_denied = False
        self.session_expired, self.refresh_failed = expired, False
        self._device = None
        self._pending.clear()
        self._cache.clear()
        self.unavailable.clear()
        self.endpoint_status.clear()
        self.store.delete()
        log.info("spotify: signed out")
        self._changed()

    # ---- tokens
    async def _save_tok(self) -> None:
        """Write the token file off the event loop (it fsyncs). Saves are serialised and always write the *current* token, so two
        overlapping writers (refresh, display name) can never leave an older refresh token on disk."""
        async with self._save_lock:
            if self._tok is not None:
                await asyncio.to_thread(self.store.save, dict(self._tok))

    async def _token_request(self, body: dict) -> dict:
        try:
            async with self._http().post(self.token_url, data=body) as r:
                try:
                    data = await r.json(content_type=None)
                except ValueError:
                    data = {}
                if r.status != 200:
                    err = data.get("error") if isinstance(data, dict) else None
                    desc = data.get("error_description") if isinstance(data, dict) else None
                    self._set_online(True)
                    raise SpotifyApiError(f"token endpoint refused ({r.status}): {err or ''} {desc or ''}".strip(), r.status)
                self._set_online(True)
                return data
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:        # a request timeout raises TimeoutError, not ClientError
            self._set_online(False)
            raise SpotifyApiError(f"token endpoint unreachable: {e.__class__.__name__}") from e

    async def refresh(self) -> None:
        cid, _ = self.config()
        before = self._tok
        async with self._refresh_lock:
            old = self._tok
            if not old or not old.get("refresh_token"):
                raise NotSignedIn("not signed in to Spotify")
            if old is not before:                 # another task refreshed (or signed in again) while we waited
                return
            try:
                resp = await self._token_request({"grant_type": "refresh_token", "refresh_token": old["refresh_token"],
                                                  "client_id": cid})
            except SpotifyApiError as e:
                if e.status in (400, 401):            # invalid_grant: revoked or expired refresh token
                    log.warning("spotify: refresh token rejected, signing out")
                    self.logout(expired=True)
                    raise NotSignedIn("Spotify session expired; sign in again") from e
                if e.status is not None:              # the endpoint answered with an error (5xx ...): say so in the UI
                    log.warning("spotify: token refresh failed (%s)", e)
                    self._set_refresh_failed(True)
                raise
            self._tok = tokens_from_response(resp, old, self.clock())
            await self._save_tok()
            self._set_refresh_failed(False)
            log.debug("spotify: access token refreshed")

    async def _access_token(self) -> str:
        if not self.signed_in:
            raise NotSignedIn("not signed in to Spotify")
        if self._tok.get("expires_at", 0) - REFRESH_MARGIN_S <= self.clock():
            await self.refresh()
        return self._tok["access_token"]

    # ---- HTTP
    async def _get(self, name: str, path: str, params: dict | None = None, *, ttl: float = TTL_LIST_S, empty_ok: bool = False) -> dict:
        """GET api_base+path with the cache; refreshes once on 401; honours Retry-After on 429."""
        params = {k: v for k, v in (params or {}).items() if v is not None}
        key = (path, tuple(sorted(params.items())))
        hit = self._cache.get(key)
        if hit and hit[0] > self.clock():
            return hit[1]
        refreshed, tries = False, 0
        while True:
            token = await self._access_token()
            try:
                async with self._http().get(self.api_base + path, params=params,
                                            headers={"Authorization": f"Bearer {token}"}) as r:
                    status = r.status
                    retry_after = r.headers.get("Retry-After")
                    try:
                        data = await r.json(content_type=None) if status != 204 else {}
                    except ValueError:
                        data = {}
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                self._set_online(False)
                raise SpotifyApiError(f"Spotify API unreachable: {e.__class__.__name__}") from e
            self._set_online(True)
            if status == 401 and not refreshed:
                refreshed = True
                await self.refresh()
                continue
            if status == 429 and tries < MAX_429_RETRIES:
                tries += 1
                try:
                    wait = min(max(float(retry_after or 1), 0.0), MAX_RETRY_AFTER_S)
                except ValueError:
                    wait = 1.0
                log.info("spotify api: 429 on %s, waiting %.1fs", name, wait)
                await self.sleep(wait)
                continue
            break
        self.endpoint_status[name] = status
        if status == 204 and empty_ok:
            return {}
        if status != 200:
            msg = ((data.get("error") or {}).get("message") if isinstance(data, dict) and isinstance(data.get("error"), dict) else None) or ""
            if status in (403, 404):
                log.info("spotify api: GET %s -> %s (endpoint or scope not available to this app) %s", name, status, msg)
            else:
                log.warning("spotify api: GET %s -> %s %s", name, status, msg)
            raise SpotifyApiError(f"Spotify API {name} failed ({status}) {msg}".strip(), status)
        if len(self._cache) >= CACHE_MAX:
            now = self.clock()
            self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
            if len(self._cache) >= CACHE_MAX:
                self._cache.clear()
        self._cache[key] = (self.clock() + ttl, data)
        return data

    @staticmethod
    def _id(i: str | None) -> str:
        if not isinstance(i, str) or not _ID.match(i):
            raise SpotifyApiError(f"bad Spotify id {i!r}")
        return i

    async def _optional(self, name: str, path: str, params: dict) -> dict | None:
        """Endpoints that may not exist for Development Mode apps: 403/404 -> None and remember it."""
        try:
            data = await self._get(name, path, params)
        except SpotifyApiError as e:
            if e.status in (403, 404):
                self.unavailable.add(name)
                return None
            raise
        self.unavailable.discard(name)
        return data

    # ---- player (Web API): PUT/POST on /me/player/*
    async def _send(self, method: str, name: str, path: str, params: dict | None = None, body: dict | None = None) -> None:
        """PUT/POST api_base+path (no cache); refreshes once on 401, honours Retry-After on 429. Errors carry `.status`/`.reason`."""
        params = {k: v for k, v in (params or {}).items() if v is not None}
        refreshed, tries = False, 0
        while True:
            token = await self._access_token()
            try:
                async with self._http().request(method, self.api_base + path, params=params, json=body,
                                                headers={"Authorization": f"Bearer {token}"}) as r:
                    status, retry_after = r.status, r.headers.get("Retry-After")
                    try:
                        data = await r.json(content_type=None) if status not in (202, 204) else {}
                    except ValueError:
                        data = {}
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                self._set_online(False)
                raise SpotifyApiError(f"Spotify API unreachable: {e.__class__.__name__}") from e
            self._set_online(True)
            if status == 401 and not refreshed:
                refreshed = True
                await self.refresh()
                continue
            if status == 429 and tries < MAX_429_RETRIES:
                tries += 1
                try:
                    wait = min(max(float(retry_after or 1), 0.0), MAX_RETRY_AFTER_S)
                except ValueError:
                    wait = 1.0
                await self.sleep(wait)
                continue
            break
        self.endpoint_status[name] = status
        if status >= 300:
            err = data.get("error") if isinstance(data, dict) else None
            err = err if isinstance(err, dict) else {}
            msg, reason = err.get("message") or "", err.get("reason") or ""
            log.info("spotify api: %s %s -> %s %s %s", method, name, status, reason, msg)
            cls = NeedsReauth if status == 403 and reauth_403(reason, msg) else SpotifyApiError
            e = cls(f"Spotify API {name} failed ({status}) {reason or msg}".strip(), status)
            e.reason = reason
            try:
                e.retry_after = float(retry_after) if status == 429 and retry_after else None    # seconds Spotify still asks for
            except ValueError:
                e.retry_after = None
            raise e

    async def device_id(self, name: str, refresh: bool = False) -> str:
        """Id of the Connect device called `name` (Soloist); cached, `refresh` forces a new GET /me/player/devices."""
        if not refresh and self._device and self._device[0] == name:
            return self._device[1]
        self._device = None
        d = await self._get("devices", "/me/player/devices", ttl=0)
        for dev in d.get("devices") or []:
            if dev.get("name") == name and dev.get("id"):
                self._device = (name, dev["id"])
                return dev["id"]
        raise SpotifyApiError(f"Spotify device {name!r} not found", 404)

    async def _on_device(self, device_name: str, call: Callable[[str], Any]) -> Any:
        """Run `call(device_id)` for the Soloist device; a 404 (device gone/not listed) refreshes the device list once and retries.
        A missing scope (403, see reauth_403, or a token without the player scopes) raises NeedsReauth; other 403s
        (player refusals) raise SpotifyApiError."""
        if not self.signed_in:
            raise NotSignedIn("not signed in to Spotify")
        if not self.has_scopes(*PLAYER_SCOPES):
            raise NeedsReauth("sign in again for the playback permission", 403)
        for attempt in (0, 1):
            try:
                did = await self.device_id(device_name, refresh=attempt == 1)
                return await call(did)
            except NeedsReauth:
                self.player_denied = True
                self._changed()
                raise
            except SpotifyApiError as e:
                if e.status == 404 and attempt == 0:
                    self._device = None
                    continue
                raise

    async def player(self, device_name: str, method: str, path: str, params: dict | None = None, body: dict | None = None) -> None:
        """One player call on the Soloist device (device_id query parameter); see _on_device for errors. A play call with device_id
        starts playback on the device, but does NOT make it the active one when another Connect device is: see ensure_active."""
        await self._on_device(device_name, lambda did: self._send(method, "player", path, {**(params or {}), "device_id": did}, body))

    async def _active_device(self) -> str | None:
        """Id of the active Connect device (GET /me/player), None when there is none (204)."""
        d = await self._get("playback", "/me/player", ttl=0, empty_ok=True)
        dev = d.get("device") if isinstance(d, dict) else None
        return dev.get("id") if isinstance(dev, dict) else None

    async def active_player(self) -> dict | None:
        """The active Connect device {id, name} (one GET /me/player), None when nothing is active (204)."""
        d = await self._get("playback", "/me/player", ttl=0, empty_ok=True)
        dev = d.get("device") if isinstance(d, dict) else None
        return {"id": dev.get("id"), "name": dev.get("name") or ""} if isinstance(dev, dict) and dev.get("is_active", True) else None

    async def _is_active(self, did: str) -> bool:
        return await self._active_device() == did

    async def ensure_active(self, device_name: str, *, play: bool = False) -> bool:
        """Make the Soloist device the active Connect device ("play here"). One GET /me/player says whether it already is (then
        nothing else is sent); if not, PUT /me/player {device_ids: [id], play} and poll (at most TRANSFER_POLLS x TRANSFER_POLL_S = 3 s)
        until it shows as active. `play` True also resumes/starts playback on it, False keeps the paused/playing state of the transfer.
        Returns True when a transfer was made. Only done when ANOTHER device is active: with none active there is nothing to transfer
        (Spotify answers a transfer 500) and a play call with device_id starts it on Amber anyway. Errors as in _on_device, except that
        a failing state check or transfer (other than a missing scope, or a 404 during the transfer) is logged and the caller goes on without it."""
        async def call(did: str) -> bool:
            try:
                active = await self._active_device()
                if active is None or active == did:
                    return False
            except NeedsReauth:
                raise
            except SpotifyApiError as e:
                log.info("spotify: cannot read the player state (%s); not taking over", e)
                return False
            log.info("spotify: %r is not the active device: transferring playback (play=%s)", device_name, play)
            if self.on_transfer:
                r = self.on_transfer("before")
                if asyncio.iscoroutine(r):
                    await r
            try:
                try:
                    await self._send("PUT", "transfer", "/me/player", None, {"device_ids": [did], "play": play})
                except SpotifyApiError as e:
                    if isinstance(e, NeedsReauth) or e.status == 404:
                        raise
                    log.warning("spotify: transfer failed (%s); going on without it", e)
                    return False
                for _ in range(TRANSFER_POLLS):
                    await self.sleep(TRANSFER_POLL_S)
                    try:
                        if await self._is_active(did):
                            break
                    except SpotifyApiError as e:
                        if isinstance(e, NeedsReauth):
                            raise
                else:
                    log.info("spotify: %r not reported active after %.1fs, going on", device_name, TRANSFER_POLLS * TRANSFER_POLL_S)
            finally:
                if self.on_transfer:
                    r = self.on_transfer("after")
                    if asyncio.iscoroutine(r):
                        await r
            return True
        return bool(await self._on_device(device_name, call))

    async def skip(self, device_name: str, direction: str) -> None:
        """POST /me/player/next|previous on the device."""
        await self.player(device_name, "POST", "/me/player/next" if direction == "next" else "/me/player/previous")

    async def play(self, device_name: str, *, context_uri: str | None = None, uris: list[str] | None = None,
                   offset: dict | None = None, fallback_offset: dict | None = None, shuffle: bool | None = None) -> None:
        """Start playback on the device. `shuffle` is set first (PUT shuffle), then PUT play with the context/uris and offset
        ({"uri"} preferred; on 400 retried with `fallback_offset` such as {"position": n}). If another Connect device is the
        active player the device is taken over first (ensure_active), else the calls would land on that device."""
        await self.ensure_active(device_name)
        if shuffle is not None:
            await self.player(device_name, "PUT", "/me/player/shuffle", {"state": "true" if shuffle else "false"})
        body: dict = {}
        if context_uri:
            body["context_uri"] = context_uri
        if uris:
            body["uris"] = list(uris)
        if offset:
            body["offset"] = offset
        try:
            await self.player(device_name, "PUT", "/me/player/play", None, body)
        except SpotifyApiError as e:
            if e.status == 400 and offset and fallback_offset:
                log.info("spotify: offset %s rejected, retrying with %s", offset, fallback_offset)
                await self.player(device_name, "PUT", "/me/player/play", None, {**body, "offset": fallback_offset})
            else:
                raise
        if shuffle is not None:
            # Verified on the device: starting a context re-applies Spotify's remembered shuffle state, so the
            # PUT before play is not enough. Set it again once playback has started (the current track is kept).
            await asyncio.sleep(SHUFFLE_REAPPLY_DELAY)
            await self.player(device_name, "PUT", "/me/player/shuffle", {"state": "true" if shuffle else "false"})

    async def queue(self, device_name: str, uri: str) -> None:
        await self.player(device_name, "POST", "/me/player/queue", {"uri": uri})

    async def queue_get(self) -> dict:
        """GET /me/player/queue -> {"current": Item|None, "items": [Item]} (compact tracks/episodes; the API returns up to ~20)."""
        d = await self._get("queue", "/me/player/queue", ttl=QUEUE_TTL_S)
        return {"current": compact(d.get("currently_playing")) if isinstance(d, dict) else None,
                "items": compact_list(d.get("queue") if isinstance(d, dict) else None)}

    # ---- helpers for the UI
    async def me(self) -> dict:
        d = await self._get("me", "/me", ttl=TTL_ITEM_S)
        name = d.get("display_name") or d.get("id") or ""
        if self._tok is not None and name and self._tok.get("display_name") != name:
            self._tok["display_name"] = name
            await self._save_tok()
            self._changed()
        return {"id": d.get("id"), "display_name": name, "image": pick_image(d.get("images"))}

    async def activity(self) -> dict[str, float]:
        """context uri -> last played (epoch s): Amber's own record (contexts started here / seen in Soloist) merged with the
        Web API's recently-played (up to 50; the context uri, else the track's album). The newest timestamp wins."""
        act = {u: float(t) for u, t in (self.local_activity() if self.local_activity else {}).items() if isinstance(t, (int, float))}
        try:
            d = await self._get("recently_played", "/me/player/recently-played", {"limit": PAGE})
        except SpotifyApiError as e:
            log.info("spotify: no recently-played for ordering: %s", e)
            d = {}
        for e in d.get("items") or []:
            key, ts = recent_context_key(e), played_epoch(e.get("played_at"))
            if key and ts is not None and ts > act.get(key[1], 0):
                act[key[1]] = ts
        return act

    async def _by_activity(self, name: str, fetch: Callable[[int], Any], offset: int) -> dict:
        """A whole library list (playlists, saved albums) ordered by recent activity, most recent first; the ones without any
        activity follow in the API's order. Reads up to MAX_LIBRARY_PAGES pages, then pages the result by `offset`."""
        first = await fetch(0)
        items, seen, nxt, pages = list(first["items"]), {i["uri"] for i in first["items"]}, first["next_offset"], 1
        while nxt is not None and pages < MAX_LIBRARY_PAGES:
            p = await fetch(nxt)
            fresh = [i for i in p["items"] if i["uri"] not in seen]
            if not fresh and not p["items"]:
                break
            items += fresh
            seen.update(i["uri"] for i in fresh)
            nxt, pages = (p["next_offset"] if fresh else None), pages + 1
        if len(items) > 1:
            act = await self.activity()
            items.sort(key=lambda i: -act.get(i["uri"], 0) if i["uri"] in act else float("inf"))     # stable: rest keeps API order
        end = offset + PAGE
        return {"items": items[offset:end], "total": max(first["total"], len(items)), "offset": offset,
                "next_offset": end if end < len(items) else None}

    async def _playlists_page(self, offset: int) -> dict:
        d = await self._get("playlists", "/me/playlists", {"limit": PAGE, "offset": offset})
        return page(d, compact_list(d.get("items")), offset)

    async def playlists(self, offset: int = 0) -> dict:
        return await self._by_activity("playlists", self._playlists_page, offset)

    async def playlist(self, pid: str) -> dict:
        d = await self._get("playlist", f"/playlists/{self._id(pid)}", ttl=TTL_ITEM_S)
        return header(d)

    async def playlist_items(self, pid: str, offset: int = 0) -> dict:
        d = await self._get("playlist_items", f"/playlists/{self._id(pid)}/items", {"limit": PAGE, "offset": offset}, ttl=TTL_ITEM_S)
        return page(d, [playlist_row(e, offset + i) for i, e in enumerate(d.get("items") or [])], offset)

    async def album(self, aid: str) -> dict:
        d = await self._get("album", f"/albums/{self._id(aid)}", ttl=TTL_ITEM_S)
        return header(d)

    async def album_tracks(self, aid: str, offset: int = 0, image: str | None = None) -> dict:
        d = await self._get("album_tracks", f"/albums/{self._id(aid)}/tracks", {"limit": PAGE, "offset": offset}, ttl=TTL_ITEM_S)
        return page(d, compact_list(d.get("items"), image_fallback=image), offset)

    async def artist(self, aid: str) -> dict:
        d = await self._get("artist", f"/artists/{self._id(aid)}", ttl=TTL_ITEM_S)
        return header(d)

    async def artist_albums(self, aid: str, offset: int = 0) -> dict:
        d = await self._get("artist_albums", f"/artists/{self._id(aid)}/albums",
                            {"include_groups": "album,single", "limit": PAGE, "offset": offset}, ttl=TTL_ITEM_S)
        return page(d, compact_list(d.get("items")), offset)

    async def saved_tracks(self, offset: int = 0) -> dict:
        d = await self._get("saved_tracks", "/me/tracks", {"limit": PAGE, "offset": offset})
        return page(d, [c for c in (compact(e.get("track")) for e in d.get("items") or []) if c], offset)

    async def _saved_albums_page(self, offset: int) -> dict:
        d = await self._optional("saved_albums", "/me/albums", {"limit": PAGE, "offset": offset})
        if d is None:
            return {"items": [], "total": 0, "offset": offset, "next_offset": None}
        return page(d, [c for c in (compact(e.get("album")) for e in d.get("items") or []) if c], offset)

    async def saved_albums(self, offset: int = 0) -> dict:
        return await self._by_activity("saved_albums", self._saved_albums_page, offset)

    async def followed_artists(self, after: str | None = None) -> dict:
        d = await self._optional("followed_artists", "/me/following", {"type": "artist", "limit": PAGE, "after": after})
        if d is None:
            return {"items": [], "total": 0, "next_after": None}
        a = d.get("artists") or {}
        items = compact_list(a.get("items"))
        nxt = (a.get("cursors") or {}).get("after") if a.get("next") else None
        return {"items": items, "total": a.get("total", len(items)), "next_after": nxt}

    async def recently_played(self) -> dict:
        """Tracks, newest first, with `played_at` and the `context` uri they were played from."""
        d = await self._get("recently_played", "/me/player/recently-played", {"limit": PAGE})
        items = []
        for e in d.get("items") or []:
            c = compact(e.get("track"))
            if c:
                c["played_at"] = e.get("played_at")
                c["context_uri"] = (e.get("context") or {}).get("uri")
                items.append(c)
        return {"items": items, "total": len(items), "offset": 0, "next_offset": None}

    async def recent_contexts(self, limit: int = 10, lookups: int = 6) -> list[dict]:
        """Recently played, deduplicated by context (album/playlist/artist, else the track's album)."""
        d = await self._get("recently_played", "/me/player/recently-played", {"limit": PAGE})
        seen: dict[str, dict | None] = {}
        for e in d.get("items") or []:
            key = recent_context_key(e)
            if not key or key[1] in seen or len(seen) >= limit:
                continue
            ctype, uri = key
            if ctype == "album":
                seen[uri] = compact((e.get("track") or {}).get("album"))
            else:
                seen[uri] = {"uri": uri, "type": ctype, "id": uri.rsplit(":", 1)[-1]}     # resolved below
        out = []
        for uri, c in seen.items():
            if c is not None and "name" not in c and lookups > 0:
                lookups -= 1
                try:
                    c = header(await self._get(c["type"], f"/{c['type']}s/{self._id(c['id'])}", ttl=TTL_ITEM_S))
                except SpotifyApiError as e:
                    log.info("spotify: could not resolve recent context %s: %s", uri, e)
                    c = None
            if c and "name" in c:
                out.append(c)
        return out

    async def search(self, q: str, types: list[str] | tuple[str, ...] | None = None, offset: int = 0) -> dict:
        types = [t for t in (types or SEARCH_TYPES) if t in SEARCH_TYPES] or list(SEARCH_TYPES)
        if not q or not q.strip():
            return {t + "s": {"items": [], "total": 0, "offset": offset, "next_offset": None} for t in types}
        d = await self._get("search", "/search", {"q": q.strip(), "type": ",".join(types), "limit": SEARCH_LIMIT, "offset": offset})
        out = {}
        for t in types:
            sec = d.get(t + "s") or {}
            out[t + "s"] = page(sec, compact_list(sec.get("items")), offset)
        return out

    async def home(self) -> dict:
        sections = []
        try:
            recent = await self.recent_contexts()
        except SpotifyApiError as e:
            log.info("spotify home: recent failed: %s", e)
            recent = []
        if recent:
            sections.append({"id": "recent", "title": "RECENTLY PLAYED", "items": recent})
        pl = await self.playlists(0)
        sections.append({"id": "playlists", "title": "YOUR PLAYLISTS", "items": pl["items"], "total": pl["total"]})
        sa = await self.saved_albums(0)
        if "saved_albums" not in self.unavailable and sa["items"]:
            sections.append({"id": "saved_albums", "title": "SAVED ALBUMS", "items": sa["items"], "total": sa["total"]})
        return {"what": "home", "sections": sections}

    async def browse(self, what: str, id: str | None = None, offset: int = 0, q: str | None = None,
                     types: list[str] | None = None, after: str | None = None) -> dict:
        offset = max(0, int(offset or 0))
        if not self.signed_in:
            raise NotSignedIn("not signed in to Spotify")
        if what == "home":
            out = await self.home()
        elif what == "playlists":
            out = {"what": what, **await self.playlists(offset)}
        elif what == "playlist":
            out = {"what": what, "header": await self.playlist(id), **await self.playlist_items(id, offset)}
        elif what == "album":
            hdr = await self.album(id)
            out = {"what": what, "header": hdr, **await self.album_tracks(id, offset, image=hdr.get("image"))}
        elif what == "artist":
            out = {"what": what, "header": await self.artist(id), **await self.artist_albums(id, offset)}
        elif what == "saved_tracks":
            out = {"what": what, **await self.saved_tracks(offset)}
        elif what == "saved_albums":
            out = {"what": what, **await self.saved_albums(offset)}
        elif what == "artists":
            out = {"what": what, **await self.followed_artists(after)}
        elif what == "recent":
            out = {"what": what, **await self.recently_played()}
        elif what == "search":
            out = {"what": what, "q": q or "", "results": await self.search(q or "", types, offset)}
        else:
            raise SpotifyApiError(f"unknown browse target {what!r}")
        out["unavailable"] = sorted(self.unavailable)
        return out

    async def probe(self) -> dict[str, int | str]:
        """Call each endpoint once (first page, tiny) and report the HTTP status; for `--probe`."""
        res: dict[str, int | str] = {}

        async def one(name: str, coro):
            try:
                await coro
                res[name] = 200
            except SpotifyApiError as e:
                res[name] = e.status or str(e)
        await one("me", self.me())
        pl = None
        try:
            pl = await self.playlists(0)
            res["playlists"] = 200
        except SpotifyApiError as e:
            res["playlists"] = e.status or str(e)
        if pl and pl["items"]:
            await one("playlist", self.playlist(pl["items"][0]["id"]))
            await one("playlist_items", self.playlist_items(pl["items"][0]["id"]))
        await one("saved_tracks", self.saved_tracks(0))
        sa = await self.saved_albums(0)
        res["saved_albums"] = self.endpoint_status.get("saved_albums", "n/a")
        await one("followed_artists", self.followed_artists())
        res["followed_artists"] = self.endpoint_status.get("followed_artists", "n/a")
        await one("recently_played", self.recently_played())
        await one("search", self.search("a", ["track"]))
        album = sa["items"][0]["id"] if sa["items"] else None
        artist_id = None
        if not album:
            try:
                s = await self.search("a", ["album", "artist"])
                album = (s["albums"]["items"] or [{}])[0].get("id")
                artist_id = (s["artists"]["items"] or [{}])[0].get("id")
            except SpotifyApiError:
                pass
        if album:
            await one("album", self.album(album))
            await one("album_tracks", self.album_tracks(album))
        if artist_id:
            await one("artist", self.artist(artist_id))
            await one("artist_albums", self.artist_albums(artist_id))
        return res


def _main() -> None:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m amber.backend.spotify_api")
    ap.add_argument("--probe", action="store_true", help="print the HTTP status of each Web API endpoint (needs a prior sign-in)")
    args = ap.parse_args()
    if not args.probe:
        ap.error("nothing to do (use --probe)")

    async def run() -> int:
        api = SpotifyWeb()
        try:
            if not api.signed_in:
                print("not signed in (SRC > SPOTIFY > EDIT > SIGN IN)")
                return 1
            for name, status in (await api.probe()).items():
                print(f"{name:18} {status}")
            return 0
        finally:
            await api.close()
    raise SystemExit(asyncio.run(run()))


if __name__ == "__main__":
    _main()
