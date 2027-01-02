"""The backend's brain: owns the state, applies it to CamillaDSP, handles commands and inputs.

Everything hardware-ish (CamillaDSP, MPD, inputs) is injected so tests and --mock-hw can swap fakes in.
Headphone switching, in short (all through CamillaDSP faders, no config reload; see camilla_gen.py):
  plug in : speakers gate (Aux1) mutes -> Main volume = headphone volume -> headphone gate (Aux2) opens
  unplug  : headphone gate mutes -> wait for the ramp -> Main volume = speaker volume -> speakers gate opens
"""
from __future__ import annotations

import asyncio
import collections
import copy
import json
import logging
import os
import re
import signal
import subprocess
import time
from typing import Any, Callable

from amber import camilla_gen, paths, settings
from amber.backend import bridges as bridges_mod
from amber.backend import network as network_mod
from amber.backend import roomcorr as rc_mod
from amber.backend import engine as engine_mod
from amber.backend import state as state_store
from amber.backend import sysstats as sysstats_mod
from amber.backend import osupdates as osupdates_mod
from amber.backend import updates as updates_mod
from amber.backend.camilla import AUX1, AUX2, AUX3
from amber.backend.idle import IdleConfig, IdleMachine
from amber.backend.mpd import MpdError, empty_now
from amber.backend.spotify import empty_spotify_now
from amber.backend.queue import QueueError, QueueHub, SpotifyQueue, make_queue
from amber.backend.queue_feed import QueueFeeder, RateLimited
from amber.backend.favourites import FavouritesStore
from amber.backend.browse import BrowseError, BrowseHub, SpotifyProvider, play_uri
from amber.backend import nas as nas_mod
from amber.backend import youtube as youtube_mod
from amber.backend import usbin as usbin_mod
from amber.backend.nas_browse import NasProvider
from amber.backend.nas_queue import NasPlayer, NasQueue
from amber.backend.spotify_api import NeedsReauth, SpotifyApiError, SpotifyWeb
from amber.backend.volume import VolumeModel
from amber.backend.wm import MockDesktop

log = logging.getLogger("amber.controller")

SOURCES = ("nas", "spotify", "bluetooth", "youtube", "usb")
AUDIO_ACTIVE_DB = -70.0       # capture RMS above this counts as "something is playing"
AUDIO_HOLD_S = 5.0
CLIP_HOLD_S = 3.0
MAX_USER_PRESETS = 20
SWEDISH_PRESET_NAMES = ('LINJÄR', 'VARM', 'LJUS', 'RÖST')   # how the panel shows FLAT, WARM, BRIGHT, VOCAL in Swedish: saved presets may not take them either
DSP_DIP_KEYS = ("dsp.bypass", "output.mode")      # topology changes: duck the output while the pipeline is rebuilt (see apply_dsp)
LOOP_BACKOFF_MAX_S = 10.0     # a failing background loop retries after 1, 2, 4 ... this many seconds
POWEROFF_STEP_TIMEOUT_S = 3.0
ENGINE_POLL_S = 600.0        # how often install-state.json / the soloist binary are re-read for the SRC > SPOTIFY > EDIT ENGINE row
SPOTIFY_URI = re.compile(r"^spotify:[a-z]+(:[A-Za-z0-9_.-]+)+$")
PLAY_ACTIONS = ("now", "next", "queue", "from_here")
CONTEXT_PLAYED_CAP = 500        # contexts remembered in state.json (uri -> last played)
QUEUE_CAP = 50                  # "add album/playlist to queue" adds at most this many tracks (one Soloist command each)
RECENT_QUERIES = 8
RECENT_SEARCHES_YT = 20                 # YouTube keeps its own, longer list of recent searches (UX2-23)
SPOTIFY_TRACK = re.compile(r"^spotify:track:[A-Za-z0-9]{1,64}$")
SPOTIFY_CONTEXT = re.compile(r"^spotify:(album|playlist):[A-Za-z0-9]{1,64}$")
SPOTIFY_TRANSPORT = {"play": "play", "pause": "pause", "next": "skip_next", "prev": "skip_prev"}
BT_ADDR = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")
BT_PAIR_MIN_S, BT_PAIR_MAX_S = 5, 600
BT_VOL_DEBOUNCE_S = 0.15        # Amber volume -> phone slider: coalesce encoder bursts
BT_VOL_ECHO_S = 2.0             # a phone volume within BT_VOL_ECHO_TOL of what we just pushed is its quantised echo
BT_VOL_ECHO_TOL = 5             # of 127: half a step of a 15-step phone (8.5 units) rounds our value by up to 4.2
BT_PAUSE_CHECK_S = 2.0          # after an AVRCP pause for another source: still streaming this much later = tell the user


def percent_to_db(percent: float, min_db: float, max_db: float) -> float:
    """Phone volume slider (0-100 %) -> dB: dB = min + (max - min) * (p/100)^0.5.
    Perceptual-ish: the lower half of the slider covers the quiet 20 dB, 50 % is about 3/4 of the way up
    the range in dB terms (-28 dB for -80..-6), 100 % is max_db (so the caps of the active output hold)."""
    x = max(0.0, min(100.0, float(percent))) / 100.0
    return min_db + (max_db - min_db) * x ** 0.5


def db_to_percent(db: float, min_db: float, max_db: float) -> float:
    """Inverse of percent_to_db."""
    if max_db <= min_db:
        return 0.0
    x = max(0.0, min(1.0, (float(db) - min_db) / (max_db - min_db)))
    return 100.0 * x * x


# settings that need install.sh (they are templated into PipeWire and the loopback PCMs): stored at once, never applied to CamillaDSP alone
INSTALL_KEYS = ("audio.sample_rate",)
DSP_KEYS = ("dsp.", "sub.", "output.", "vu.", "audio.", "room_correction.", "outputs.", "devices")


class CommandError(Exception):
    """A refused command. `key` is the English template with {name} placeholders and `params` its values (docs/ARCHITECTURE.md
    "Language"); str() is the filled English text. The reply carries both so the shell can translate the message."""

    def __init__(self, key: str, **params):
        super().__init__(re.sub(r"\{(\w+)\}", lambda m: str(params.get(m.group(1), m.group(0))), key) if params else key)
        self.key, self.params = key, {k: str(v) for k, v in params.items()}


SEND_TIMEOUT_S = 5.0            # a websocket client that cannot take a state message in this long is dropped (it reconnects)


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.grab = False


def _git_rev() -> str:
    try:
        out = subprocess.run(["git", "-C", str(paths.ROOT), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=2)
        return out.stdout.strip() or "dev"
    except Exception:
        return "dev"


class Controller:
    def __init__(self, camilla, mpd, *, clock: Callable[[], float] = time.monotonic, ramp_s: float = 0.45,
                 throttle_s: float = 0.1, dsp_min_interval_s: float = 0.1, state_delay_s: float = 1.0,
                 persist_delay_s: float = 1.0, poweroff_step_timeout_s: float = POWEROFF_STEP_TIMEOUT_S,
                 poweroff: Callable[[], Any] | None = None, version: str | None = None, desktop: Any = None,
                 spotify: Any = None, spotify_web: SpotifyWeb | None = None,
                 engine_probe: Callable[[], dict] | None = None, reboot: Callable[[], Any] | None = None,
                 restart: Callable[[], Any] | None = None, youtube: Any = None,
                 chain_rate: Callable[[], int | None] | None = None):
        self.camilla, self.mpd = camilla, mpd
        # the rate the audio chain is INSTALLED for (PipeWire's clock, the loopback cables): audio.sample_rate only takes effect through install.sh
        self._chain_rate_fn = chain_rate or (lambda: None)
        self._chain_rate_val = self._chain_rate_fn()          # re-read after an install (refresh_chain_rate): install.sh may not restart this backend
        self._volume_lock = asyncio.Lock()
        self.spotify_web = spotify_web or SpotifyWeb()      # Web API sign-in + browse data (not playback)
        self.spotify_web.on_change = self._spotify_account_changed
        self.spotify_web.on_transfer = self._on_spotify_transfer
        self.spotify_web.local_activity = lambda: self.context_played
        self.login_close_delay_s = 1.5
        self._mpd_up, self._nas_kick = False, None
        self.nas = nas_mod.NasManager(mpd)                  # SMB / NFS / DLNA servers (backend/nas.py)
        self.nas.on_change = self._nas_changed
        self._nas_provider = NasProvider(self.nas, mpd)
        self._nas_player = NasPlayer(mpd, self.nas, self._nas_provider)
        self._nas_sig: tuple | None = None
        self.desktop = desktop or MockDesktop()
        self.youtube = youtube or youtube_mod.YoutubeService(lambda: self.cfg, on_change=self._youtube_changed, desktop=self.desktop)
        self.youtube.on_change = self._youtube_changed
        self.youtube.on_home, self.youtube.on_stop, self.youtube.on_gone = self.app_home, self.youtube.stop, self._youtube_window_gone
        self.browse = BrowseHub({"spotify": SpotifyProvider(self.spotify_web, FavouritesStore()), "nas": self._nas_provider,
                                 "youtube": youtube_mod.YoutubeProvider(self.youtube)})
        self._standby_cleared = bool(state_store.load()["standby"])           # (also true at boot in saved standby) standby dropped the paused Spotify track/queue; ends when Soloist plays again
        self.spotify = spotify                  # SoloistClient (or None: no Spotify)
        if spotify is not None:
            spotify.on_now, spotify.on_volume = self._on_spotify, self._on_spotify_volume
            spotify.on_queue = self._on_spotify_queue
        self.queues = QueueHub({"spotify": SpotifyQueue(spotify, self.spotify_web, self._queue_jump), "nas": NasQueue(mpd, self.nas),
                                 "youtube": youtube_mod.YoutubeQueue(self.youtube)})
        self._queue_handle: asyncio.TimerHandle | None = None
        self._queue_sources: set[str] = set()
        self.queue_delay_s = 0.15
        self.jump_wait_s = 3.0                    # JUMP HERE: how long the output stays ducked waiting for the target track to start
        self._yt_sig: tuple | None = None
        self._queue_rev = 0                       # stamped on every queue payload when its computation starts (the shell drops older ones)
        self._display_fails, self._display_retry_at = 0, 0.0      # failed sway calls in a row / earliest next try (backoff 1, 2, 4 ... 30 s)
        self._display_on: bool | None = None    # sway output power as last applied; None = unknown (a restart may find them off), the first apply always calls sway
        self._engine_probe = engine_probe or engine_mod.read_engine       # blocking (files, `soloist --version`): run in a thread
        self.engine_info: dict = {"installed": False, "version": None, "build_date": None, "expires": None, "checked": None,
                                  "check_ok": None, "restart_pending": False}
        self.engine_interval_s = ENGINE_POLL_S
        self.inputs: Any = None
        self.devices: Any = None                 # hardware.DeviceWatcher (or None: no hot-plug detection)
        self._cards: list = []                   # the cards of its last scan
        self.bridges: Any = None                 # bridges.BridgeManager (None: no bridges)
        self._active: set[str] = set()           # extra devices whose output block the main config renders (see _compute_active)
        self._devices_seen = False               # the first scan only fills the registry, it does not notify
        self.clock = clock
        self.ramp_s, self.throttle_s, self.dsp_min_interval_s = ramp_s, throttle_s, dsp_min_interval_s
        self.persist_delay_s, self.poweroff_step_timeout_s = persist_delay_s, poweroff_step_timeout_s
        self._sysstats: sysstats_mod.SysStats | None = None
        self._poweroff = poweroff or self._systemctl_poweroff
        self._reboot = reboot or self._systemctl_reboot
        self._restart = restart or self._signal_restart
        self.restart_delay_s = 0.5                # the reply goes out before the backend stops
        self.updates: Any = None                  # updates.UpdateService (set by build(), or None: no updates)
        self.version = version or _git_rev()
        # settings live in memory; settings.json and the generated YAML are written debounced (flush_settings)
        self._defaults, self._schema = settings.load_defaults(), settings.load_schema()
        self._user = settings.load_user()
        self.cfg = settings.deep_merge(self._defaults, self._user)
        self._restart_keys = settings.restart_keys(self._schema)
        self._running_vals = settings.restart_values(self.cfg, self._restart_keys)           # restart-level settings as this process started with them (a backend restart is what applies them)
        saved = state_store.load()
        self.volume = VolumeModel(lambda: self.cfg, speakers_db=None, headphones_db=saved["headphones_db"])
        self.idle = IdleMachine(self._idle_cfg(), clock)
        self._shell_seen = False
        self.idle.standby = bool(saved["standby"])
        if self.idle.standby:
            self.idle.power = "off"
        # UX2-38: a boot always starts with no source selected (whatever was saved); the user picks one, or playback starting selects it
        self.now = empty_now(None)
        self.recent_queries: list[str] = [q for q in (saved.get("recent_queries") or []) if isinstance(q, str)][:RECENT_QUERIES]
        self.recent_yt: list[str] = [q for q in (saved.get("recent_searches_youtube") or []) if isinstance(q, str)][:RECENT_SEARCHES_YT]
        cp = saved.get("context_played")
        self.context_played: dict[str, float] = {u: float(t) for u, t in cp.items() if isinstance(u, str) and isinstance(t, (int, float))} if isinstance(cp, dict) else {}
        self.bluetooth: Any = None               # BluetoothService / MockBluetooth (set by build(), or None: Bluetooth off)
        self.usb: Any = usbin_mod.UsbIn(lambda: self.cfg, lambda: self._cards, self._usb_changed, rc_busy=self._rc_has_card,
                                             source=lambda: self.now["source"], playing=self.is_playing, trigger=self._usb_auto)
        self.roomcorr: Any = None                # roomcorr.RoomCorrection (set by build(); None: the rc.* commands say not available)
        self._rc_flat = False                    # the wizard is measuring: render without EQ and without correction (never persisted)
        self._rc_override: dict | None = None    # wizard preview: {"room": filters} | {"off": True}
        self.network: Any = None                 # NetworkService (set by build(); None: the net.* commands say not available)
        self.bt_pause_check_s = BT_PAUSE_CHECK_S
        self._bt_playing = False                 # last seen snapshot["playing"] (the edge false -> true is "a phone started playing")
        self._bt_lock = asyncio.Lock()
        self._bt_confirm_seen: Optional[str] = None  # passkey of the pairing prompt last seen (a new one wakes the screen)
        self._bt_vol_path: Any = None            # the volume transport last seen (a new one gets Amber's volume pushed)
        self._bt_vol_want: Optional[float] = None  # dB waiting to be written to the phone (debounced)
        self._bt_vol_task: Optional[asyncio.Task] = None
        self._bt_vol_pushed: tuple[int, float] = (-1, -1e9)    # (value, time) of the last push to the phone
        self._bt_phone_vol: Optional[int] = None  # latest phone-side value waiting to be applied
        self._bt_phone_task: Optional[asyncio.Task] = None
        self._bt_skip_push = False               # the volume change in progress came from the phone: do not push it back
        self._mpd_playing = False
        self._mpd_quiet_until = 0.0
        self.clients: set[Client] = set()
        self.writer = state_store.StateWriter(state_delay_s)
        self.dsp_state = "offline"
        self.clipped_total: int | None = None
        self._clip_until = 0.0
        self.sleep_minutes = 0                  # sleep timer: the length that was set (0 = off) and when it runs out (self.clock)
        self.sleep_until = 0.0
        self.wall: Callable[[], float] = time.time
        self.clip_count = 0                     # clipped samples since backend start or the last dsp.clip_reset
        self.clip_last_at: float | None = None  # epoch s of the last poll that saw new clipped samples
        self.dsp_stats = {"sent": 0, "skipped": 0, "restarts": 0, "ducks": 0, "last_ms": None}
        self._dip_pending = False               # the next config change is a topology change (bypass, output mode, preset)
        self._audio_until = 0.0
        self._applied: dict | None = None
        self._rejected: dict | None = None      # last config CamillaDSP refused (reported once)
        self._dsp_lock = asyncio.Lock()
        self._last_dsp = -1e9
        self._settings_dirty = False
        self._persist_handle: asyncio.TimerHandle | None = None
        self._persist_lock = asyncio.Lock()
        self._last_snapshot: dict | None = None
        self._levels_lock = asyncio.Lock()
        self._dirty = False
        self._flush_handle: asyncio.TimerHandle | None = None
        self._last_send = -1e9
        self._dsp_handle: asyncio.TimerHandle | None = None
        self._tasks: list[asyncio.Task] = []
        self._bg: set[asyncio.Task] = set()
        self.queue_feed = QueueFeeder(self._queue_one, self.notice, self._spawn_task, clock=self.clock)   # multi-track adds, in the background

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        try:
            await asyncio.to_thread(camilla_gen.write_all, self.chain_cfg(), set(self._active))
        except OSError as e:
            log.error("could not write generated CamillaDSP configs: %s", e)
        if self.devices is not None and self.bridges is not None:
            try:                                   # know the cards before the first config, so extras are not rendered, dropped and rendered again
                self._cards = await asyncio.to_thread(self.devices.scan_now)
            except Exception:
                log.exception("initial device scan failed")
        if self.roomcorr is not None:
            try:                                   # the capture devices are known before the wizard is opened
                await self.roomcorr.refresh_devices()
            except Exception:
                log.exception("initial capture device scan failed")
        await self.apply_dsp(force=True)
        self.idle.restart_timers()                      # UX2-42: the idle clocks start now, at boot
        self._tasks = [asyncio.create_task(self._camilla_loop()), asyncio.create_task(self._mpd_loop()),
                       asyncio.create_task(self._tick_loop())]
        if self.inputs is not None:
            self._tasks.append(asyncio.create_task(self.inputs.run()))
        if self.devices is not None:
            self.devices.on_change = self.on_devices
            self._tasks.append(asyncio.create_task(self.devices.run()))
        if self.bridges is not None:
            self.bridges.on_change = self.changed
            self._tasks.append(asyncio.create_task(self._forever("bridges", self.bridges.poll, bridges_mod.POLL_S)))
        self._tasks.append(asyncio.create_task(self._forever("nas", self.nas.poll, nas_mod.POLL_S)))
        if self.bluetooth is not None:
            self._tasks.append(asyncio.create_task(self._bluetooth_start()))
        if self.updates is not None:
            self.updates.on_change = self._updates_changed
            self._tasks.append(asyncio.create_task(self.updates.run()))
        if self.network is not None:
            self.network.on_change = self.changed
            self._tasks.append(asyncio.create_task(self._forever("network", self.network.poll, network_mod.POLL_S)))
        if self.spotify is not None:
            self._tasks.append(asyncio.create_task(self.spotify.run()))
            self._tasks.append(asyncio.create_task(self._forever("engine", self._engine_step, self.engine_interval_s)))

    STOP_STEP_S = 3.0                       # one shutdown step may take this long; a backend that cannot stop leaves the panel without one

    async def _stop_step(self, name: str, coro) -> None:
        """One shutdown step, bounded: a hang or a failure is logged and the next step runs (the panel is without a backend meanwhile)."""
        t0 = time.monotonic()
        try:
            await asyncio.wait_for(coro, self.STOP_STEP_S)
        except asyncio.TimeoutError:
            log.warning("stop: %s did not finish in %.0f s, going on", name, self.STOP_STEP_S)
        except Exception:
            log.exception("stop: %s failed", name)
        if time.monotonic() - t0 > 1.0:
            log.info("stop: %s took %.1f s", name, time.monotonic() - t0)

    async def _display_on_at_stop(self) -> None:
        if await self._desktop("display", True):
            self._display_on = True

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await self._stop_step("tasks", asyncio.gather(*self._tasks, return_exceptions=True))
        if self._display_on is not True:                                            # never leave the panel dark behind a stopped backend
            await self._stop_step("display on", self._display_on_at_stop())
        if self.updates is not None:
            await self._stop_step("updates", self.updates.stop())
        await self._stop_step("usb input", self.usb.close())
        if self.roomcorr is not None:
            await self._stop_step("room correction", self.roomcorr.stop())
        await self._stop_step("youtube", self.youtube.close())
        if self.bluetooth is not None:
            await self._stop_step("bluetooth", self.bluetooth.stop())
        await self._stop_step("save settings", self.flush_settings())
        await self._stop_step("save state", self.writer.flush(self._persisted()))
        await self._stop_step("camilla", self.camilla.close())
        # the bridge units are left running on purpose: a backend restart must not interrupt the extra outputs
        await self._stop_step("mpd", self.mpd.close())
        if self.spotify is not None:
            await self._stop_step("spotify", self.spotify.close())
        await self._stop_step("spotify web", self.spotify_web.close())

    async def _bluetooth_start(self) -> None:
        try:
            await self.bluetooth.start()          # waits up to 10 s for the first BlueZ attempt: not on the startup path
        except Exception:
            log.exception("bluetooth start failed")
        await self._on_bluetooth()

    async def _engine_step(self) -> None:
        info = await asyncio.to_thread(self._engine_probe)
        if info != self.engine_info:
            self.engine_info = info
            self.changed()

    def _spotify_account_changed(self) -> None:
        try:
            self.changed()
        except RuntimeError:                      # no running loop (sync callers in tests)
            pass

    # ------------------------------------------------------------ queues (backend/queue.py)
    async def _on_spotify_queue(self) -> None:
        self.queue_changed("spotify")

    def queue_changed(self, source: str) -> None:
        """A source's queue (or its current track) changed: send {"type":"queue","data":...} to the clients, coalesced to 0.15 s."""
        self._queue_sources.add(source)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._queue_handle is None:
            self._queue_handle = loop.call_later(self.queue_delay_s, lambda: self._spawn(self._send_queues()))

    async def _send_queues(self) -> None:
        self._queue_handle = None
        sources, self._queue_sources = self._queue_sources, set()
        for src in sorted(sources):
            if not self.clients:
                return
            try:
                payload = await self._queue_payload(src)
            except Exception:
                log.exception("queue %s failed", src)
                continue
            await self._send_all({"type": "queue", "data": payload})

    async def _queue_payload(self, source: str) -> dict:
        """The queue of `source` with `rev`: taken before the (possibly slow, Web API) lookup, so a `queue.get` reply that overtakes a
        newer broadcast on the socket is recognisably older and the shell keeps the newer one."""
        self._queue_rev += 1
        rev = self._queue_rev
        if source == "spotify" and self._standby_cleared:        # cleared by standby: Soloist's paused queue stays hidden
            return {**make_queue("spotify", None, [], [], SpotifyQueue.capabilities), "rev": rev}
        return {**await self.queues.get(source), "rev": rev}

    async def _queue_cmd(self, cmd: str, a: dict) -> Any:
        source = a.get("source") or self.now["source"]
        action = cmd.split(".", 1)[1]
        try:
            if action == "get":
                return await self._queue_payload(source)
            await self.activity()
            await self.queues.act(source, action, a)
        except QueueError as e:
            raise CommandError(str(e)) from e
        self.queue_changed(source)
        return None

    async def _queue_jump(self, skips: int, target_uri: str | None = None) -> None:
        """JUMP HERE: Soloist has no "play entry N", so skip `skips` tracks ahead (entry index + 1). The Web API is not involved.
        The main output is ducked meanwhile (the tracks skipped over start for a moment) and restored, following the user's mute /
        standby, once `target_uri` is the playing track or after `jump_wait_s`."""
        self._need_soloist()
        if not self._spotify_here():
            raise CommandError("SPOTIFY IS PLAYING ON ANOTHER DEVICE: PLAY SOMETHING HERE FIRST")
        self.queue_feed.cancel()                  # a jump supersedes tracks still waiting to be added
        await self._select_source("spotify")
        await self._duck(True)
        try:
            sent = await self.spotify.skip_next_n(skips)
            if sent < skips:
                if sent == 0:
                    raise CommandError("Spotify (Soloist) is not connected")
                raise CommandError("JUMP STOPPED HALFWAY: SPOTIFY LOST CONTACT")
            end = self.clock() + self.jump_wait_s
            while target_uri and (getattr(self.spotify, "now", None) or {}).get("uri") != target_uri and self.clock() < end:
                await asyncio.sleep(0.05)
        finally:
            await self._duck(False)

    def _spawn(self, coro) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg_done)

    def _bg_done(self, t: asyncio.Task) -> None:
        self._bg.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.error("background task failed", exc_info=t.exception())

    # ------------------------------------------------------------ snapshot / broadcast
    def _idle_cfg(self) -> IdleConfig:
        d = self.cfg["display"]
        return IdleConfig(d["dim_after_min"], d["off_after_min"], d["standby_after_min"])

    def snapshot(self) -> dict:
        v, cfg = self.volume, self.cfg
        mode = cfg["output"]["mode"]
        return {
            "version": self.version,
            "now": dict(self.now),
            "volume": {"db": v.db, "min_db": v.min_db(), "max_db": v.max_db(), "muted": v.muted, "output": v.output},
            "output": {"mode": mode, "headphones": v.headphones, "label": camilla_gen.output_label(mode)},
            "dsp": {"bypass": cfg["dsp"]["bypass"], "preset": cfg["dsp"]["preset"],
                    "clipped": self.clock() < self._clip_until, "headroom_db": camilla_gen.headroom_db(self.chain_cfg()),
                    "clip": {"count": self.clip_count, "last_at": self.clip_last_at},
                    "user_presets": self.user_presets(),
                    "state": "idle" if self.idle.standby and self.dsp_state == "running" else self.dsp_state},
            "audio": {"running": self.audio_running()},
            "display": {"power": self.idle.power},
            "sleep": {"minutes": self.sleep_minutes, "remaining_s": max(0, int(self.sleep_until - self.clock() + 0.999)) if self.sleep_minutes else 0},
            "standby": self.idle.standby,
            "services": {"camilladsp": bool(self.camilla.connected), "mpd": bool(self.mpd.connected), "bluetooth": self._bt_state()["available"],
                         "spotify": bool(getattr(self.spotify, "connected", False)),
                         "spotify_paired": None if getattr(self.spotify, "recovering", False) else getattr(self.spotify, "logged_in", None),
                         "spotify_connecting": bool(getattr(self.spotify, "recovering", False))},      # Soloist's auth_state; None = unknown
            "spotify": {"signed_in": self.spotify_web.signed_in, "display_name": self.spotify_web.display_name,
                        "needs_reauth": self.spotify_web.needs_reauth,
                        "auth": getattr(self.spotify_web, "auth_state", "ok" if self.spotify_web.signed_in else "signed_out"),
                        "online": getattr(self.spotify_web, "online", None),
                        "engine": {**engine_mod.with_days_left(self.engine_info), "enabled": self.spotify is not None}},
            "bluetooth": self._bt_state(),
            "nas": self.nas.state(),
            "youtube": self.youtube.state(),
            "usb": self.usb.state(),
            "update": self.updates.state() if self.updates is not None else updates_mod.empty_state(),
            "network": self.network.snapshot() if self.network is not None else network_mod.empty_state(False),
            "roomcorr": self.roomcorr.state() if self.roomcorr is not None else rc_mod.empty_state(),
            "devices": self.devices_state(),
            "hardware": {"dac_present": bool(cfg["hardware"]["dac_present"]),
                         "encoder": bool(getattr(self.inputs, "encoder", False)),
                         "headphone_detect": bool(getattr(self.inputs, "headphone_detect", False))},
        }

    def devices_state(self) -> list[dict]:
        """The `devices` part of the snapshot: the registry (connected or not) plus every card that is present but not
        registered (HDMI, the DAC8x's platform card, ...). Values of a present card come from its last scan, the rest from
        the registry. `outputs` = the logical outputs routed to the device."""
        cards = {c.id: c for c in self._cards}
        routed: dict[str, list[str]] = {}
        o = self.cfg["outputs"]
        for name in (*settings.FIXED_OUTPUTS, *sorted(o["extra"])):
            out = o[name] if name in settings.FIXED_OUTPUTS else o["extra"][name]
            routed.setdefault(out["device"], []).append(name)
        out_list = []
        for did, d in self.cfg["devices"].items():
            c = cards.get(did)
            out_list.append({"id": did, "name": (c.name if c and d["role"] != "primary" else d["name"]), "card_id": c.card_id if c and d["role"] != "primary" else d["card_id"],
                             "channels": (c.channels if c and c.channels and d["role"] != "primary" else d["channels"]),
                             "rates": list(c.rates) if c and c.rates else list(d["rates"]),
                             "formats": list(c.formats) if c and c.formats else list(d["formats"]),
                             "connected": c is not None, "role": d["role"], "kind": d.get("kind") or (c.kind if c else "platform" if did.startswith("alsa:") else "usb"),
                             "capture": bool(c and c.capture), "outputs": routed.get(did, []), "bridge": self._bridge_status(did)})
        for did, c in cards.items():
            if did not in self.cfg["devices"]:
                out_list.append({"id": did, "name": c.name, "card_id": c.card_id, "channels": c.channels, "rates": list(c.rates),
                                 "formats": list(c.formats), "connected": True, "role": None, "kind": c.kind, "capture": c.capture,
                                 "outputs": routed.get(did, []), "bridge": self._bridge_status(did)})
        return out_list

    def _bridge_status(self, device: str) -> dict | None:
        return self.bridges.status(device) if self.bridges is not None else None

    async def on_devices(self, cards: list, added: list, removed: list) -> None:
        """DeviceWatcher callback. Registers new USB cards as unassigned extras, stamps last_seen, notifies when a device
        that carries outputs (or the primary) goes away. Never touches outputs, the primary entry's card or channels,
        or the running DSP chain: a missing extra only shows up as connected=false (its bridge is the later step)."""
        self._cards = list(cards)
        await self.usb.card_removed({c.id for c in removed})       # hot-unplug of the USB input card: stop cleanly, NOW says why
        self.usb.sync_monitor()
        first = not self._devices_seen
        self._devices_seen = True
        reg = copy.deepcopy(self.cfg["devices"])
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.wall()))
        used = {o["device"] for o in (self.cfg["outputs"][n] for n in settings.FIXED_OUTPUTS)} | {o["device"] for o in self.cfg["outputs"]["extra"].values()}
        for c in cards:
            d = reg.get(c.id)
            if d is None:
                if c.kind == "usb":
                    reg[c.id] = {"name": c.name, "card_id": c.card_id, "channels": c.channels or 2, "rates": list(c.rates),
                                 "formats": list(c.formats), "role": "extra", "last_seen": stamp, "kind": "usb"}
                continue
            if d["role"] != "primary":
                live = {"name": c.name, "card_id": c.card_id, "channels": c.channels or d["channels"],
                        "rates": list(c.rates) or d["rates"], "formats": list(c.formats) or d["formats"]}
                d.update(live)
            if first or c in added:
                d["last_seen"] = stamp
        for c in removed:
            if c.id in reg:
                reg[c.id]["last_seen"] = stamp
                if c.id in used or reg[c.id]["role"] == "primary":
                    name = reg[c.id]["name"].upper()
                    self.notice(f"{name} DISCONNECTED", "{name} DISCONNECTED", name=name)
        if not first:
            for c in added:
                if c.id in used:
                    name = reg.get(c.id, {}).get("name", c.name).upper()
                    self.notice(f"{name} CONNECTED", "{name} CONNECTED", name=name)
        if reg != self.cfg["devices"]:
            try:
                settings.stage_value(self._user, "devices", reg, origin="cli")
            except settings.SettingsError as e:
                log.error("device registry not updated: %s", e)
            else:
                await self.after_setting("devices")
                return
        if self.bridges is not None:
            await self.apply_dsp()                    # cards came or went: bridges start/stop, the main config follows when it must
        self.changed()

    def _bt_state(self) -> dict:
        """The `bluetooth` part of the state snapshot (the AVRCP player goes to `now`, not here)."""
        if self.bluetooth is None:
            return {"available": False, "pairing": {"active": False, "until": None}, "confirm": None, "devices": [], "connected": False, "playing": False}
        s = self.bluetooth.snapshot()
        c = s.get("confirm")
        return {"available": bool(s["available"]), "pairing": {"active": bool(s["pairing"]["active"]), "until": s["pairing"]["until"]},
                "confirm": {"addr": c["addr"], "name": c["name"], "passkey": c["passkey"], "until": c["until"]} if c else None,
                "devices": [dict(d) for d in s["devices"]], "connected": bool(s["connected"]), "playing": bool(s["playing"])}

    def settings_payload(self) -> dict:
        return {"schema": self._schema, "values": self.cfg}

    def changed(self) -> None:
        """State changed: send a snapshot to clients, at most every `throttle_s`."""
        self._dirty = True
        if self._flush_handle is None:
            loop = asyncio.get_running_loop()
            wait = max(0.0, self._last_send + self.throttle_s - loop.time())
            self._flush_handle = loop.call_later(wait, self._flush)

    def _flush(self) -> None:
        self._flush_handle = None
        if self._dirty:
            self._dirty = False
            snap = self.snapshot()
            if snap == self._last_snapshot:          # polls call changed() every second; send only real changes
                return
            self._last_snapshot = snap
            self._last_send = asyncio.get_running_loop().time()
            self._spawn(self._send_all({"type": "state", "data": snap}))

    async def _send_all(self, msg: dict) -> None:
        text = json.dumps(msg)

        async def one(c: Client) -> None:
            try:
                await asyncio.wait_for(c.ws.send_str(text), SEND_TIMEOUT_S)
            except Exception as e:             # closed, or too slow to take a message (a stalled peer): drop it, the others must not wait
                self.clients.discard(c)
                close = getattr(c.ws, "close", None)
                if close is not None and isinstance(e, asyncio.TimeoutError):
                    self._spawn(close())           # a stalled peer: close its socket so the shell reconnects with a fresh snapshot
        await asyncio.gather(*(one(c) for c in list(self.clients)))

    def event(self, name: str, data: dict | None = None) -> None:
        self._spawn(self._send_all({"type": "event", "name": name, "data": data or {}}))

    def notice(self, text: str, key: str | None = None, **params: str) -> None:
        """A short global message for the top bar's status area (the shell shows it for a few seconds). Errors that belong to a
        screen travel in state or in a command reply instead. `text` is the English message; a message with a variable part also
        sends `key` (the English template with {name} placeholders) and `params`, which the shell translates (docs/ARCHITECTURE.md
        "Language"); without them the shell translates `text` by matching it against its table."""
        data: dict = {"text": text}
        if key:
            data.update(key=key, params=params)
        self.event("notice", data)

    def _persisted(self) -> dict:
        return {"speakers_db": self.volume.speakers_db, "headphones_db": self.volume.headphones_db,
                "source": self.now["source"], "standby": self.idle.standby,
                "recent_queries": self.recent_queries, "recent_searches_youtube": self.recent_yt, "context_played": self.context_played}

    def save_state(self, now: bool = False) -> None:
        if now:
            self._spawn(self.writer.flush(self._persisted()))
        else:
            self.writer.request(self._persisted())

    # ------------------------------------------------------------ DSP / levels
    async def apply_dsp(self, force: bool = False) -> None:
        """Render the active config and send it to CamillaDSP if it differs from the last one WE sent (never compared
        with config.active(): that is normalised and never equal). A config CamillaDSP rejects is reported once and the
        previous one keeps running (no reconnect).

        Three paths (docs/ARCHITECTURE.md, "DSP apply strategy"):
          * nothing changed: skipped, nothing is sent;
          * in place (identical `devices:`, the normal case: EQ, balance, bypass, crossover, mode): one set_config,
            CamillaDSP rebuilds the pipeline in 5-30 ms without touching the devices; for a topology change
            (bypass, output mode, preset) while audio plays the main output is first muted with its 150 ms ramp and
            unmuted after the rebuild, so the filter state reset does not click;
          * device level (rate, device, chunksize, volume limit...: ~1 s of restart): muted first, levels re-asserted after."""
        async with self._dsp_lock:
            was_active, self._active = self._active, self._compute_active()
            rcfg, room = self._rc_render_args()
            rendered = camilla_gen.render(rcfg, rcfg["output"]["mode"], active=self._active, room=room)
            old, reloaded, mode = self._applied, False, "inplace"
            dip = self._dip_pending
            if not force and rendered == old:
                self.dsp_stats["skipped"] += 1
                self._dip_pending = False
                await self._sync_bridges()
                self.changed()
                return
            self._dip_pending = False
            restart = old is not None and rendered["devices"] != old["devices"]
            v = self.volume
            audible = self.clock() < self._audio_until and not (v.muted or self.idle.standby)
            duck = self.camilla.connected and (restart or (dip and audible and old is not None))
            if restart:
                mode = "restart"
            if duck:
                await self._duck(True)
            if restart and was_active and not self._active:
                await self._sync_bridges()          # back to the direct output: the primary's bridge releases the card first
            if (restart or old is None) and self.bridges is not None:
                # a bridge still reading a leg at the old rate/format makes the main's playback open fail: let go of it first
                await self.bridges.release_changed(camilla_gen.bridge_plans(rcfg, self._active))
            t0 = time.perf_counter()
            ok = await self.camilla.set_config(rendered)
            ms = (time.perf_counter() - t0) * 1000
            if ok:
                self._applied, self._rejected, reloaded = rendered, None, True
                self.dsp_stats.update(sent=self.dsp_stats["sent"] + 1, last_ms=round(ms, 1))
                if restart:
                    self.dsp_stats["restarts"] += 1
                log.debug("set_config %s: %.1f ms%s", mode, ms, " (ducked)" if duck else "")
            elif self.camilla.connected and getattr(self.camilla, "config_error", None):
                if rendered != self._rejected:
                    self._rejected = rendered
                    log.error("CamillaDSP rejected the new config (%s); keeping the previous one",
                              self.camilla.config_error)
                    self.notice("DSP CONFIG REJECTED")
            if ok and (force or restart):
                await self._sync_bridges(restart=restart)  # the legs were reopened: every bridge restarts behind them, still muted
                why = await self.camilla.playback_error()
                if why:                                    # CamillaDSP stays stopped after a failed open: release the legs, load it again
                    log.warning("CamillaDSP could not open its playback (%s); retrying once with the bridges released", why)
                    if self.bridges is not None:
                        await self.bridges.stop_all()
                    ok = await self.camilla.set_config(rendered)
                    await self._sync_bridges(restart=True)
            if force or restart:
                await self.apply_levels()                  # after a (re)start every level is re-asserted, unmuting last
            else:
                if reloaded:
                    await self._set_vu_comp()              # in place: faders survive; only the VU compensation depends on the config
                if duck:
                    await self._duck(False)
            await self._sync_bridges()
        self.changed()

    def chain_cfg(self) -> dict:
        """The settings the audio chain runs on. Same as `cfg`, except audio.sample_rate is the rate the chain is installed for
        (PipeWire's clock and the loopback legs are templated by install.sh) while another rate is only requested: applying that
        rate to CamillaDSP alone half-applies it (the main's capture or playback open is refused: `snd_pcm_hw_params_set_rate:
        Invalid argument`) and leaves it stopped."""
        want, have = self.cfg["audio"]["sample_rate"], self._chain_rate_val
        if have is None or have == want:
            return self.cfg
        cfg = copy.deepcopy(self.cfg)
        cfg["audio"]["sample_rate"] = have
        return cfg

    def refresh_chain_rate(self) -> bool:
        """Re-read the rate the chain is installed for (an install finished: the installer restarts PipeWire and CamillaDSP but not
        always this backend). A change re-renders the CamillaDSP config for it. True when it changed."""
        have = self._chain_rate_fn()
        if have is None or have == self._chain_rate_val:
            return False
        self._chain_rate_val = have
        self.schedule_dsp()
        return True

    def _updates_changed(self) -> None:
        """Update/install state changed: when no install is running any more, the running rate may have changed."""
        if self.updates is not None and self.updates.state().get("status") != "applying":
            self.refresh_chain_rate()
        self.changed()

    def audio_running(self) -> dict:
        """{key: value} of every setting that needs an apply (restart, reboot or install level) as it is RUNNING now: what this backend
        started with (a backend restart is what applies the restart level), the installed rate for the sample rate. The shell's apply
        sub-menu marks it; choosing a value changes nothing until APPLY."""
        out = copy.deepcopy(self._running_vals)
        out["audio.sample_rate"] = self._chain_rate_val if self._chain_rate_val is not None else self.cfg["audio"]["sample_rate"]
        return out

    def _rc_render_args(self) -> tuple[dict, dict | None]:
        """(cfg, room filters) for rendering: the real settings, or what the room-correction wizard asks for right now
        (measuring = flat chain; preview = unsaved filters; A/B off). Held in memory only."""
        ov = self._rc_override
        if not self._rc_flat and not ov:
            return self.chain_cfg(), None
        cfg = copy.deepcopy(self.chain_cfg())
        if self._rc_flat:
            cfg["dsp"]["bypass"] = True
            cfg["room_correction"]["enabled"] = False
            return cfg, None
        if ov.get("off"):
            cfg["room_correction"]["enabled"] = False
            return cfg, None
        cfg["room_correction"]["enabled"] = True
        return cfg, ov["room"]

    async def _rc_set_flat(self, on: bool) -> None:
        if on == self._rc_flat:
            return
        self._rc_flat, self._dip_pending = on, True
        await self.apply_dsp()

    async def _rc_set_override(self, ov: dict | None) -> None:
        if ov == self._rc_override:
            return
        self._rc_override, self._dip_pending = ov, True
        await self.apply_dsp()

    def _rc_blocker(self) -> str | None:
        if self.usb.active:
            return "A USB INPUT IS PLAYING: SELECT ANOTHER SOURCE FIRST"
        if self.idle.standby:
            return "STREAMER IS IN STANDBY"
        if not self.camilla.connected:
            return "DSP OFFLINE"
        if self.volume.headphones:
            return "UNPLUG THE HEADPHONES: CORRECTION IS FOR THE SPEAKERS"
        if self.volume.muted:
            return "UNMUTE FIRST"
        return None

    def _lan_ips(self) -> list[str]:
        """Usable IPv4 addresses of the connected interfaces (Ethernet first): where a phone on the LAN can reach the Pi."""
        n = self.network.snapshot() if self.network is not None else {}
        out = []
        for key in ("ethernet", "wifi"):
            x = n.get(key) or {}
            ip = x.get("ip")
            if ip and (x.get("connected") or x.get("state") == "connected") and not ip.startswith(("127.", "169.254.")):
                out.append(ip)
        return out

    def attach_roomcorr(self, audio: Any, **kw) -> rc_mod.RoomCorrection:
        host = rc_mod.Host(cfg=lambda: self.cfg, mode=lambda: self.cfg["output"]["mode"], blocker=self._rc_blocker, playing=self.is_playing,
                           set_flat=self._rc_set_flat, set_override=self._rc_set_override, set_setting=self.set_setting, changed=self._rc_changed, release_input=lambda: self.usb.release(),
                           lan_ips=self._lan_ips, mdns_name=rc_mod.default_mdns_name)
        self.roomcorr = rc_mod.RoomCorrection(host, audio, **kw)
        return self.roomcorr

    def _audible(self) -> bool:
        return self.clock() < self._audio_until and not (self.volume.muted or self.idle.standby)

    def _compute_active(self) -> set[str]:
        """Extra devices whose output block the main config renders: mapped to a CONNECTED card (and the master switch
        outputs.extra_enabled on). A card that vanishes keeps its block while audio is audible, so the main chain is not
        reopened mid-song: the bridge just stops and the leg has no reader; the block goes at the next idle moment."""
        if self.bridges is None or not self.cfg["outputs"]["extra_enabled"]:
            return set()
        mapped = set(camilla_gen.extra_devices(self.cfg))
        present = {c.id for c in self._cards}
        active = mapped & present
        if self._audible():
            active |= (self._active & mapped)
        return active

    async def _sync_bridges(self, restart: bool = False) -> None:
        """Bring the bridge units in line with the mapped outputs and the connected cards (`restart`: the main instance reopened
        its loopback legs, so the bridges reading them start again). While extras run the primary has a bridge too: it counts as
        present, its card being the main output (the DAC, or the HDMI test output)."""
        if self.bridges is None:
            return
        plans = camilla_gen.bridge_plans(self.chain_cfg(), self._active)
        present = {c.id for c in self._cards} | {p.device for p in plans if p.role == "primary"}
        await self.bridges.sync(plans, present, set(camilla_gen.extra_devices(self.cfg)), restart=restart)

    async def _duck(self, down: bool) -> None:
        """Mute (down) / restore (up) the main fader around a config change. Only the MUTE flag is used, never the
        volume, so the user's volume (and a volume change made meanwhile) is untouched; the restore follows the
        user's current mute/standby state. The wait is the fader ramp (devices.volume_ramp_time 150 ms) plus margin."""
        async with self._levels_lock:
            if down:
                self.dsp_stats["ducks"] += 1
                await self.camilla.set_main_mute(True)
                await asyncio.sleep(self.ramp_s * 0.4)
            else:
                await asyncio.sleep(self.ramp_s * 0.1)    # let the rebuilt pipeline start before the ramp up
                await self.camilla.set_main_mute(self.volume.muted or self.idle.standby)

    def _write_generated(self) -> None:
        try:
            camilla_gen.write_all(self.chain_cfg(), set(self._active))
        except OSError as e:
            log.error("could not write generated configs: %s", e)

    def schedule_dsp(self) -> None:
        """Reload CamillaDSP soon, at most every `dsp_min_interval_s`; changes in between coalesce (latest wins)."""
        if self._dsp_handle is None:
            loop = asyncio.get_running_loop()
            wait = max(0.0, self._last_dsp + self.dsp_min_interval_s - loop.time())
            self._dsp_handle = loop.call_later(wait, lambda: self._spawn(self._dsp_now()))

    async def _dsp_now(self) -> None:
        self._dsp_handle = None
        self._last_dsp = asyncio.get_running_loop().time()
        await self.apply_dsp()

    # ---- debounced persistence of settings.json and the generated YAML (off the event loop)
    def _settings_changed(self) -> None:
        self._settings_dirty = True
        if self._persist_handle:
            self._persist_handle.cancel()
        self._persist_handle = asyncio.get_running_loop().call_later(
            self.persist_delay_s, lambda: self._spawn(self.flush_settings()))

    def _persist_blocking(self, user: dict, cfg: dict, active: set[str] | None = None) -> None:
        settings.write_user(user)
        camilla_gen.write_all(cfg, active)

    async def flush_settings(self) -> None:
        if self._persist_handle:
            self._persist_handle.cancel()
            self._persist_handle = None
        async with self._persist_lock:
            if not self._settings_dirty:
                return
            self._settings_dirty = False
            try:
                await asyncio.to_thread(self._persist_blocking, copy.deepcopy(self._user), self.chain_cfg(), set(self._active))
            except OSError as e:
                self._settings_dirty = True
                log.error("could not save settings: %s", e)

    async def apply_levels(self) -> None:
        """Push main volume, mute and the speaker/headphone gates for the current state."""
        v, standby = self.volume, self.idle.standby
        async with self._levels_lock:
            # CamillaDSP starts muted (unit flags): gates and volume first, unmute last
            await self.camilla.set_fader(AUX1, mute=v.headphones or standby)
            await self.camilla.set_fader(AUX2, mute=not v.headphones or standby)
            await self.camilla.set_main_volume(v.db)
            await self._set_vu_comp()
            await self.camilla.set_main_mute(v.muted or standby)

    async def _set_vu_comp(self) -> None:
        if self.cfg["vu"]["tap"] == "pre":
            await self.camilla.set_fader(AUX3, db=min(50.0, -self.volume.db))

    async def set_headphones(self, plugged: bool) -> None:
        v = self.volume
        if plugged == v.headphones:
            return
        old_db = v.db
        async with self._levels_lock:
            if plugged:
                v.on_headphones(True)
                await self.camilla.set_fader(AUX1, mute=True)             # speakers fade out
                if v.db > old_db:
                    await asyncio.sleep(self.ramp_s)                      # never get louder while still faded in
                await self.camilla.set_main_volume(v.db)
                await self._set_vu_comp()
                await self.camilla.set_fader(AUX2, mute=self.idle.standby)
            else:
                await self.camilla.set_fader(AUX2, mute=True)             # headphones fade out
                await asyncio.sleep(self.ramp_s)
                v.on_headphones(False)
                await self.camilla.set_main_volume(v.db)
                await self._set_vu_comp()
                await self.camilla.set_fader(AUX1, mute=self.idle.standby)
        self.notice("HEADPHONES" if plugged else "SPEAKERS")
        if self.bluetooth is not None:
            self.bt_volume_push()
        self.save_state()
        self.changed()

    async def set_volume(self, db: float, *, step: bool = False) -> float:
        async with self._volume_lock:          # overlapping commands must not write the DSP out of order
            return await self._set_volume(db, step=step)

    async def _set_volume(self, db: float, *, step: bool) -> float:
        v = self.volume
        new = v.step(db) if step else v.set_db(db)
        if v.muted:
            v.set_muted(False)
            await self.camilla.set_main_mute(self.idle.standby)
        await self.camilla.set_main_volume(new)
        await self._set_vu_comp()
        self.event("volume", {"db": new, "muted": v.muted, "output": v.output})
        self.save_state()
        self.changed()
        if self.bluetooth is not None:
            self.bt_volume_push()
        return new

    # ------------------------------------------------------------ idle / standby
    async def dispatch_idle(self, events: list[str]) -> None:
        if events:
            log.info("idle events %s (power=%s standby=%s)", events, self.idle.power, self.idle.standby)
        for e in events:
            if e in ("wake", "sleep", "dim", "undim"):
                self.event(e)
            elif e == "standby":
                await self._standby_clear()
                self.save_state(now=True)
                await self.apply_levels()
            elif e == "resume":
                await self.apply_levels()
        if events:
            await self._apply_display()
            self.changed()

    async def _standby_clear(self) -> None:
        """Soft standby starts after a stretch without playback, which includes a paused track: stop it so player and panel agree,
        clear NOW and the queue, so waking shows nothing playing. Best effort per source, never raises.
        Spotify: Soloist has no stop and no clear-queue command, so it is paused (a no-op when already paused) and Amber's mirror
        of its track, context and queue is dropped; Soloist keeps its own paused context/queue, hidden until something plays."""
        src = self.now["source"]
        try:
            if src == "spotify":
                sp = self.spotify
                if sp is not None and sp.connected and not await self._other_device_active():
                    await sp.send("pause")
                self._standby_cleared = True
                self.now = empty_spotify_now()
                self.queue_changed("spotify")
            elif src == "nas":
                self._mpd_quiet_until = self.clock() + 3.0
                await self.mpd.command("stop")
                await self.mpd.call("clear")
                self.now = empty_now("nas")
                self.queue_changed("nas")
            elif src == "youtube":
                await self.youtube.stop()
                self.now = empty_now("youtube")
                self.queue_changed("youtube")
            elif src == "bluetooth":
                await self._bluetooth_transport("pause")      # AVRCP has no stop; the phone's own queue is the phone's
                self.now = {**empty_now("bluetooth"), "device": self.now.get("device")}      # NOW cleared; a later AVRCP report may refill it
            elif src == "usb":
                await self._usb_stop()                    # default duck: the stop is behind its own mute ramp (standby's main mute comes later, in apply_levels)
        except Exception:
            log.exception("standby: could not stop and clear %s", src)
        # UX2-38: waking from standby shows no source selected (SRC highlights none, NOW reads `--`); the next play / select picks one. Every
        # branch above first cleaned up its own source (stop / clear, `empty_now(src)`); this last line then un-selects it. Not done at
        # wake: a source the user picks during the wake animation must stay.
        self.now = empty_now(None)

    def _display_wanted(self) -> bool:
        """True = outputs powered. The HDMI signal only goes off when the screen is off and display.blank_mode is `off`."""
        return not (self.idle.power == "off" and self.cfg["display"].get("blank_mode", "off") == "off")

    async def _apply_display(self, *, force: bool = False) -> None:
        """Bring sway's output power in line with the idle machine; only calls the desktop on a change. A failed call (sway not up
        yet at boot) is retried with a backoff of 1, 2, 4 ... 30 s, logged once, not every second; `force` (user activity) skips the wait."""
        want = self._display_wanted()
        if want == self._display_on:
            return
        if not force and self.clock() < self._display_retry_at:
            return
        try:
            ok = bool(await getattr(self.desktop, "display")(want))
            err = "" if ok else "did not succeed"
        except Exception as e:
            ok, err = False, str(e)
        if ok:
            if self._display_fails:
                log.info("desktop display %s ok again after %d failed tries", want, self._display_fails)
            self._display_on, self._display_fails, self._display_retry_at = want, 0, 0.0
            return
        self._display_fails += 1
        delay = min(30.0, 2.0 ** (self._display_fails - 1))
        self._display_retry_at = self.clock() + delay
        if self._display_fails == 1:
            log.warning("desktop display %s failed: %s (retrying with backoff, up to 30 s)", want, err)

    async def activity(self) -> None:
        await self.dispatch_idle(self.idle.activity())
        await self._apply_display(force=True)                 # a restart that found the outputs off: the first touch powers them on

    async def tick(self) -> None:
        await self.dispatch_idle(self.idle.tick())
        if self.sleep_minutes and self.clock() >= self.sleep_until:
            await self._sleep_expired()
        await self._apply_display()                 # also covers a start in saved soft standby, and a failed call
        await self._update_playing()
        if self.bridges is not None and self._compute_active() != self._active:      # a vanished card's block goes once audio is idle
            self.schedule_dsp()

    def set_sleep(self, minutes: int) -> dict:
        """sleep.set: 0 cancels; else playback stops after `minutes` (the panel offers 15, 30, 60, 90; any 1..480 is accepted)."""
        minutes = int(minutes)
        if not 0 <= minutes <= 480:
            raise CommandError("minutes must be 0..480")
        self.sleep_minutes, self.sleep_until = minutes, self.clock() + minutes * 60
        self.changed()
        return {"minutes": minutes}

    async def _sleep_expired(self) -> None:
        """The sleep timer ran out: pause (USB has no transport: mute) and tell the panel."""
        self.sleep_minutes, self.sleep_until = 0, 0.0
        try:
            if self.now["source"] == "usb":
                self.volume.set_muted(True)
                await self.camilla.set_main_mute(True)
            elif self.is_playing():
                await self.transport("pause")
        except Exception:
            log.exception("sleep timer: could not stop playback")
        self.notice("SLEEP TIMER: STOPPED")
        self.changed()

    def is_playing(self) -> bool:
        return bool(self.now["playing"]) or self.clock() < self._audio_until

    async def _update_playing(self) -> None:
        playing = self.is_playing()
        await self.dispatch_idle(self.idle.set_playing(playing))

    # ------------------------------------------------------------ background loops
    async def _forever(self, name: str, step, delay: float = 1.0) -> None:
        """Run `step` every `delay` s for ever. An exception is logged and retried with a growing backoff
        so one bad poll never silently ends a loop."""
        backoff = delay
        while True:
            try:
                await step()
                backoff = delay
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s loop failed; retrying in %.0f s", name, backoff)
                backoff = min(backoff * 2, LOOP_BACKOFF_MAX_S)
                await asyncio.sleep(backoff / 2)
                continue
            await asyncio.sleep(delay)

    async def _tick_loop(self) -> None:
        await asyncio.sleep(1)
        await self._forever("tick", self.tick)

    async def _mpd_loop(self) -> None:
        await self._forever("mpd", self._mpd_step)

    async def _nas_remount(self) -> None:
        try:
            await self.nas.poll()
        except Exception:
            log.exception("NAS re-mount after MPD came up failed")

    def _nas_changed(self) -> None:
        try:
            self.changed()
        except RuntimeError:                      # no running loop (sync callers in tests)
            pass

    async def _mpd_step(self) -> None:
        frag = await self.mpd.poll()
        up = bool(getattr(self.mpd, "connected", True))
        if up and not self._mpd_up and (self._nas_kick is None or self._nas_kick.done()):
            # MPD came (back) up: it forgets its mounts when it restarts, so re-mount the NAS servers now, not at the next 15 s poll
            self._nas_kick = asyncio.create_task(self._nas_remount())
        self._mpd_up = up
        if frag is not None:
            sig = getattr(self.mpd, "queue_sig", None)
            if sig != self._nas_sig:                 # the MPD queue (or its mode / current song) changed, also from an MPD app
                first, self._nas_sig = self._nas_sig is None, sig
                if not first and self.now["source"] == "nas":
                    self.queue_changed("nas")
            await self._on_mpd(frag)
        elif self.now["playing"] and self.now["source"] == "nas":
            self.now["playing"] = False
            self.changed()

    async def _on_mpd(self, frag: dict) -> None:
        was, self._mpd_playing = self._mpd_playing, bool(frag.get("playing"))
        if self.now["source"] in ("bluetooth", "usb", None) and frag.get("playing") and not was and self.clock() >= self._mpd_quiet_until:
            await self._select_source("nas")         # MPD was started (not just seen playing): last started wins, the phone is paused
        if self.now["source"] != "nas":
            return
        old = self.now
        moved = abs(frag["position"] - (old["position"] + (frag["updated_at"] - old["updated_at"]) * old["playing"])) > 2
        meaningful = {k: v for k, v in frag.items() if k not in ("position", "updated_at")}
        if moved or meaningful != {k: old[k] for k in meaningful}:
            self.now = {**old, **frag}
            self.changed()
        else:
            self.now = {**old, "position": frag["position"], "updated_at": frag["updated_at"]}
        await self._update_playing()

    async def _camilla_loop(self) -> None:
        await self._forever("camilla", self._camilla_step)

    async def _camilla_step(self) -> None:
        if await self.camilla.ensure_connected():
            await asyncio.to_thread(self._write_generated)
            await self.camilla.ensure_active_config(paths.GENERATED / "active.yml")
            await self.apply_dsp(force=True)
        await self.poll_camilla()

    async def poll_camilla(self) -> None:
        if not self.camilla.connected:
            if self.dsp_state != "offline":
                self.dsp_state = "offline"
                self.changed()
            return
        clipped = await self.camilla.clipped_samples()
        rms = await self.camilla.capture_rms_db()
        state = await self.camilla.state()
        now = self.clock()
        if clipped is not None:
            if self.clipped_total is not None:
                new = clipped - self.clipped_total if clipped >= self.clipped_total else clipped   # lower = CamillaDSP's counter restarted
                if new > 0:
                    self._clip_until = now + CLIP_HOLD_S
                    self.clip_count += new
                    self.clip_last_at = self.wall()
            self.clipped_total = clipped
        if rms is not None and rms > AUDIO_ACTIVE_DB:
            self._audio_until = now + AUDIO_HOLD_S
        if state != self.dsp_state:
            self.dsp_state = state
        self.changed()

    # ------------------------------------------------------------ inputs
    async def on_input(self, name: str, value: Any) -> None:
        if name == "headphones":
            await self.activity()
            await self.set_headphones(bool(value))
            return
        await self.activity()
        grabbed = any(c.grab for c in self.clients)
        if name == "encoder":
            if grabbed:
                self.event("encoder", {"delta": value})
            else:
                await self.set_volume(value, step=True)
        elif name == "push":
            if grabbed:
                self.event("encoder_push")
            else:
                await self.transport("toggle")
        elif name == "long":
            if grabbed:
                self.event("encoder_long")
                if not self.cfg["display"].get("encoder_nav", True):      # UX2-44: a plain remote: the shell turns the long push into standby, nothing else
                    return
            await self.app_home()

    # ------------------------------------------------------------ commands
    # ---- Spotify (Soloist)
    async def _select_source(self, source: str, device: str | None = None) -> None:
        """Switch source (`device`: the USB input to play, registry id). Leaving Spotify pauses Soloist (it keeps its own session and would keep playing)."""
        prev = self.now["source"]
        if prev != source:
            log.info("source %s -> %s", prev, source)          # UX2-38: the journal shows who (re)selects a source after standby / boot
        if prev == source:
            if source == "usb" and device and not (self.usb.active and self.usb.card is not None and self.usb.card.id == device):
                duck = self.camilla.connected              # another input of the USB entry: the stream is rebuilt on its card, in one duck
                if duck:
                    await self._duck(True)
                try:
                    await self._usb_stop(duck=False)
                    await self._usb_start(device, duck=False)
                finally:
                    if duck:
                        await self._duck(False)
                self.changed()
            return
        if prev == "spotify" and self.spotify is not None and self.now["playing"]:
            await self.spotify.send("pause")
        if prev == "bluetooth":
            await self._bt_leave()
        if prev == "youtube":
            await self.youtube.stop()
        if prev == "usb":
            await self._usb_stop()
        if source in ("bluetooth", "youtube", "usb") and prev == "nas" and self.now["playing"]:
            await self._pause_mpd()
        if source == "spotify":
            mine = self.spotify.now if self.spotify is not None and self._spotify_here() else {}
            self.now = {**empty_spotify_now(), **mine, "source": "spotify"}
        elif source == "bluetooth":
            self.now = self._bt_now()
        elif source == "youtube":
            self.now = {**empty_now("youtube"), **(self.youtube.now() or {}), "source": "youtube"}
        elif source == "usb":
            self.now = self._usb_now()
        else:
            self.now = empty_now(source) if source != "nas" or prev in ("spotify", "bluetooth") else {**self.now, "source": "nas"}
        self.save_state()
        if source == "usb":
            await self._usb_start(device)
        self.changed()
        self.queue_changed(source)
        self.usb.sync_monitor()

    # ---- USB inputs (backend/usb.py)
    async def _usb_start(self, device: str | None, duck: bool | None = None) -> None:
        """Start an input behind a mute ramp like every device change: the aloop sink xruns when a stream joins, which would click.
        Mute -> pw-loopback -> wait for the link (and the trim) -> back to the user's mute state."""
        own = duck is None                                 # False: the caller holds the duck (switching inputs)
        duck = self.camilla.connected if own else False
        if duck:
            await self._duck(True)
        try:
            await self.usb.start(device, wait_link=self.camilla.connected)
        except usbin_mod.UsbInError as e:                  # stays the source, NOW shows the reason (state.usb.error)
            log.warning("USB input did not start: %s", e)
        finally:
            if duck:
                await self._duck(False)
        self._usb_changed()

    async def _usb_stop(self, duck: bool | None = None) -> None:
        """Stop the input behind the same mute ramp (the stream leaving the sink is an xrun too); duck=False: the caller holds the duck."""
        duck = (self.camilla.connected and self.usb.active) if duck is None else duck
        if duck:
            await self._duck(True)
        try:
            await self.usb.stop()
        finally:
            if duck:
                await self._duck(False)

    def _usb_now(self) -> dict:
        """`now` for source usb: the card in use as the artist line (the level and the error come from state.usb)."""
        st = self.usb.state()
        return {**empty_now("usb"), "title": ("USB · " + st["name"]).upper() if st["name"] else "USB", "artist": "", "device": st["name"],
                "playing": st["state"] == "running"}

    def _usb_changed(self) -> None:
        """UsbIn's on-change (sync): keep `now` in step while a USB input is the source, push the new state."""
        if self.now["source"] == "usb":
            was = self.now["playing"]
            self.now = self._usb_now()
            if self.now["playing"] != was:
                try:
                    self._spawn(self._update_playing())
                except RuntimeError:
                    pass
        self.changed()

    async def _usb_auto(self, device: str) -> None:
        """Auto-switch: a signal appeared on this input while nothing else plays."""
        if self.now["source"] != "usb" and not self.is_playing():
            log.info("USB input %s: signal on the input, switching", device)
            await self._select_source("usb", device)

    async def _usb_cmd(self, cmd: str, a: dict) -> Any:
        """usb.play {device} | usb.set_input {device, trim_db?, auto_switch?}."""
        did = a.get("device")
        if not isinstance(did, str) or did not in {c["id"] for c in self.usb.state()["inputs"]} | set(self.cfg["usb"]["inputs"]):
            raise CommandError("NO SUCH USB INPUT")
        if cmd == "usb.play":
            if not any(c["id"] == did for c in self.usb.state()["inputs"]):
                raise CommandError("INPUT NOT AVAILABLE")
            await self.activity()
            await self._select_source("usb", did)
            return None
        cur = {**self.usb.input_cfg(did)}
        for k in ("trim_db", "auto_switch"):
            if k in a:
                cur[k] = a[k]
        if isinstance(cur["trim_db"], int) and not isinstance(cur["trim_db"], bool):
            cur["trim_db"] = float(cur["trim_db"])
        inputs = {**self.cfg["usb"]["inputs"], did: cur}
        try:
            settings.stage_value(self._user, "usb.inputs", inputs, origin="cli")
        except settings.SettingsError as e:
            raise CommandError(str(e)) from e
        await self.after_setting("usb.inputs")
        return {"device": did, **cur}

    def _rc_changed(self) -> None:
        """Room correction changed (its step too): a USB input's auto-switch meter must not hold a card the wizard now needs."""
        try:
            self.usb.sync_monitor()
        except RuntimeError:                                  # no running loop (sync callers in tests)
            pass
        self.changed()

    def _rc_has_card(self, card) -> bool:
        """Room correction has this capture card open (its SETUP meter or a sweep records from it)."""
        rc = self.roomcorr
        if rc is None or rc.step not in ("setup", "measure"):
            return False
        dev = rc._device()
        return dev is not None and dev["id"] == card.card_id

    # ---- YouTube (yt-dlp + mpv, backend/youtube.py)
    def _youtube_changed(self) -> None:
        """mpv reported something (or ended): refresh `now` while YouTube is the source; the queue view follows track/playlist changes."""
        if self.now["source"] != "youtube":
            return
        frag = self.youtube.now()
        self.now = {**self.now, **frag, "source": "youtube"} if frag else empty_now("youtube")
        sig = (self.now.get("uri"), self.youtube.props.get("playlist-count"), self.youtube.props.get("playlist-pos"))
        if sig != self._yt_sig:
            self._yt_sig = sig
            self.queue_changed("youtube")
        self.changed()
        try:
            self._spawn(self._update_playing())
        except RuntimeError:
            pass

    async def _youtube_play(self, a: dict) -> dict:
        """browse.play for youtube:video:<id> {action: now|next|queue, audio?: bool (default: settings youtube.default_mode)}."""
        action = a.get("action") or "now"
        if action not in ("now", "next", "queue"):
            raise CommandError("unknown play action {action} for YouTube", action=repr(action))
        audio = a.get("audio")
        if audio is not None and not isinstance(audio, bool):
            raise CommandError("audio must be true or false")
        await self.activity()
        await self._select_source("youtube")
        try:
            r = await self.youtube.play(youtube_mod.watch_uri(a.get("uri") or a.get("path")), action, audio)
        except youtube_mod.YoutubeError as e:
            raise CommandError(str(e)) from e
        self._youtube_changed()
        self.queue_changed("youtube")
        return r

    async def _youtube_window_gone(self) -> None:
        """mpv ended (exit, crash, kill, source change, stop, end of the video) while its window was on screen: show the shell again."""
        log.info("youtube window gone: focus the shell")
        await self._desktop("home")

    async def _youtube_cmd(self, cmd: str) -> None:
        await self.activity()
        try:
            if cmd == "youtube.stop":
                await self.youtube.stop()                                  # refocuses the shell itself when its window was on screen
            else:
                await self.youtube.show_video()                        # youtube.video: bring the video back after HOME hid it
        except youtube_mod.YoutubeError as e:
            raise CommandError(str(e)) from e

    async def _pause_mpd(self) -> None:
        self._mpd_quiet_until = self.clock() + 3.0       # the next polls may still say "playing"
        try:
            await self.mpd.command("pause")
        except Exception as e:
            log.warning("could not pause MPD: %s", e)

    # ---- Bluetooth (BlueZ A2DP sink, backend/bluetooth.py)
    def _bt_now(self) -> dict:
        """`now` for source bluetooth from the AVRCP player of the phone (no cover art over AVRCP)."""
        now = {**empty_now("bluetooth"), "device": None}
        bt = self.bluetooth
        if bt is None:
            return now
        s = bt.snapshot()
        dev = next((d for d in s["devices"] if d["connected"]), None)
        now["device"] = dev["name"] if dev else None
        p = s["player"]
        # the phone's own player status wins when it is definite (it says "paused" at once, while the A2DP transport
        # stays active for seconds); the transport decides without a player or when the status is "stopped"/unknown
        if p and p["status"] in ("playing", "paused"):
            now["playing"] = p["status"] == "playing"
        else:
            now["playing"] = bool(s["playing"])
        if p:
            now.update(title=p["title"] or "", artist=p["artist"] or "", album=p["album"] or "",
                       duration=p["duration_s"] or 0, position=p["position_s"] or 0, updated_at=p["updated_at"] or 0)
        return now

    def on_bluetooth_change(self) -> None:
        """BluetoothService's on_change (sync, no arguments)."""
        try:
            self._spawn(self._on_bluetooth())
        except RuntimeError:                      # no running loop (sync callers in tests)
            pass

    # ---- Bluetooth absolute volume (AVRCP, MediaTransport1.Volume 0..127)
    # Amber's master volume (dB) is the truth. Mapping = the Spotify curve: dB = min + (max - min) * (pct/100)^0.5, 127 = 100 %.
    # Loops are broken three ways: the service drops echoes of our own writes; a phone value within a step or two of what we pushed a
    # moment ago is its quantised echo; a volume change that came from the phone is not pushed back. Phones without absolute volume
    # have no transport Volume: nothing is read or written and Amber's volume stays the only one.
    def _bt_attach(self) -> None:
        bt = self.bluetooth
        if bt is not None and getattr(bt, "on_volume", None) != self._on_bt_volume:
            bt.on_volume = self._on_bt_volume

    def _bt_abs_volume(self) -> bool:
        return bool((self.cfg.get("bluetooth") or {}).get("absolute_volume", True))

    def _bt_v127(self, db: float) -> int:
        v = self.volume
        return max(0, min(127, round(db_to_percent(db, v.min_db(), v.max_db()) * 127 / 100)))

    def bt_volume_push(self) -> None:
        """Amber's volume changed (or a phone appeared): move the phone's slider, debounced, latest value wins."""
        bt = self.bluetooth
        if bt is None or not getattr(bt, "volume_supported", False) or not self._bt_abs_volume():
            return
        if self._bt_skip_push:
            self._bt_skip_push = False
            return
        self._bt_vol_want = self.volume.db
        if self._bt_vol_task is None or self._bt_vol_task.done():
            try:
                self._bt_vol_task = asyncio.get_running_loop().create_task(self._bt_vol_flush())
            except RuntimeError:
                pass

    async def _bt_vol_flush(self) -> None:
        bt = self.bluetooth
        while self._bt_vol_want is not None and bt is not None:
            await asyncio.sleep(BT_VOL_DEBOUNCE_S)
            db, self._bt_vol_want = self._bt_vol_want, None
            try:
                v = self._bt_v127(db)
                if v != bt.volume():
                    self._bt_vol_pushed = (v, self.clock())
                    await bt.set_volume(v)
            except Exception:
                log.exception("could not push the volume to the phone")

    def _on_bt_volume(self, v: int) -> None:
        """The phone's slider moved (sync callback of the service). Latest value wins; applied by one task."""
        self._bt_phone_vol = int(v)
        if self._bt_phone_task is None or self._bt_phone_task.done():
            try:
                self._bt_phone_task = asyncio.get_running_loop().create_task(self._bt_apply_phone_volume())
            except RuntimeError:
                pass

    async def _bt_apply_phone_volume(self) -> None:
        while self._bt_phone_vol is not None:
            v, self._bt_phone_vol = self._bt_phone_vol, None
            bt = self.bluetooth
            if bt is None or self.now["source"] != "bluetooth" or not bt.snapshot()["connected"] or not self._bt_abs_volume():
                continue                            # the phone's slider only rules while Bluetooth is the source
            pv, pt = self._bt_vol_pushed
            if abs(v - pv) <= BT_VOL_ECHO_TOL and self.clock() - pt < BT_VOL_ECHO_S:
                continue                            # the phone rounding what we just told it
            vm = self.volume
            if v == self._bt_v127(vm.db):
                continue
            db = round(percent_to_db(v * 100 / 127, vm.min_db(), vm.max_db()) * 2) / 2     # 0.5 dB grid
            log.info("phone volume %d/127 -> %.1f dB", v, db)
            await self.activity()
            self._bt_skip_push = True
            try:
                new = await self.set_volume(db)
            finally:
                self._bt_skip_push = False
            if abs(self._bt_v127(new) - v) > BT_VOL_ECHO_TOL:       # capped (headphones, max): put the slider where we are
                self.bt_volume_push()

    async def _on_bluetooth(self) -> None:
        """The Bluetooth snapshot changed. A phone starting to play takes over ("last started wins") when bluetooth.auto_source is on."""
        if self.bluetooth is None:
            return
        self._bt_attach()
        pk = (self.bluetooth.snapshot().get("confirm") or {}).get("passkey")
        if pk and pk != self._bt_confirm_seen:
            await self.activity()                   # a phone is pairing: wake the screen from dim / blank to show the passkey
        self._bt_confirm_seen = pk
        vp = self.bluetooth.volume_transport() if hasattr(self.bluetooth, "volume_transport") else None
        if vp != self._bt_vol_path:
            self._bt_vol_path = vp
            if vp is not None:
                self.bt_volume_push()               # a phone with absolute volume appeared: its slider follows Amber
        async with self._bt_lock:
            playing = bool(self.bluetooth.snapshot()["playing"])
            started, self._bt_playing = playing and not self._bt_playing, playing
            if started and self.now["source"] != "bluetooth" and (self.cfg.get("bluetooth") or {}).get("auto_source"):
                log.info("phone started playing: switching the source to bluetooth")
                await self._select_source("bluetooth")
                await self.activity()
            if self.now["source"] == "bluetooth":
                self.now = self._bt_now()
                await self._update_playing()
            self.changed()

    async def _bt_leave(self) -> None:
        """Another source is taking over from Bluetooth: pause the phone over AVRCP (no disconnect) and, if the stream is still
        flowing shortly after, say so (a phone without AVRCP control cannot be paused from here)."""
        bt = self.bluetooth
        if bt is None or not bt.snapshot()["playing"]:
            return
        try:
            await bt.pause()
        except Exception as e:
            log.warning("AVRCP pause failed: %s", e)
        self._spawn(self._bt_check_paused())

    async def _bt_check_paused(self) -> None:
        await asyncio.sleep(self.bt_pause_check_s)
        if self.bluetooth is not None and self.now["source"] != "bluetooth" and self.bluetooth.snapshot()["playing"]:
            self.notice("PHONE STILL PLAYING - PAUSE IT ON THE PHONE")

    async def _bluetooth_transport(self, action: str) -> None:
        bt = self.bluetooth
        if bt is None or not bt.snapshot()["connected"]:
            self.notice("NO PHONE CONNECTED")
            return
        if action == "toggle":
            action = "pause" if self.now["playing"] else "play"
        if not await getattr(bt, action)():
            self.notice("PHONE HAS NO PLAYER CONTROL")

    async def _bluetooth_cmd(self, cmd: str, a: dict) -> Any:
        bt = self.bluetooth
        if bt is None or not bt.snapshot()["available"]:
            raise CommandError("BLUETOOTH NOT AVAILABLE")
        action = cmd.split(".", 1)[1]
        await self.activity()
        if action == "pair_start":
            seconds = a.get("seconds")
            if seconds is not None:
                if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not BT_PAIR_MIN_S <= seconds <= BT_PAIR_MAX_S:
                    raise CommandError("seconds must be {lo}..{hi}", lo=BT_PAIR_MIN_S, hi=BT_PAIR_MAX_S)
            until = await bt.pair_start(seconds)
            if until is None:
                raise CommandError("BLUETOOTH NOT AVAILABLE")
            self.changed()
            return {"until": until}
        if action == "pair_confirm":
            if not isinstance(a.get("accept"), bool):
                raise CommandError("accept must be true or false")
            if not bt.pair_confirm(a["accept"]):
                raise CommandError("NO PAIRING TO CONFIRM")        # it timed out or the phone cancelled meanwhile
            self.changed()
            return None
        if action == "pair_cancel":
            await bt.pair_cancel()
            self.changed()
            return None
        if action in ("forget", "connect", "disconnect"):
            addr = a.get("addr")
            if not isinstance(addr, str) or not BT_ADDR.match(addr):
                raise CommandError("bad Bluetooth address")
            if not await getattr(bt, action)(addr.upper()):
                raise CommandError("COULD NOT CONNECT" if action == "connect" else "COULD NOT DISCONNECT")
            self.changed()
            return None
        raise CommandError("unknown command {cmd}", cmd=cmd)

    async def _network_cmd(self, cmd: str, a: dict) -> Any:
        net = self.network
        if net is None or not net.available:
            raise CommandError("NETWORK MANAGER NOT AVAILABLE")
        action = cmd.split(".", 1)[1]
        await self.activity()
        try:
            if action == "scan":
                return await net.scan(a.get("rescan", True) is not False)
            iface = a.get("iface", "wifi")
            if action in ("connect", "disconnect", "ipconfig") and iface not in ("wifi", "ethernet"):
                raise CommandError("iface must be wifi or ethernet")
            if action == "disconnect":
                await net.disconnect(iface)
            elif action == "ipconfig":
                dns = a.get("dns")
                if isinstance(dns, str):
                    dns = dns.replace(",", " ").split()
                await net.ipconfig(iface, a.get("method"), a.get("address"), a.get("prefix"), a.get("gateway"), dns)
            elif action == "connect" and iface == "ethernet":
                await net.connect_device("ethernet")
            elif action == "wifi_enabled":
                if not isinstance(a.get("on"), bool):
                    raise CommandError("on must be true or false")
                await net.set_wifi(a["on"])
            elif action in ("connect", "forget"):
                ssid, psk = a.get("ssid"), a.get("psk")
                if not isinstance(ssid, str) or not 1 <= len(ssid.encode()) <= 32 or "\0" in ssid:
                    raise CommandError("bad SSID")
                if action == "forget":
                    await net.forget(ssid)
                else:
                    if psk in (None, ""):
                        psk = None
                    elif not isinstance(psk, str) or not 8 <= len(psk) <= 63 or "\0" in psk:
                        raise CommandError("PASSWORD MUST BE 8-63 CHARACTERS")
                    await net.connect(ssid, psk)
            else:
                raise CommandError("unknown command {cmd}", cmd=cmd)
        except network_mod.NetworkError as e:
            self.changed()
            raise CommandError(str(e)) from e
        self.changed()
        return None

    def _touch_context(self, uri: Any) -> None:
        """Remember when a Spotify context (album/playlist/...) was last played; orders YOUR PLAYLISTS / SAVED ALBUMS."""
        if not isinstance(uri, str) or not SPOTIFY_URI.match(uri) or uri.startswith("spotify:track:"):
            return
        self.context_played[uri] = time.time()
        if len(self.context_played) > CONTEXT_PLAYED_CAP:
            for u in sorted(self.context_played, key=self.context_played.get)[:len(self.context_played) - CONTEXT_PLAYED_CAP]:
                del self.context_played[u]
        self.save_state()

    def _spotify_here(self) -> bool:
        """Amber is Spotify's active device. Soloist mirrors the whole account (a phone playing elsewhere arrives as `playing` with
        is_active false), so everything Spotify shows or does for Amber is gated on this; unknown (None, older Soloist) counts as here."""
        return getattr(self.spotify, "active", None) is not False

    async def _other_device_active(self) -> bool:
        """True (with a top-bar notice) when ANOTHER Connect device is the account's active player and Amber must not control it.
        Only asked when Soloist says Amber is not active, and then with one GET /me/player at command time (no polling): nothing
        active (204), Amber itself, or no/failed Web API answer all mean "go ahead" (a Soloist command only ever acts on Soloist)."""
        if self._spotify_here():
            return False
        web = self.spotify_web
        if not web.signed_in:
            return False
        try:
            dev = await web.active_player()
        except SpotifyApiError as e:
            log.info("spotify: cannot read the player state (%s); assuming no other device", e)
            return False
        if dev is None or dev["name"] == self._device_name():
            return False
        device = dev["name"].upper() or "ANOTHER DEVICE"
        self.notice(f"SPOTIFY IS PLAYING ON {device}", "SPOTIFY IS PLAYING ON {device}", device=device)
        return True

    async def _on_spotify(self, frag: dict) -> None:
        """Soloist reported its state. Playback starting selects Spotify as the source (and pauses MPD). Another active device: the
        state is not Amber's (a Spotify NOW is blanked at once, nothing wakes or keeps the screen on)."""
        if not self._spotify_here():
            if self.now["source"] == "spotify" and (self.now["playing"] or self.now.get("uri") or self.now.get("title")):
                self.now = empty_spotify_now()
                self.changed()
                self.queue_changed("spotify")
                await self._update_playing()
            return
        if self._standby_cleared:
            if not frag.get("playing"):
                return                                   # Soloist's paused echo of the track standby cleared: stays hidden
            self._standby_cleared = False
        if frag.get("uri") != self.now.get("uri") and self.now.get("source") == "spotify":
            self.queue_changed("spotify")                # the current track is part of the queue view
        ctx = frag.get("context_uri")
        if frag.get("playing") and ctx and (ctx != self.now.get("context_uri") or frag.get("title") != self.now.get("title")):
            self._touch_context(ctx)                     # context_changed / track_changed seen in Soloist
        if self.now["source"] != "spotify":
            if not frag["playing"]:
                return
            if self.now["source"] == "nas" and self.now["playing"]:
                try:
                    await self.mpd.command("pause")
                except Exception as e:
                    log.warning("could not pause MPD for Spotify: %s", e)
            await self._select_source("spotify")
        self.now = {**self.now, **frag, "source": "spotify"}
        self.changed()
        await self._update_playing()

    async def _on_spotify_volume(self, percent: int) -> None:
        """The phone moved Soloist's slider: apply it to CamillaDSP, then put Soloist back to 100 (no loop: 100 is ignored)."""
        if percent == 100 or self.spotify is None or not self._spotify_here():
            return
        v = self.volume
        db = round(percent_to_db(percent, v.min_db(), v.max_db()) * 2) / 2      # 0.5 dB grid
        log.info("Spotify volume %d%% -> %.1f dB (forwarded to CamillaDSP)", percent, db)
        await self.activity()
        await self.set_volume(db)
        await self.spotify.send("set_volume", volume=100)

    async def _on_spotify_transfer(self, stage: str) -> None:
        """Hook of SpotifyWeb.ensure_active: the transfer makes Soloist report the account's stored volume (the phone's), so open
        the volume quiet window before and again after it (the report can come late); the pin to 100 is then re-applied there."""
        sp = self.spotify
        if sp is not None and hasattr(sp, "quiet"):
            sp.quiet()
            if stage == "after":
                await sp.send("set_volume", volume=100)

    async def _spotify_transport(self, action: str) -> None:
        sp = self.spotify
        if sp is None or not sp.connected:
            self.notice("SPOTIFY NOT CONNECTED")
            return
        if action == "toggle":
            action = "pause" if self.now["playing"] else "play"
        # Soloist commands act on Soloist's own session: Amber is no remote for another Connect device, so with one active they are
        # not sent (the only way to take over is playing something from the panel: browse.play -> ensure_active).
        if await self._other_device_active():
            log.info("spotify %s ignored: another device is the active player", action)
            return
        await sp.send(SPOTIFY_TRANSPORT[action])

    async def transport(self, action: str) -> None:
        if self.now["source"] == "spotify":
            await self._spotify_transport(action)
            return
        if self.now["source"] == "bluetooth":
            await self._bluetooth_transport(action)
            return
        if self.now["source"] == "youtube":
            try:
                await self.youtube.transport(action)
            except youtube_mod.YoutubeError as e:
                self.notice(str(e))
            return
        if self.now["source"] != "nas":
            log.info("transport %s for source %s: MPRIS control not implemented yet", action, self.now["source"])
            return
        await self.mpd.command(action)
        frag = await self.mpd.poll()
        if frag:
            await self._on_mpd(frag)

    async def app_home(self) -> None:
        log.info("app.home: focus the shell")
        self.event("home")
        if self.now["source"] == "youtube":
            try:
                await self.youtube.hide_video()              # no video decoding behind the shell; the audio goes on
            except Exception:
                log.exception("could not hide the video")
        await self._desktop("home")

    async def _desktop(self, what: str, *args: str) -> bool:
        """Desktop actions (sway, keyboard) are best effort: log, never raise."""
        try:
            ok = await getattr(self.desktop, what)(*args)
        except Exception as e:
            log.warning("desktop %s %s failed: %s", what, args, e)
            ok = False
        if not ok:
            log.warning("desktop %s %s did not succeed", what, args)
        return ok

    async def _systemctl_poweroff(self) -> None:
        proc = await asyncio.create_subprocess_exec("systemctl", "poweroff")
        await proc.wait()

    async def _systemctl_reboot(self) -> None:
        proc = await asyncio.create_subprocess_exec("systemctl", "reboot")      # login1 via polkit rule 50-amber-power.rules
        await proc.wait()

    async def _signal_restart(self) -> None:
        """Stop this process cleanly (SIGTERM: aiohttp shuts down, Controller.stop saves); amber-backend.service has
        Restart=always, so systemd starts it again. No polkit rule or sudo needed."""
        os.kill(os.getpid(), signal.SIGTERM)

    async def handle_cmd(self, client: Client | None, cmd: str, args: dict) -> Any:
        """Run one client command; returns the reply result or raises CommandError."""
        try:
            return await self._dispatch(client, cmd, args or {})
        except settings.SettingsError as e:
            raise CommandError(str(e)) from e
        except (KeyError, TypeError, ValueError) as e:
            raise CommandError("bad arguments for {cmd}: {why}", cmd=cmd, why=str(e)) from e

    async def _dispatch(self, client: Client | None, cmd: str, a: dict) -> Any:
        if cmd in ("volume.set", "volume.step"):
            await self.activity()
            return {"db": await self.set_volume(float(a["db"] if cmd == "volume.set" else a["steps"]), step=cmd == "volume.step")}
        if cmd == "volume.mute":
            async with self._volume_lock:
                self.volume.set_muted(bool(a["on"]))
                await self.camilla.set_main_mute(self.volume.muted or self.idle.standby)
            self.event("volume", {"db": self.volume.db, "muted": self.volume.muted, "output": self.volume.output})
            self.changed()
            return None
        if cmd.startswith("transport.") and cmd != "transport.seek":
            action = cmd.split(".", 1)[1]
            if action not in ("toggle", "play", "pause", "next", "prev"):
                raise CommandError("unknown command {cmd}", cmd=cmd)
            await self.activity()
            await self.transport(action)
            return None
        if cmd == "transport.seek":
            position = float(a["position"])
            if self.now["source"] == "bluetooth":
                raise CommandError("seek is not available for Bluetooth")
            if self.now["source"] == "youtube":
                if position < 0:
                    raise CommandError("position must be >= 0")
                await self.activity()
                try:
                    await self.youtube.seek(position)
                except youtube_mod.YoutubeError as e:
                    raise CommandError(str(e)) from e
                return None
            if self.now["source"] == "nas":
                if position < 0:
                    raise CommandError("position must be >= 0")
                if not self.now.get("title") or not self.now.get("duration"):
                    raise CommandError("nothing is playing")
                await self.activity()
                try:
                    await self.mpd.seek(min(position, float(self.now["duration"])))
                except MpdError as e:
                    raise CommandError(str(e)) from e
                frag = await self.mpd.poll()
                if frag:
                    await self._on_mpd(frag)
                return None
            if self.now["source"] != "spotify" or self.spotify is None or not self.spotify.connected:
                raise CommandError("seek is only available for Spotify, YouTube and NAS")
            if not self._spotify_here():
                raise CommandError("nothing is playing on Amber")
            if position < 0:
                raise CommandError("position must be >= 0")
            await self.activity()
            await self.spotify.send("seek", position_ms=int(position * 1000))
            return None
        if cmd == "spotify.play":
            await self._spotify_play(a["uri"])
            return None
        if cmd in ("browse.open", "browse.search", "browse.play", "browse.recent_queries", "browse.favourite"):
            return await self._browse_cmd(cmd, a)
        if cmd in ("queue.get", "queue.jump", "queue.remove", "queue.move", "queue.clear", "queue.shuffle", "queue.repeat"):
            return await self._queue_cmd(cmd, a)
        if cmd in ("youtube.stop", "youtube.video"):
            return await self._youtube_cmd(cmd)
        if cmd.startswith("nas."):
            return await self._nas_cmd(cmd, a)
        if cmd.startswith("spotify.") and cmd != "spotify.play":
            return await self._spotify_account_cmd(cmd, a)
        if cmd in ("bt.pair_start", "bt.pair_cancel", "bt.pair_confirm", "bt.forget", "bt.connect", "bt.disconnect"):
            return await self._bluetooth_cmd(cmd, a)
        if cmd in ("net.scan", "net.connect", "net.forget", "net.disconnect", "net.wifi_enabled", "net.ipconfig"):
            return await self._network_cmd(cmd, a)
        if cmd in ("usb.play", "usb.set_input"):
            return await self._usb_cmd(cmd, a)
        if cmd == "source.select":
            if a["source"] not in SOURCES:
                raise CommandError("unknown source {source}", source=repr(a["source"]))
            if a["source"] == "usb":
                if not self.usb.state()["available"]:
                    raise CommandError("NO USB AUDIO INPUTS")
                await self._select_source("usb", a.get("device"))
                return None
            await self._select_source(a["source"])
            return None
        if cmd == "settings.set":
            return await self.set_setting(a["key"], a["value"])
        if cmd == "outputs.set_extra":
            return await self.set_extra_output(a)
        if cmd == "outputs.remove_extra":
            return await self.remove_extra_output(a["name"])
        if cmd == "dsp.bypass":
            return await self.set_setting("dsp.bypass", bool(a["on"]))
        if cmd == "dsp.preset":
            return await self.set_preset(a["name"])
        if cmd == "dsp.preset_save":
            return await self.save_preset(a["name"])
        if cmd == "dsp.preset_delete":
            return await self.delete_preset(a["name"])
        if cmd == "dsp.clip_reset":
            return await self.reset_clip()
        if cmd == "sleep.set":
            await self.activity()
            return self.set_sleep(a["minutes"])
        if cmd == "display.wake":
            await self.activity()
            return None
        if cmd == "display.sleep":
            await self.dispatch_idle(self.idle.sleep())
            return None
        if cmd == "display.standby":                # UX2-44: the knob's long push with encoder navigation off (awake: enter soft standby; asleep the input itself already woke it)
            await self.dispatch_idle(self.idle.enter_standby())
            return None
        if cmd == "shell.ready":                    # the page painted its first frame: the compositor may show the window (no blank first frame)
            await self._desktop("reveal_shell")
            if not self._shell_seen:                # UX2-42: the panel is visible for the first time: fully on, the idle clocks start now (not in standby / off)
                self._shell_seen = True
                if not self.idle.standby and self.idle.power != "off":
                    await self.activity()
            return None
        if cmd == "input.grab":
            if client is not None:
                client.grab = bool(a["on"])
            return None
        if cmd in ("osk.show", "osk.hide", "osk.toggle"):
            return await self._desktop("osk", cmd.split(".", 1)[1])
        if cmd == "app.home":
            await self.app_home()
            return None
        if cmd == "system.stats":       # read-only resource monitor (SYS > SYSTEM); no activity() so polling never wakes the screen
            if self._sysstats is None:
                self._sysstats = sysstats_mod.SysStats(paths.DATA)
            return dict(await self._sysstats.sample(), version=self.version)
        if cmd == "system.poweroff":
            if a.get("confirm") is not True:
                raise CommandError("system.poweroff needs confirm:true")
            await self.poweroff()
            return None
        if cmd.startswith("rc."):
            if self.roomcorr is None:
                raise CommandError("ROOM CORRECTION NOT AVAILABLE")
            await self.activity()
            if cmd == "rc.start" and self.usb.active:
                raise CommandError("A USB INPUT IS PLAYING: SELECT ANOTHER SOURCE FIRST")
            try:
                return await self.roomcorr.command(cmd[3:], a)
            except rc_mod.RcError as e:
                self.changed()
                raise CommandError(str(e)) from e
        if cmd in ("system.reboot", "system.restart"):
            if cmd == "system.reboot":      # no confirm flag: the contract is {} (the shell asks first)
                await self.poweroff(reboot=True)
            else:
                await self.restart_backend()
            return None
        if cmd in ("update.os_check", "update.os_install"):        # OS packages (apt): see backend/osupdates.py
            if self.updates is None:
                raise CommandError("updates are not available")
            try:
                if cmd == "update.os_check":
                    return await self.updates.os.check()
                await self.updates.os.install()
            except osupdates_mod.OsUpdateError as e:
                raise CommandError(str(e))
            return None
        if cmd in ("update.check", "update.apply", "update.install"):
            if self.updates is None:
                raise CommandError("updates are not available")
            try:
                if cmd == "update.check":
                    return await self.updates.check()
                if cmd == "update.install":     # APPLY of a setting at apply level install: the installer on this checkout, no git pull
                    await self.updates.install_current()
                else:
                    await self.updates.apply()
            except updates_mod.UpdateError as e:
                raise CommandError(str(e))
            return None
        raise CommandError("unknown command {cmd}", cmd=cmd)

    async def _spotify_play(self, uri: Any, dry: bool = False) -> None:
        """Validate the uri and Soloist (dry) or also select the source and send Soloist `play`."""
        if not isinstance(uri, str) or not SPOTIFY_URI.match(uri):
            raise CommandError("not a Spotify uri: {uri}", uri=repr(uri))
        sp = self.spotify
        if sp is None or not sp.connected:
            raise CommandError("Spotify (Soloist) is not connected")
        if getattr(sp, "recovering", False):
            raise CommandError("Spotify is connecting: try again in a moment")
        if sp.logged_in is False:
            raise CommandError("Spotify is not paired yet: choose this device in the Spotify app once")
        if dry:
            return
        if await self._other_device_active():
            raise CommandError("SPOTIFY IS PLAYING ON ANOTHER DEVICE")
        await self.activity()
        await self._select_source("spotify")
        await sp.send("play", uri=uri)

    async def _nas_cmd(self, cmd: str, a: dict) -> Any:
        """nas.discover {type} | nas.shares {type, host, username?, password?} | nas.test {...} | nas.add {...} | nas.remove {id} | nas.rescan {id?}.
        The SMB password only travels in these arguments (never in state, logs or replies)."""
        try:
            if cmd == "nas.discover":
                return await self.nas.discover(a.get("type"))
            if cmd == "nas.shares":
                return await self.nas.shares(a)
            if cmd == "nas.test":
                return await self.nas.test(a)
            if cmd == "nas.add":
                await self.activity()
                r = await self.nas.add(a)
                self.changed()
                return r
            if cmd == "nas.remove":
                await self.nas.remove(str(a["id"]))
                self.queue_changed("nas")
                return None
            if cmd == "nas.rescan":
                return await self.nas.rescan(a.get("id"))
        except nas_mod.NasError as e:
            raise CommandError(str(e)) from e
        except MpdError as e:
            raise CommandError(str(e)) from e
        raise CommandError("unknown command {cmd}", cmd=cmd)

    async def _nas_play(self, a: dict) -> dict:
        await self.activity()
        await self._select_source("nas")
        r = await self._nas_player.play(a)
        self.queue_changed("nas")
        return r

    BROWSE_ANSWER_S = 6.0       # the shell gives up on a command after 8 s: answer (with a plain refusal) before that, leaving room for the round trip

    async def _browse_cmd(self, cmd: str, a: dict) -> Any:
        try:
            if cmd == "browse.open":
                path = str(a["path"])
                src = path.split(":", 1)[0]
                try:
                    return await asyncio.wait_for(self.browse.open(a["path"], a.get("offset") or 0), self.BROWSE_ANSWER_S)
                except asyncio.TimeoutError:
                    if src in ("spotify", "nas", "youtube"):
                        raise CommandError("{source} DID NOT ANSWER", source=src.upper()) from None
                    raise CommandError("AMBER DID NOT ANSWER IN TIME") from None
            if cmd == "browse.search":
                types = a.get("types")
                if isinstance(types, str):
                    types = [t for t in types.split(",") if t]
                src = a.get("source") or "spotify"
                try:
                    return await asyncio.wait_for(self.browse.search(a.get("q") or "", src, types, a.get("offset") or 0), self.BROWSE_ANSWER_S)
                except asyncio.TimeoutError:
                    raise CommandError("{source} DID NOT ANSWER", source=str(src).upper()) from None
            if cmd == "browse.recent_queries":
                return self._recent_queries(a)
            if cmd == "browse.favourite":      # {uri, on?: bool (omitted: toggle), name?, subtitle?, image?} -> {favourite, count}
                return await self.browse.providers["spotify"].set_favourite(a["uri"], a.get("on"), a)
            return await self._browse_play(a)
        except (SpotifyApiError, BrowseError) as e:
            raise CommandError(str(e)) from e

    def _recent_queries(self, a: dict) -> list[str]:
        """browse.recent_queries {add?: q, clear?: true, source?: "youtube"} -> recent search queries, newest first (kept in state.json).
        Spotify and NAS share the last 8; YouTube (source "youtube") has its own list of the last 20."""
        yt = a.get("source") == "youtube"
        cap = RECENT_SEARCHES_YT if yt else RECENT_QUERIES
        cur = self.recent_yt if yt else self.recent_queries
        if a.get("clear"):
            cur = []
        q = " ".join(str(a.get("add") or "").split())[:80]
        if q:
            low = q.lower()
            # typing "mil" then "miles" must not leave both: drop the entry this one extends, and exact repeats
            cur = [x for x in cur if x.lower() != low and not low.startswith(x.lower())]
            cur = [q, *cur][:cap]
        if yt:
            self.recent_yt = cur
        else:
            self.recent_queries = cur
        if q or a.get("clear"):
            self.save_state()
        return list(cur)

    def _need_soloist(self) -> Any:
        sp = self.spotify
        if sp is None or not sp.connected:
            raise CommandError("Spotify (Soloist) is not connected")
        if getattr(sp, "recovering", False):
            raise CommandError("Spotify is connecting: try again in a moment")
        if sp.logged_in is False:
            raise CommandError("Spotify is not paired yet: choose this device in the Spotify app once")
        return sp

    def _device_name(self) -> str:
        return str(getattr(self.spotify, "device_name", None) or (self.cfg.get("spotify") or {}).get("device_name") or "Amber")

    async def _web_player(self, label: str, call: Callable[[SpotifyWeb, str], Any], keep_429: bool = False) -> tuple[bool, bool]:
        """Run a Web API player call on the Soloist device. Returns (done, needs_reauth); done=False means the caller must fall back
        to Soloist commands (not signed in, missing scope, a player refusal (403 with a reason), or any other API failure; all logged)."""
        web = self.spotify_web
        if not web.signed_in:
            log.info("spotify %s: Web API not signed in, falling back to Soloist", label)
            return False, False
        try:
            await call(web, self._device_name())
            return True, False
        except NeedsReauth as e:
            log.warning("spotify %s: needs the new playback permission (%s), falling back to Soloist", label, e)
            return False, True
        except SpotifyApiError as e:
            if keep_429 and e.status == 429:          # rate limited: the caller waits and retries, Soloist would only add to the load
                raise RateLimited(getattr(e, "retry_after", None) or 2.0) from e
            log.warning("spotify %s: Web API failed (%s), falling back to Soloist", label, e)
            return False, web.needs_reauth

    async def _browse_play(self, a: dict) -> dict:
        """browse.play {path|uri, action: now|next|queue|from_here, shuffle?: bool, from_item_id?, index?}.

        Playback goes through the Spotify Web API player endpoints on the Soloist device (SpotifyWeb.play/queue); if the Web API
        is not signed in, lacks the scope or fails, it falls back to Soloist commands (context only; the reply then carries
        needs_reauth when the user must sign in again for the new permission).
        now        shuffle off (or `shuffle`), then play the uri (album/playlist/artist context, or a track alone).
        next/queue Spotify has one queue that plays before the rest of the context, so both add to the queue; tracks only for the
                   item itself, albums/playlists add their tracks (first QUEUE_CAP). Result {added, capped}. The first track is
                   added in the reply when it is a single track (errors and needs_reauth are reported); several tracks go to the
                   QueueFeeder (queue_feed.py): the reply comes at once, the feeder adds them in order, paced, with top-bar
                   notices; `duplicate: true` = a repeated tap, ignored. A play now/from_here or a queue edit cancels it.
        from_here  path = the album/playlist (the context), from_item_id = the track, index = its position: shuffle off, then play
                   the context with offset {uri: track} (fallback {position: index}).
        Without `action`, `from_item_id` keeps its old meaning (play that track alone)."""
        action = a.get("action") or ("now" if not a.get("from_item_id") else "from_here")
        if action not in PLAY_ACTIONS:
            raise CommandError("unknown play action {action}", action=repr(action))
        target = a.get("uri") or a.get("path")
        if isinstance(target, str) and target.startswith("youtube:"):
            return await self._youtube_play({**a, "action": action})
        if isinstance(target, str) and target.startswith("nas:"):
            if isinstance(a.get("shuffle"), bool) or a.get("shuffle") is None:
                play_uri(target)
                return await self._nas_play({**a, "action": action})
            raise CommandError("shuffle must be true or false")
        shuffle = a.get("shuffle")
        if shuffle is not None and not isinstance(shuffle, bool):
            raise CommandError("shuffle must be true or false")
        if action == "from_here":
            return await self._play_from_here(a)
        uri = play_uri(target)
        if action == "now":
            return await self._play_uri(uri, shuffle=bool(shuffle), action="now")
        self._need_soloist()
        if not self._spotify_here():
            raise CommandError("SPOTIFY IS PLAYING ON ANOTHER DEVICE: PLAY SOMETHING HERE FIRST")
        await self.activity()
        uris, capped = await self._queue_uris(uri)
        out: dict = {"action": action, "added": len(uris), "capped": capped}
        if not uris:
            return out
        feed = self.queue_feed
        if len(uris) == 1 and not feed.busy:         # one track: a single call, so errors and needs_reauth go in the reply
            try:                                     # no repeated-tap guard: the same track may be queued as often as wanted
                _, reauth = await self._queue_one(uris[0], True)
            except BaseException as e:
                if isinstance(e, RateLimited):
                    raise CommandError("SPOTIFY IS BUSY: TRY AGAIN IN A MOMENT") from e
                raise
            if reauth:
                out["needs_reauth"] = True
            return out
        # several tracks (or behind a running add): reply now, the feeder adds them in order and reports with notices
        single = uri.startswith(("spotify:track:", "spotify:episode:"))
        if not feed.submit(uris, None if single else uri):
            out["duplicate"] = True                  # a repeated tap on the same album/playlist: nothing added twice
        return out

    async def _queue_one(self, uri: str, use_web: bool) -> tuple[bool, bool]:
        """Add one track to the Spotify queue: Web API while `use_web`, else (or when it fails) Soloist add_to_queue.
        Returns (use_web for the next track, needs_reauth). Raises CommandError when Soloist is needed but not connected,
        RateLimited when Spotify says 429 (the feeder waits and tries again)."""
        reauth = False
        if use_web:
            done, reauth = await self._web_player("queue", lambda w, d: w.queue(d, uri), keep_429=True)
            if done:
                await self._refresh_queue()
                return True, reauth
        sp = self.spotify
        if sp is None or not await sp.send("add_to_queue", uri=uri):
            raise CommandError("Spotify (Soloist) is not connected")
        await self._refresh_queue()
        return False, reauth

    async def _refresh_queue(self) -> None:
        """A track was added: ask Soloist for its queue again (debounced), so the QUEUE screen shows what Soloist will play."""
        fn = getattr(self.spotify, "request_queue", None)
        if fn is not None:
            await fn()

    def _spawn_task(self, coro) -> asyncio.Task:
        t = asyncio.get_running_loop().create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg_done)
        return t

    async def _play_uri(self, uri: str, *, shuffle: bool | None, action: str, offset: dict | None = None,
                        fallback_offset: dict | None = None, soloist_fallback: bool = True, **extra: Any) -> dict:
        """Play `uri` (a context, or a track alone) through the Web API, else Soloist `play` (context only, no offset)."""
        await self._spotify_play(uri, dry=True)
        await self.activity()
        self.queue_feed.cancel()                  # play now / from here / queue jump supersedes tracks still waiting to be added
        await self._select_source("spotify")
        is_track = uri.startswith(("spotify:track:", "spotify:episode:"))
        kw: dict = {"uris": [uri]} if is_track else {"context_uri": uri}
        if not is_track:
            kw.update(offset=offset, fallback_offset=fallback_offset)
        done, reauth = await self._web_player("play", lambda w, d: w.play(d, shuffle=shuffle, **kw))
        if not done and not soloist_fallback:
            raise CommandError("SPOTIFY DID NOT ACCEPT THAT" if self.spotify_web.signed_in else "NEEDS SPOTIFY SIGN-IN")
        if not done:
            await self.spotify.send("play", uri=uri)
            if shuffle is not None:
                await self.spotify.send("set_shuffle", enabled=shuffle)
        if not is_track:
            self._touch_context(uri)
        out = {"action": action, **extra}
        if reauth:
            out["needs_reauth"] = True
        return out

    async def _queue_uris(self, uri: str) -> tuple[list[str], bool]:
        if uri.startswith("spotify:track:") or uri.startswith("spotify:episode:"):
            return [uri], False
        if not SPOTIFY_CONTEXT.match(uri):
            raise CommandError("only tracks, albums and playlists can be queued")
        out: list[str] = []
        offset, capped = 0, False
        while True:
            page = await self.browse.open(uri, offset)
            for it in page.get("items") or []:
                if it.get("type") != "track" or not it.get("uri") or it.get("unplayable"):
                    continue
                if len(out) >= QUEUE_CAP:
                    capped = True
                    break
                out.append(it["uri"])
            nxt = page.get("next_offset")
            if capped or nxt is None or nxt <= offset:
                break
            if len(out) >= QUEUE_CAP:                 # more pages exist and we are full
                capped = True
                break
            offset = nxt
        return out, capped

    async def _play_from_here(self, a: dict) -> dict:
        """PLAY FROM HERE inside a Spotify album/playlist: shuffle off, then play the context with offset {uri: track}
        (fallback {position: index} when the uri is not in the context, e.g. a relinked track). When the context is not an
        album/playlist the track is played alone. Without the Web API only the context starts (Soloist cannot take an offset)."""
        ctx, track = a.get("path") or a.get("uri"), a.get("from_item_id")
        track = play_uri(track)
        index = a.get("index")
        index = index if isinstance(index, int) and not isinstance(index, bool) and index >= 0 else None
        if not isinstance(ctx, str) or not SPOTIFY_CONTEXT.match(ctx):
            r = await self._play_uri(track, shuffle=None, action="from_here", mode="alone")
            return r
        following = self._following_uris(a.get("following"))
        if following and a.get("order") == "reverse":
            return await self._play_then_queue(track, following, mode="order")       # the shell shows the list reversed: play what it shows
        if not following:
            return await self._play_uri(ctx, shuffle=False, action="from_here", mode="context", offset={"uri": track},
                                        fallback_offset={"position": index} if index is not None else None)
        try:
            return await self._play_uri(ctx, shuffle=False, action="from_here", mode="context", offset={"uri": track},
                                        fallback_offset={"position": index} if index is not None else None, soloist_fallback=False)
        except CommandError:                      # no Web API: Soloist cannot start a context at a track, so the track + the ones after it
            return await self._play_then_queue(track, following, mode="order")

    @staticmethod
    def _following_uris(raw: Any) -> list[str]:
        """The tracks shown after the chosen one (the shell sends them in its display order): spotify tracks only, at most QUEUE_CAP."""
        if not isinstance(raw, list):
            return []
        return [u for u in raw if isinstance(u, str) and SPOTIFY_TRACK.match(u)][:QUEUE_CAP]

    async def _play_then_queue(self, track: str, following: list[str], *, mode: str) -> dict:
        """Play `track` alone, then queue `following` behind it in the given order (the list as shown, e.g. reversed)."""
        r = await self._play_uri(track, shuffle=False, action="from_here", mode=mode)
        self.queue_feed.submit(following, None)
        return {**r, "queued": len(following)}

    async def _spotify_account_cmd(self, cmd: str, a: dict) -> Any:
        web = self.spotify_web
        if cmd == "spotify.auth_status":
            if web.signed_in and not web.display_name:
                try:
                    await web.me()
                except SpotifyApiError as e:
                    log.info("spotify.auth_status: /me failed: %s", e)
            return web.status()
        if cmd == "spotify.login":
            try:
                web.config()                       # fail early with a readable message when spotify.env is missing
            except SpotifyApiError as e:
                raise CommandError(str(e)) from e
            await self.activity()
            await self._desktop("close_login")      # a stale sign-in window would only be focused, not reloaded
            if not await self._desktop("open_login"):
                self.notice("SIGN-IN WINDOW DID NOT OPEN")
            return None
        if cmd == "spotify.logout":
            web.logout()
            return None
        raise CommandError("unknown command {cmd}", cmd=cmd)

    async def spotify_callback(self, state: str | None, code: str | None, error: str | None) -> tuple[bool, str]:
        """The OAuth redirect landed on /spotify/callback. Returns (ok, message for the page); then closes the window."""
        try:
            if error:
                raise SpotifyApiError(f"Spotify said: {error}")
            await self.spotify_web.finish_login(state, code)
            ok, msg = True, "Signed in"
        except SpotifyApiError as e:
            log.warning("spotify sign-in failed: %s", e)
            ok, msg = False, str(e)
        if not ok:
            self.notice("SPOTIFY SIGN-IN FAILED")
        self._spawn(self._after_login(ok))
        return ok, msg

    async def _after_login(self, ok: bool) -> None:
        await asyncio.sleep(self.login_close_delay_s if ok else self.login_close_delay_s * 4)      # let the page render its message first
        await self._desktop("close_login")
        await self.app_home()

    async def _bounded(self, what: str, coro) -> None:
        """Poweroff steps are best effort: a failure or a hang must not stop the power-off."""
        try:
            await asyncio.wait_for(coro, self.poweroff_step_timeout_s)
        except Exception as e:                      # includes TimeoutError
            log.warning("poweroff: %s failed (%r)", what, e)

    async def restart_backend(self) -> None:
        """Reply first, then stop the process after a short delay; systemd brings it back (the shell reconnects)."""
        log.warning("backend restart requested")

        async def later():
            await asyncio.sleep(self.restart_delay_s)
            await self._restart()
        self._spawn(later())

    async def poweroff(self, reboot: bool = False) -> None:
        log.warning("%s requested", "reboot" if reboot else "poweroff")
        try:
            await self._bounded("mute", self.camilla.set_main_mute(True))
            await self._bounded("pause", self.mpd.command("pause"))
            await self._bounded("save state", self.writer.flush(self._persisted()))
            await self._bounded("save settings", self.flush_settings())
        finally:
            await (self._reboot() if reboot else self._poweroff())

    # ------------------------------------------------------------ settings
    async def set_setting(self, key: str, value: Any) -> str:
        level = settings.stage_value(self._user, key, value, origin="ui")
        if key in DSP_DIP_KEYS:
            self._dip_pending = True
        await self.after_setting(key)
        return level

    async def set_extra_output(self, a: dict) -> dict:
        """outputs.set_extra {name, device, channels[, source, trim_db, delay_ms, mute]}: map (or change) an extra speaker output on a
        registered USB card; `source` (mains | sub | headphones, default mains) is the fixed signal it carries a copy of. Unspecified fields of an existing output keep their value. Validated by the settings system (the
        `outputs.extra` check) plus: the device is a registered non-primary card, its channels exist, no channel is used twice."""
        name = a["name"]
        cur = self.cfg["outputs"]["extra"].get(name)
        new = {"device": a.get("device", cur["device"] if cur else None), "channels": a.get("channels", cur["channels"] if cur else None),
               "trim_db": a.get("trim_db", cur["trim_db"] if cur else 0.0), "delay_ms": a.get("delay_ms", cur["delay_ms"] if cur else 0.0),
               "mute": a.get("mute", cur["mute"] if cur else False),
               "source": a.get("source", cur.get("source", "mains") if cur else "mains")}
        if new["source"] not in settings.EXTRA_SOURCES:
            raise CommandError("source must be one of {list}", list=str(list(settings.EXTRA_SOURCES)))
        if new["device"] is None or new["channels"] is None:
            raise CommandError("outputs.set_extra needs device and channels for a new output")
        if "trim_db" in new and isinstance(new["trim_db"], int) and not isinstance(new["trim_db"], bool):
            new["trim_db"] = float(new["trim_db"])
        if isinstance(new["delay_ms"], int) and not isinstance(new["delay_ms"], bool):
            new["delay_ms"] = float(new["delay_ms"])
        dev = self.cfg["devices"].get(new["device"])
        if dev is None:
            raise CommandError("{device} is not a known device (plug the card in once so it is registered)", device=repr(new["device"]))
        if dev["role"] == "primary":
            raise CommandError("extra outputs go to other cards than the primary; use the fixed outputs for the primary")
        if isinstance(new["channels"], list) and new["channels"] and max(new["channels"]) >= int(dev["channels"]):
            raise CommandError("{name} has {n} output channel(s)", name=dev["name"], n=dev["channels"])
        extra = copy.deepcopy(self.cfg["outputs"]["extra"])
        extra[name] = new
        trial = copy.deepcopy(self.cfg)
        trial["outputs"]["extra"] = extra
        staged = copy.deepcopy(self._user)
        settings.stage_value(staged, "outputs.extra", extra, origin="cli")          # raises SettingsError -> CommandError
        try:
            camilla_gen.layout(settings.deep_merge(self._defaults, staged), set(camilla_gen.extra_devices(trial)))
        except ValueError as e:
            raise CommandError(str(e)) from e
        self._user = staged
        await self.after_setting("outputs.extra")
        return {"name": name, "output": new}

    async def remove_extra_output(self, name: str) -> dict:
        extra = copy.deepcopy(self.cfg["outputs"]["extra"])
        if name not in extra:
            raise CommandError("no extra output {name}", name=repr(name))
        del extra[name]
        staged = copy.deepcopy(self._user)
        settings.stage_value(staged, "outputs.extra", extra, origin="cli")
        self._user = staged
        await self.after_setting("outputs.extra")
        return {"name": name}

    async def set_preset(self, name: str) -> str:
        presets = self.cfg["dsp"]["presets"]
        if name not in presets:
            raise CommandError("unknown preset {name}", name=repr(name))
        p = presets[name]
        staged = copy.deepcopy(self._user)             # all or nothing, one persist for the whole preset
        for key, value in (("dsp.bands", p["bands"]), ("dsp.bass_db", p["bass_db"]),
                           ("dsp.treble_db", p["treble_db"]), ("dsp.preset", name)):
            settings.stage_value(staged, key, value)
        self._user = staged
        self._dip_pending = True
        await self.after_setting("dsp.preset")
        return "live"

    # ---- user presets: {bands, bass_db, treble_db} under dsp.presets (balance and the sub block are NOT part of a preset)
    def builtin_presets(self) -> list[str]:
        return list(self._defaults["dsp"]["presets"])

    def user_presets(self) -> list[str]:
        builtin = set(self.builtin_presets())
        return [n for n in self.cfg["dsp"]["presets"] if n not in builtin]

    def _stage_user_presets(self, presets: dict, preset_name: str) -> None:
        """All or nothing: stage dsp.presets (user ones only; the built-ins stay in defaults.json) and dsp.preset on a
        copy of the overrides, validate both, then swap it in."""
        staged = copy.deepcopy(self._user)
        if presets:
            settings.stage_value(staged, "dsp.presets", presets, origin="cli")
        else:
            settings.clear_value(staged, "dsp.presets")           # no saved presets: no override left in settings.json
        settings.stage_value(staged, "dsp.preset", preset_name, origin="cli")
        self._user = staged

    async def save_preset(self, raw: Any) -> dict:
        name = settings.normalize_preset_name(raw)
        if name.lower() in {n.lower() for n in self.builtin_presets()} | {n.lower() for n in SWEDISH_PRESET_NAMES}:
            raise CommandError("{name} is a built-in preset and cannot be overwritten", name=name)
        mine = {n: copy.deepcopy(self.cfg["dsp"]["presets"][n]) for n in self.user_presets()}
        if name not in mine and len(mine) >= MAX_USER_PRESETS:
            raise CommandError("at most {n} saved presets", n=MAX_USER_PRESETS)
        d = self.cfg["dsp"]
        replaced = name in mine
        mine[name] = {"bands": copy.deepcopy(d["bands"]), "bass_db": d["bass_db"], "treble_db": d["treble_db"]}
        self._stage_user_presets(mine, name)
        await self.after_setting("dsp.presets")
        return {"name": name, "replaced": replaced}

    async def delete_preset(self, raw: Any) -> dict:
        name = settings.normalize_preset_name(raw)
        if name.lower() in {n.lower() for n in self.builtin_presets()}:
            raise CommandError("{name} is a built-in preset and cannot be deleted", name=name)
        if name not in self.user_presets():
            raise CommandError("unknown preset {name}", name=repr(name))
        mine = {n: copy.deepcopy(self.cfg["dsp"]["presets"][n]) for n in self.user_presets() if n != name}
        cur = self.cfg["dsp"]["preset"]
        self._stage_user_presets(mine, "custom" if cur == name else cur)
        await self.after_setting("dsp.presets")
        return {"name": name}

    async def reset_clip(self) -> None:
        await self.camilla.reset_clipped()
        self.clip_count, self.clip_last_at, self._clip_until = 0, None, 0.0
        self.clipped_total = 0
        self.changed()

    def _refresh_cfg(self) -> None:
        self.cfg = settings.deep_merge(self._defaults, self._user)

    def _sync_preset_name(self) -> None:
        """Editing bands/shelves by hand makes the preset 'custom' (or a preset it now equals)."""
        d = self.cfg["dsp"]
        current = {"bands": d["bands"], "bass_db": d["bass_db"], "treble_db": d["treble_db"]}
        name = next((n for n, p in d["presets"].items() if p == current), "custom")
        if name != d["preset"]:
            settings.stage_value(self._user, "dsp.preset", name, origin="cli")
            self._refresh_cfg()

    async def after_setting(self, key: str) -> None:
        self._refresh_cfg()
        if key in ("dsp.bands", "dsp.bass_db", "dsp.treble_db"):
            self._sync_preset_name()
        if key == "usb.inputs":
            await self.usb.inputs_changed()
        elif key.startswith("usb."):
            await self.usb.settings_changed(key)
        if key == "bluetooth.device_name" and self.bluetooth is not None:
            await self.bluetooth.apply_settings()                  # the adapter alias changes live
        if key.startswith("display."):
            await self.dispatch_idle(self.idle.configure(self._idle_cfg()))
            await self._apply_display()                            # display.blank_mode can change while the screen is off
        if key in ("audio.max_volume_db", "audio.min_volume_db", "headphones.volume_cap_db"):
            self.volume.reclamp()
            await self.apply_levels()
            self.save_state()
        if key.startswith(DSP_KEYS) and key not in INSTALL_KEYS:
            self.schedule_dsp()
        self._settings_changed()
        await self._send_all({"type": "settings", "data": self.settings_payload()})
        self.changed()
