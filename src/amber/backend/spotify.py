"""Client for Spotify Soloist (official headless Connect client), over its local websocket.

Soloist (amber-soloist.service) listens on 127.0.0.1:<spotify.ws_port> with JSON text frames, no auth:
  -> {"type":"command","command":<name>, ...args}
  <- events: auth_state, playback_state, track_changed, playback_changed, context_changed, position_sync,
     volume_changed, queue_changed, options_changed, command_result, error.
This module keeps a `now` snapshot fragment (same keys as mpd.empty_now, source "spotify", plus the Spotify
uris) and reports changes through `on_now(now)` / `on_volume(percent)`. Absence is normal: it reconnects
with a growing backoff and never raises into the controller.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import aiohttp

log = logging.getLogger("amber.spotify")

BACKOFF_START_S, BACKOFF_MAX_S = 1.0, 30.0
CLOCK_TRUST_S = 30.0          # Soloist's timestamp_ms is used only when it is within this of our clock
PLAYING = ("playing", "buffering")
QUIET_S = 3.0                 # volume_changed this soon after our own commands / (re)connect / start of playback is not the user
QUIET_COMMANDS = ("play", "activate", "skip_next", "skip_prev", "set_volume")
PIN_VOLUME = 100              # Amber keeps Soloist here; the real volume lives in CamillaDSP
QUEUE_DEBOUNCE_S = 0.3        # get_queue {limit: 0} is requested this long after the last track/context change
RECOVER_DELAYS_S = (10.0, 30.0, 120.0, 600.0)   # restart amber-soloist this long after each failed login; the last repeats
SOLOIST_UNIT = "amber-soloist.service"
STORE_DIR = Path.home() / ".local" / "share" / "soloist"
SKIP_GAP_S = 0.15            # pause between the skip_next commands of a queue jump (4 in a row at this pace land on the right track)
QUEUE_BROADCAST_CAP = 10      # Soloist's own queue_changed broadcasts carry at most this many entries per side


def saved_session_exists(store: Path | None = None) -> bool:
    """True when a user has logged in: a non-empty directory under settings/Users/ or cache/Users/ in Soloist's store (seen on a
    paired Pi: settings/Users/<name>-user/, cache/Users/<name>-user/). An unpaired Soloist already has .device_id, crashpad/,
    cache/Storage/, settings/ad-device-state etc., and credentials/api_key is only the API key: none of those count."""
    store = store or STORE_DIR
    for sub in ("settings/Users", "cache/Users"):
        try:
            if any(d.is_dir() and any(d.iterdir()) for d in (store / sub).iterdir()):
                return True
        except OSError:
            pass
    return False


async def restart_soloist() -> bool:
    env = {**os.environ, "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"}
    try:
        p = await asyncio.create_subprocess_exec("systemctl", "--user", "restart", SOLOIST_UNIT, env=env,
                                                 stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        return await asyncio.wait_for(p.wait(), 60) == 0
    except (OSError, asyncio.TimeoutError) as e:
        log.warning("could not restart %s: %s", SOLOIST_UNIT, e)
        return False


def empty_spotify_now() -> dict:
    return {"source": "spotify", "title": "", "artist": "", "album": "", "duration": 0, "position": 0,
            "updated_at": 0, "playing": False, "cover_url": None, "uri": None, "album_uri": None, "artist_uri": None,
            "context_uri": None}


# ---- tolerant accessors: Soloist nests names as decorations.identity.name and covers under
# decorations.visual_identity.cover; a few shapes are accepted so a minor protocol change does not blank the UI.
def _get(d: Any, *path: str) -> Any:
    for k in path:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def _name(entity: Any) -> str:
    if not isinstance(entity, dict):
        return ""
    return str(_get(entity, "decorations", "identity", "name") or entity.get("name") or "")


def _uri(obj: Any) -> str | None:
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        return obj.get("uri") or _uri(obj.get("entity")) or None
    return None


def pick_cover(*containers: Any) -> str | None:
    """The 'large' cover url (else xlarge, default, then whatever is there)."""
    for c in containers:
        covers = _get(c, "decorations", "visual_identity", "cover")
        if isinstance(covers, list) and covers:
            by = {x.get("size"): x.get("url") for x in covers if isinstance(x, dict) and x.get("url")}
            for size in ("large", "xlarge", "default", "small"):
                if by.get(size):
                    return by[size]
            return next(iter(by.values()), None)
    return None


def _dec(item: Any, key: str) -> Any:
    """item[key], else item.decorations[key] (real Soloist nests creators/parent/playback under decorations)."""
    if not isinstance(item, dict):
        return None
    v = item.get(key)
    return v if v else _get(item, "decorations", key)


def parse_item(item: Any) -> dict:
    """Track entity (track_changed.item or playback_state.item) -> now fields. Only fields the payload provides are returned."""
    out: dict = {}
    if not isinstance(item, dict):
        return out
    if _uri(item):
        out["uri"] = _uri(item)
    if _name(item):
        out["title"] = _name(item)
    creators = _dec(item, "creators") or []
    artists = ", ".join(a for a in (_name(c.get("entity", c)) for c in creators if isinstance(c, dict)) if a) \
        if isinstance(creators, list) else ""
    if artists:
        out["artist"] = artists
    if isinstance(creators, list):       # impl-jump: the first credited artist, for NOW > GO TO ARTIST
        for c in creators:
            u = _uri(c.get("entity", c)) if isinstance(c, dict) else None
            if u and u.startswith("spotify:artist:"):
                out["artist_uri"] = u
                break
    parent = _dec(item, "parent")
    album = _get(parent, "entity") or parent
    if _name(album):
        out["album"] = _name(album)
    if _uri(album):
        out["album_uri"] = _uri(album)
    cover = pick_cover(item)
    if cover:
        out["cover_url"] = cover
    dur = _get(_dec(item, "playback"), "duration_ms")
    if isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur > 0:
        out["duration"] = float(dur) / 1000
    return out


def volume_of(msg: Any) -> int | None:
    """Volume percent from an event or state object (accepts 'volume': 50 or 'volume': {'volume'/'value'/'percent': 50})."""
    v = msg.get("volume") if isinstance(msg, dict) else msg
    if isinstance(v, dict):
        v = next((v[k] for k in ("volume", "value", "percent", "level") if k in v), None)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return int(round(v))


class SoloistClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 9090, *, clock: Callable[[], float] = time.time,
                 backoff_start: float = BACKOFF_START_S, backoff_max: float = BACKOFF_MAX_S,
                 queue_debounce_s: float = QUEUE_DEBOUNCE_S,
                 session_exists: Callable[[], bool] = saved_session_exists,
                 restart: Callable[[], Awaitable[Any]] = restart_soloist,
                 recover_delays: tuple[float, ...] = RECOVER_DELAYS_S):
        self.url = f"ws://{host}:{port}/"
        self.clock = clock
        self.backoff_start, self.backoff_max = backoff_start, backoff_max
        self.on_now: Callable[[dict], Awaitable[None]] | None = None
        self.on_volume: Callable[[int], Awaitable[None]] | None = None
        self.on_queue: Callable[[], Awaitable[None] | None] | None = None
        self.queue: dict = {"previous": [], "upcoming": []}      # raw queue_changed entries ({uid, source, item}), see backend/queue.py
        self.queue_uri: str | None = None                         # the playing track's uri when `queue` arrived (stale once the track moved on)
        self.context_name: str | None = None
        self.queue_debounce_s = queue_debounce_s
        self._queue_task: asyncio.Task | None = None
        self.session_exists, self.restart, self.recover_delays = session_exists, restart, recover_delays
        self.recover_step = 0                # how many recovery restarts since the last good login (picks the next delay)
        self._recover_task: asyncio.Task | None = None
        self._restarting = self._failed_during_restart = False
        self._recovering = False             # set at the first failed login with a saved session, cleared by a good login
        self._expect_full = False
        self.connected = False
        self.logged_in: bool | None = None
        self.active: bool | None = None      # Soloist's `is_active`: this device is the account's active Connect player (None: unknown/older Soloist)
        self.device_name: str | None = None  # the name Soloist registered as (auth_state.device_name)
        self.volume: int | None = None
        self.now = empty_spotify_now()
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._session: aiohttp.ClientSession | None = None
        self._warned = False
        self._first_state = True
        self._quiet_until = 0.0

    def _quiet(self) -> None:
        self._quiet_until = self.clock() + QUIET_S

    def quiet(self) -> None:
        """Public: a Web API transfer to this device is under way; the volume_changed it triggers is not the user's slider."""
        self._quiet()

    def _apply_item(self, item: Any) -> None:
        """Merge a parsed item into now; a different uri starts from blank details, same uri keeps what the payload omits."""
        p = parse_item(item)
        n = dict(self.now)
        if p.get("uri") and p["uri"] != n["uri"]:
            n.update(title="", artist="", album="", album_uri=None, artist_uri=None, cover_url=None, duration=0)
        n.update(p)
        self.now = n

    # ------------------------------------------------------------ connection
    async def run(self) -> None:
        backoff = self.backoff_start
        while True:
            try:
                if await self._session_once():
                    backoff = self.backoff_start
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("soloist session failed")
            await self._mark_down()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, self.backoff_max)

    async def _session_once(self) -> bool:
        """One connection. Returns True when it connected (so the backoff resets)."""
        if self._session is None:
            self._session = aiohttp.ClientSession()
        try:
            ws = await self._session.ws_connect(self.url, heartbeat=20, timeout=aiohttp.ClientWSTimeout(ws_close=3))
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
            if not self._warned:
                log.info("Soloist not reachable at %s (%s); will keep trying", self.url, e)
                self._warned = True
            return False
        self._ws, self.connected, self._warned, self._first_state = ws, True, False, True
        self._quiet()
        log.info("connected to Soloist at %s", self.url)
        await self.send("get_auth_state")
        await self.send("get_state")
        await self.request_queue(now=True)
        try:
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                    except ValueError:
                        continue
                    if isinstance(data, dict):
                        try:
                            await self.handle(data)
                        except asyncio.CancelledError:
                            raise
                        except Exception:                       # one odd event must not drop the connection (and leak the socket)
                            log.exception("handling Soloist event %r failed", data.get("type"))
                elif msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE):
                    break
        finally:
            await ws.close()
        log.info("Soloist connection closed")
        return True

    async def _mark_down(self) -> None:
        was = self.connected
        if self._queue_task is not None:
            self._queue_task.cancel()
            self._queue_task = None
        self.connected, self._ws, self.logged_in, self.active = False, None, None, None
        if was and self.now["playing"]:                 # the player is gone: do not show it as playing
            self.now = {**self.now, "playing": False}
            await self._emit_now()

    async def close(self) -> None:
        self._cancel_recover()
        if self._queue_task is not None:
            self._queue_task.cancel()
            self._queue_task = None
        if self._ws is not None:
            await self._ws.close()
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def send(self, command: str, **args) -> bool:
        if command in QUIET_COMMANDS and not (command == "set_volume" and args.get("volume") == PIN_VOLUME):
            self._quiet()                               # Soloist answers with volume_changed: not a user slider move
        return await self._send_raw(command, **args)

    async def skip_next_n(self, n: int, gap_s: float | None = None) -> int:
        """Soloist has no "play queue entry N" command: skip_next n times (Soloist's own queue order: user-queued tracks first, then
        the context), `gap_s` apart. Returns how many were sent (less than n: Soloist went away part way, the queue has moved)."""
        sent = 0
        for i in range(n):
            if i:
                await asyncio.sleep(SKIP_GAP_S if gap_s is None else gap_s)
            if not await self._send_raw("skip_next"):
                break
            sent += 1
        return sent

    async def _send_raw(self, command: str, **args) -> bool:
        ws = self._ws
        if ws is None or ws.closed:
            return False
        try:
            await ws.send_str(json.dumps({"type": "command", "command": command, **args}))
            return True
        except (aiohttp.ClientError, ConnectionError, RuntimeError) as e:
            log.warning("soloist command %s failed: %s", command, e)
            return False

    # ------------------------------------------------------------ events
    async def handle(self, msg: dict) -> None:
        t = msg.get("type")
        fn = getattr(self, f"_on_{t}", None) if isinstance(t, str) else None
        act = msg.get("is_active")
        flipped = isinstance(act, bool) and act != self.active
        if isinstance(act, bool):
            self.active = act
        if fn is not None:
            await fn(msg)
        if flipped:
            await self._emit_now()          # the owner re-decides whether this state is Amber's (Soloist mirrors the whole account)

    async def _emit_now(self) -> None:
        if self.on_now:
            await self.on_now(dict(self.now))

    def _set_position(self, position_ms: Any, timestamp_ms: Any = None) -> None:
        try:
            pos = max(0.0, float(position_ms) / 1000)
        except (TypeError, ValueError):
            return
        now = self.clock()
        ts = None
        try:
            ts = float(timestamp_ms) / 1000
        except (TypeError, ValueError):
            pass
        # the measurement time, if Soloist's clock agrees with ours; else "now"
        self.now = {**self.now, "position": pos,
                    "updated_at": ts if ts is not None and abs(now - ts) < CLOCK_TRUST_S and ts <= now else now}

    async def _on_auth_state(self, msg: dict) -> None:
        logged = bool(msg.get("logged_in"))
        if logged != self.logged_in:
            log.info("Soloist %s", "is paired" if logged else
                     "is not logged in" + (" (saved session: will restart it)" if self.session_exists() else
                                           " and not paired yet: choose the device in a Spotify app on the same network"))
        self.logged_in = logged
        if logged:
            self.recover_step, self._recovering = 0, False
            self._cancel_recover()
        elif self.session_exists():
            self._recovering = True
            self._schedule_recover()
        else:
            self._recovering = False
        if isinstance(msg.get("device_name"), str) and msg["device_name"]:
            self.device_name = msg["device_name"]
        self._quiet()

    @property
    def recovering(self) -> bool:
        """Not logged in although a saved session exists (the boot race: no network when Soloist started): restarts are under way."""
        return self._recovering and not self.logged_in

    def _cancel_recover(self) -> None:
        t, self._recover_task = self._recover_task, None
        if t is not None and t is not asyncio.current_task():
            t.cancel()

    def _schedule_recover(self) -> None:
        if self._recover_task is not None:
            self._failed_during_restart = self._restarting
            return
        i = min(self.recover_step, len(self.recover_delays) - 1)
        delay = self.recover_delays[i]
        log.info("Soloist is not logged in but has a saved session: restarting it in %.0f s (attempt %d)", delay, self.recover_step + 1)
        self._recover_task = asyncio.get_running_loop().create_task(self._recover_later(delay))

    async def _recover_later(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            self.recover_step += 1
            self._restarting, self._failed_during_restart = True, False
            await self.restart()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("recovery restart failed")
        finally:
            self._restarting = False
            if self._recover_task is asyncio.current_task():
                self._recover_task = None
                # an auth_state that arrived while restart() was still running was ignored (a task was pending): decide now
                if self._failed_during_restart and self._recovering and not self.logged_in:
                    self._schedule_recover()
                self._failed_during_restart = False

    async def _on_error(self, msg: dict) -> None:
        log.info("Soloist error: %s", msg.get("message"))

    async def _on_playback_state(self, msg: dict) -> None:
        status = msg.get("status")
        self._apply_item(msg.get("item"))
        n = dict(self.now)
        ctx = _uri(msg.get("context"))
        if ctx:
            n["context_uri"] = ctx
            if _name(msg.get("context")):
                self.context_name = _name(msg.get("context"))
        if status is not None:
            if status in PLAYING and not n["playing"]:
                self._quiet()                           # (re)activation: Soloist reports the session's stored volume
            n["playing"] = status in PLAYING
        self.now = n
        pos = msg.get("position")
        if isinstance(pos, dict):
            self._set_position(pos.get("position_ms"), pos.get("timestamp_ms"))
        v = volume_of(msg)
        if v is not None:
            self.volume = v
            if self._first_state and v != PIN_VOLUME:    # Amber keeps Soloist at 100 (volume lives in CamillaDSP)
                await self._send_raw("set_volume", volume=PIN_VOLUME)
        self._first_state = False
        await self._emit_now()

    async def _on_track_changed(self, msg: dict) -> None:
        self._apply_item(msg.get("item") if isinstance(msg.get("item"), dict) else msg)
        self._set_position(0)
        await self._emit_now()
        await self.request_queue()

    async def _on_playback_changed(self, msg: dict) -> None:
        status = msg.get("status")
        if status is None:
            return
        n, now = self.now, self.clock()
        if status in PLAYING and not n["playing"]:
            self._quiet()
        pos = n["position"] + (now - n["updated_at"] if n["playing"] and n["updated_at"] else 0)   # freeze/resume at the right spot
        self.now = {**n, "playing": status in PLAYING, "position": pos, "updated_at": now}
        await self._emit_now()

    async def _on_context_changed(self, msg: dict) -> None:
        ctx = msg.get("context")
        uri = _uri(ctx)
        if _name(ctx):
            self.context_name = _name(ctx)
        n = {**self.now, "context_uri": uri or self.now["context_uri"]}
        if not n["cover_url"]:
            n["cover_url"] = pick_cover(ctx, msg)
        if uri and uri.startswith("spotify:album:") and not n["album"]:
            n.update(album=_name(ctx), album_uri=n["album_uri"] or uri)
        self.now = n
        await self._emit_now()
        await self.request_queue()

    async def _on_position_sync(self, msg: dict) -> None:
        self._set_position(msg.get("position_ms"), msg.get("timestamp_ms"))
        await self._emit_now()

    async def _on_volume_changed(self, msg: dict) -> None:
        v = volume_of(msg)
        if v is None:
            return
        self.volume = v
        if self.clock() < self._quiet_until:
            log.info("Spotify volume %d%% ignored (follows our own command/activation); re-pinning to %d", v, PIN_VOLUME)
            if v != PIN_VOLUME:
                await self._send_raw("set_volume", volume=PIN_VOLUME)
            return
        if v != PIN_VOLUME and self.on_volume:
            log.info("Spotify volume %d%% forwarded", v)
            await self.on_volume(v)

    # ------------------------------------------------------------ queue (the Connect queue, shared with phones)
    async def request_queue(self, now: bool = False) -> None:
        """Ask Soloist for the whole queue (`get_queue {limit: 0}`; its reply arrives as a queue_changed event). Debounced: a burst of
        track/context changes sends one request, `queue_debounce_s` after the last."""
        if self._queue_task is not None:
            self._queue_task.cancel()
            self._queue_task = None
        if now:
            await self._send_get_queue()
            return
        self._queue_task = asyncio.get_running_loop().create_task(self._queue_later())

    async def _queue_later(self) -> None:
        try:
            await asyncio.sleep(self.queue_debounce_s)
            self._queue_task = None
            await self._send_get_queue()
        except asyncio.CancelledError:
            pass

    async def _send_get_queue(self) -> None:
        self._expect_full = True
        if not await self._send_raw("get_queue", limit=0):
            self._expect_full = False

    async def _on_queue_changed(self, msg: dict) -> None:
        prev, up = msg.get("previous"), msg.get("upcoming")
        self.queue = {"previous": prev if isinstance(prev, list) else [], "upcoming": up if isinstance(up, list) else []}
        self.queue_uri = self.now.get("uri")
        full, self._expect_full = self._expect_full, False
        if not full and max(len(self.queue["previous"]), len(self.queue["upcoming"])) >= QUEUE_BROADCAST_CAP:
            await self.request_queue()               # a capped broadcast: fetch the rest
        if self.on_queue:
            r = self.on_queue()
            if asyncio.iscoroutine(r):
                await r
