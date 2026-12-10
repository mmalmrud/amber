"""YouTube source: yt-dlp for search, mpv for playback (video in a sway window, or audio only), controlled over mpv's IPC socket.

Pieces
    parse_search / format_for / mpv_args   pure helpers (unit-tested)
    MpvIpc                                 JSON-lines client of mpv's --input-ipc-server socket (commands + property events)
    YoutubeService                         search, the mpv process, transport, `now`, the queue (= mpv's playlist), the video window
    YoutubeProvider                        browse/search data for the shared BrowseHub ("youtube:home", "youtube:search")
    YoutubeQueue                           queue provider for the QUEUE screen (QueueHub)
    MockYoutube                            canned results for --mock-hw (no binaries)

Everything external is injectable (the yt-dlp runner, the mpv spawner, the socket connector, the desktop), so tests use a fake
yt-dlp JSON output and a fake mpv socket.

Uris: "youtube:video:<11 char id>". Search rows carry the deterministic i.ytimg.com thumbnail of the id.
mpv runs on demand and quits on stop (so its window is gone with it). One mpv process holds the whole queue as its playlist; each
playlist entry carries its own per-file options (ytdl-format, vid=no for audio only), so a queue can mix video and audio entries.
Volume is NOT mpv's: it stays at 100 and the real volume lives in CamillaDSP like for every other source.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from amber.backend.browse import BrowseError, make_page
from amber.backend.queue import QueueError, make_queue

log = logging.getLogger("amber.youtube")

PAGE = 10
SEARCH_MAX = 50                       # yt-dlp has no offset: page N asks for N*PAGE results and slices
SEARCH_TIMEOUT_S = 25.0
CONNECT_TIMEOUT_S = 6.0
CMD_TIMEOUT_S = 6.0
DRIFT_S = 1.5                         # time-pos jumps further than this from the extrapolated position count as a seek
WINDOW_APP_ID = "amber-mpv"
SINK = "pipewire/amber_loopback"
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
VIDEO_URI = re.compile(r"^youtube:video:([A-Za-z0-9_-]{11})$")
WATCH_ID = re.compile(r"[?&]v=([A-Za-z0-9_-]{11})")
MAX_HEIGHTS = (480, 540, 720)
OBSERVED = ("pause", "duration", "time-pos", "media-title", "playlist-pos", "path", "idle-active", "vo-configured", "playlist-count")


# Touch controls inside mpv's window. mpv cannot draw web UI, so a tap (a left click under sway) sends `script-message amber-tap` over the IPC
# socket; the backend draws an amber-on-black bar with osd-overlay and hit-tests the next tap with mouse-pos. Virtual overlay resolution:
RES_X, RES_Y, OVERLAY_ID = 1280, 720, 61
BAR_TOP = 590
BUTTONS = (("home", 40, 420), ("play", 450, 830), ("stop", 860, 1240))      # name, x0, x1 (y BAR_Y0..BAR_Y1 inside the bar)
BAR_Y0, BAR_Y1 = 610, 700
BINDINGS = (("MBTN_LEFT", "amber-tap"), ("MBTN_LEFT_DBL", "amber-home"), ("ESC", "amber-home"), ("BS", "amber-home"),
            ("MBTN_BACK", "amber-home"), ("XF86_BACK", "amber-home"))
STALL_S = 8.0                                                                # unpaused and time-pos frozen this long: the stream died (an expired googlevideo URL, a dropped connection)
STALL_RETRIES = 2                                                            # reloads per entry before giving up with STREAM STALLED
RELOAD_AFTER_PAUSE_S = 60.0                                                  # resuming after a pause longer than this reloads first (the stream URL may have expired)
STALL_TEXT = "STREAM STALLED"
BAR_S = 4.0                                                                  # how long the bar stays after the last tap
AMBER = "&H00B0FF&"                                                          # #FFB000 as ASS BGR


def bar_ass(playing: bool) -> str:
    """ASS events of the bar: a black strip and three amber outlined buttons HOME / PLAY|PAUSE / STOP."""
    h = RES_Y - BAR_TOP
    out = [f"{{\\an7\\pos(0,{BAR_TOP})\\1c&H000000&\\bord0\\p1}}m 0 0 l {RES_X} 0 l {RES_X} {h} l 0 {h}{{\\p0}}"]
    labels = {"home": "HOME", "play": "PAUSE" if playing else "PLAY", "stop": "STOP"}
    for name, x0, x1 in BUTTONS:
        out.append(f"{{\\an7\\pos(0,0)\\1a&HFF&\\3c{AMBER}\\bord5\\p1}}m {x0} {BAR_Y0} l {x1} {BAR_Y0} l {x1} {BAR_Y1} l {x0} {BAR_Y1}{{\\p0}}")
        out.append(f"{{\\an5\\pos({(x0 + x1) // 2},{(BAR_Y0 + BAR_Y1) // 2})\\1c{AMBER}\\bord0\\b1\\fs60}}{labels[name]}")
    return "\n".join(out)


def hit_button(x: float, y: float, w: float, h: float) -> str | None:
    """Which bar part a tap at pixel (x, y) of a w x h window hits: 'home' | 'play' | 'stop', 'bar' (the strip between buttons), None (the video)."""
    if not w or not h:
        return None
    fx, fy = x / w * RES_X, y / h * RES_Y
    if fy < BAR_TOP:
        return None
    for name, x0, x1 in BUTTONS:
        if x0 <= fx <= x1:
            return name
    return "bar"


class YoutubeError(Exception):
    pass


def watch_url(vid: str) -> str:
    return f"https://www.youtube.com/watch?v={vid}"


def thumb_url(vid: str) -> str:
    return f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"


def watch_uri(uri: Any) -> str:
    """Validated "youtube:video:<id>" (BrowseError otherwise)."""
    video_id(uri)
    return uri


def video_id(uri: str) -> str:
    m = VIDEO_URI.match(uri) if isinstance(uri, str) else None
    if not m:
        raise BrowseError(f"not playable: {uri!r}")
    return m.group(1)


def format_for(max_height: int, audio_only: bool) -> str:
    """yt-dlp format selection. The Pi 5 has no H.264 hardware decoder: VP9/AV1 up to max_height first (software decode of 720p
    is fine), then any video up to max_height, then the best single stream under it, finally whatever there is."""
    if audio_only:
        return "bestaudio/best"
    h = int(max_height)
    return (f"bestvideo[height<=?{h}][vcodec~='^(vp0?9|av01)']+bestaudio/bestvideo[height<=?{h}]+bestaudio/best[height<=?{h}]/best")


def parse_search(out: str) -> list[dict]:
    """`yt-dlp --flat-playlist -J ytsearchN:...` output -> browse Items (non-videos and malformed entries are dropped)."""
    try:
        data = json.loads(out)
    except ValueError as e:
        raise YoutubeError("YT-DLP RETURNED NO JSON") from e
    items = []
    for e in (data.get("entries") or []) if isinstance(data, dict) else []:
        if not isinstance(e, dict) or not isinstance(e.get("id"), str) or not VIDEO_ID.match(e["id"]):
            continue
        dur = e.get("duration")
        items.append({"id": f"youtube:video:{e['id']}", "uri": f"youtube:video:{e['id']}", "type": "track", "kind": "video",
                      "name": str(e.get("title") or ""), "subtitle": str(e.get("channel") or e.get("uploader") or ""),
                      "image": thumb_url(e["id"]), "duration_ms": int(dur * 1000) if isinstance(dur, (int, float)) and dur > 0 else None,
                      "browsable": False, "playable": True})
    return items


def mpv_args(mpv: str, sock: str, ytdlp: str | None, max_height: int) -> list[str]:
    return [mpv, "--idle=yes", "--no-terminal", f"--input-ipc-server={sock}", "--ao=pipewire", f"--audio-device={SINK}",
            "--audio-client-name=amber-youtube", "--volume=100", "--audio-channels=stereo", "--fullscreen", f"--wayland-app-id={WINDOW_APP_ID}",
            "--profile=fast", "--osc=no", "--osd-level=0", "--cursor-autohide=500", "--no-input-default-bindings", "--keep-open=no",
            "--audio-display=no", "--ytdl-raw-options=js-runtimes=node", f"--ytdl-format={format_for(max_height, False)}",
            *([f"--script-opts=ytdl_hook-ytdl_path={ytdlp}"] if ytdlp else [])]


def _runtime_dir() -> Path:
    """XDG_RUNTIME_DIR (0700, per user); without it a private per-user directory, never a bare /tmp path another user could squat."""
    rt = os.environ.get("XDG_RUNTIME_DIR")
    if rt and Path(rt).is_dir():
        return Path(rt)
    d = Path("/tmp") / f"amber-{os.getuid()}"
    d.mkdir(mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def find_ytdlp() -> str | None:
    """yt-dlp from the app venv (pinned in deps/requirements.txt), else the PATH."""
    cand = Path(sys.executable).parent / "yt-dlp"
    return str(cand) if cand.is_file() else shutil.which("yt-dlp")


async def real_run(*args: str, timeout: float = SEARCH_TIMEOUT_S) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise YoutubeError("YOUTUBE SEARCH TIMED OUT") from None
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


class MpvIpc:
    """mpv JSON IPC over a unix socket: `command()` awaits the matching reply, events go to `on_event`, `on_close` runs when the socket ends."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, on_event: Callable[[dict], None], on_close: Callable[[], None]):
        self.reader, self.writer, self.on_event, self.on_close = reader, writer, on_event, on_close
        self._id = 0
        self._wait: dict[int, asyncio.Future] = {}
        self._task = asyncio.get_running_loop().create_task(self._read())

    async def _read(self) -> None:
        try:
            while True:
                line = await self.reader.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and "request_id" in msg and msg["request_id"] in self._wait:
                    fut = self._wait.pop(msg["request_id"])
                    if not fut.done():
                        fut.set_result(msg)
                elif isinstance(msg, dict) and "event" in msg:
                    try:
                        self.on_event(msg)
                    except Exception:
                        log.exception("mpv event handler failed")
        except (ConnectionError, OSError):
            pass
        finally:
            for fut in self._wait.values():
                if not fut.done():
                    fut.set_exception(YoutubeError("mpv closed"))
            self._wait.clear()
            self.on_close()

    async def command(self, *args: Any) -> Any:
        self._id += 1
        rid = self._id
        fut = asyncio.get_running_loop().create_future()
        self._wait[rid] = fut
        try:
            self.writer.write(json.dumps({"command": list(args), "request_id": rid}).encode() + b"\n")
            await self.writer.drain()
            msg = await asyncio.wait_for(fut, CMD_TIMEOUT_S)
        except (ConnectionError, OSError, asyncio.TimeoutError) as e:
            self._wait.pop(rid, None)
            raise YoutubeError(f"mpv: {type(e).__name__}") from e
        if msg.get("error") != "success":
            raise YoutubeError(f"mpv {args[0]}: {msg.get('error')}")
        return msg.get("data")

    async def close(self) -> None:
        self._task.cancel()
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:
            pass


def _opts(**kv: str) -> str:
    """loadfile option string: every value is length-quoted (%n%value) because yt-dlp formats contain commas and brackets."""
    return ",".join(f"{k}=%{len(v.encode())}%{v}" for k, v in kv.items())


class YoutubeService:
    def __init__(self, cfg: Callable[[], dict], *, on_change: Callable[[], None] | None = None, desktop: Any = None,
                 ytdlp: str | None = None, mpv: str | None = None, sock: str | None = None,
                 run: Callable[..., Awaitable[tuple[int, str, str]]] | None = None,
                 spawn: Callable[..., Awaitable[Any]] | None = None, connect: Callable[[str], Awaitable[tuple]] | None = None,
                 wall: Callable[[], float] = time.time, clock: Callable[[], float] = time.monotonic):
        self.cfg, self.on_change, self.desktop = cfg, on_change or (lambda: None), desktop
        self.ytdlp = ytdlp if ytdlp is not None else find_ytdlp()
        self.mpv = mpv if mpv is not None else shutil.which("mpv")
        self.sock = sock or str(_runtime_dir() / "amber-mpv.sock")
        self._run = run or real_run
        self._spawn = spawn or asyncio.create_subprocess_exec
        self._connect = connect or asyncio.open_unix_connection
        self.wall, self.clock = wall, clock
        self.proc: Any = None
        self.ipc: MpvIpc | None = None
        self.meta: dict[str, dict] = {}                 # video id -> {title, channel, duration, audio} (search results and what was queued)
        self.props: dict[str, Any] = {}
        self._pos, self._pos_at = 0.0, 0.0
        self._lock = asyncio.Lock()
        self._video_shown = False
        self._hidden = False                            # HOME turned the video off (vid=no): kept across playlist entries until SHOW VIDEO / a new PLAY
        self._tasks: set[asyncio.Task] = set()
        self.on_home: Callable[[], Awaitable] | None = None   # the controller's app.home (hide the video, refocus the shell)
        self.on_stop: Callable[[], Awaitable] | None = None   # STOP in the bar: quit mpv and go home
        self.on_gone: Callable[[], Awaitable] | None = None   # mpv's window disappeared (exit, crash, stop, end of video): refocus the shell
        self.gone_delay = 0.4                                  # a video -> video change may unmap the window for a moment
        self.on_error: Callable[[str], Any] | None = None     # a toast for the user (the controller's)
        self.watch_s, self.stall_s = 1.0, STALL_S
        self.error: str | None = None                          # STREAM STALLED after the retries; cleared by the next play, transport or progress
        self._last_adv = 0.0                                   # clock of the last time-pos change or unpause: stall detection
        self._started = False                                  # time-pos has moved since this entry (re)loaded
        self._paused_at: float | None = None
        self._retries: dict[str, int] = {}
        self._good: dict[str, float] = {}                      # video id -> last good position: reloads of one entry all return here
        self._floor: float | None = None                       # while reloading: positions below this (mpv reports 0 or nothing first) are not "progress"
        self._stall_pos = 0.0                                  # where STREAM STALLED was declared: only real progress past it clears the error
        self._resume_at: float | None = None                   # seek here when the reloaded entry reports file-loaded
        self._watch_task: asyncio.Task | None = None
        self.bar_s = BAR_S
        self._bar = False
        self._bar_timer: asyncio.TimerHandle | None = None

    # ------------------------------------------------------------ settings
    def _yt(self) -> dict:
        return self.cfg().get("youtube") or {}

    def default_audio(self) -> bool:
        return self._yt().get("default_mode") == "audio"

    def max_height(self) -> int:
        h = self._yt().get("max_height")
        return h if h in MAX_HEIGHTS else 720

    def available(self) -> bool:
        return bool(self.ytdlp and self.mpv)

    def state(self) -> dict:
        return {"available": self.available(), "running": self.running, "video": self.video_active(), "video_hidden": self.video_hidden(), "error": self.error}

    # ------------------------------------------------------------ search
    async def search(self, q: str, offset: int = 0) -> tuple[list[dict], int | None]:
        """One page of results (PAGE items from `offset`) and the next offset (None at the end or at SEARCH_MAX)."""
        q = " ".join((q or "").split())[:120]
        if not q:
            return [], None
        if not self.ytdlp:
            raise YoutubeError("YT-DLP NOT INSTALLED")
        want = min(offset + PAGE, SEARCH_MAX)
        if offset >= want:
            return [], None
        rc, out, err = await self._run(self.ytdlp, "--flat-playlist", "-J", "--no-warnings", "--no-playlist", "--js-runtimes", "node", "--socket-timeout", "10",
                                       f"ytsearch{want}:{q}", timeout=SEARCH_TIMEOUT_S)
        if rc != 0:
            log.warning("yt-dlp search failed (%s): %s", rc, err.strip()[-300:])
            raise YoutubeError("YT-DLP FAILED: UPDATE IT (DEPS/REQUIREMENTS.TXT)" if "ERROR" in err else "YOUTUBE SEARCH FAILED")
        items = parse_search(out)
        for it in items:
            self.meta[it["uri"][len("youtube:video:"):]] = {"title": it["name"], "channel": it["subtitle"], "duration": (it["duration_ms"] or 0) / 1000}
        if len(self.meta) > 600:
            for k in list(self.meta)[:200]:
                self.meta.pop(k, None)
        page = items[offset:want]
        nxt = want if len(items) >= want and want < SEARCH_MAX else None
        return page, nxt

    # ------------------------------------------------------------ mpv process
    @property
    def running(self) -> bool:
        return self.ipc is not None and self.proc is not None and self.proc.returncode is None

    async def _ensure(self) -> None:
        async with self._lock:
            if self.running:
                return
            if not self.available():
                raise YoutubeError("MPV OR YT-DLP NOT INSTALLED")
            await self._reap()
            try:
                os.unlink(self.sock)
            except FileNotFoundError:
                pass
            env = None
            try:
                env = self.desktop.player_env() if self.desktop is not None and hasattr(self.desktop, "player_env") else None
            except Exception:
                log.exception("player_env failed")
            self.proc = await self._spawn(*mpv_args(self.mpv, self.sock, self.ytdlp, self.max_height()), env=env,
                                          stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            end = self.clock() + CONNECT_TIMEOUT_S
            while True:
                try:
                    r, w = await self._connect(self.sock)
                    break
                except (FileNotFoundError, ConnectionError, OSError):
                    if self.proc.returncode is not None or self.clock() > end:
                        await self._reap()
                        raise YoutubeError("MPV DID NOT START") from None
                    await asyncio.sleep(0.1)
            self.props = {}
            self._video_shown = False
            self._pos = self._pos_at = 0.0
            ipc = self.ipc = MpvIpc(r, w, self._event, lambda: self._closed(ipc))
            try:
                for i, name in enumerate(OBSERVED, 1):
                    await ipc.command("observe_property", i, name)
                for key, msg in BINDINGS:                              # touch and keys of the video window (a key name this mpv lacks is skipped)
                    try:
                        await ipc.command("keybind", key, f"script-message {msg}")
                    except YoutubeError:
                        log.debug("mpv has no key %s", key)
            except YoutubeError:
                await self._reap()
                raise YoutubeError("MPV DID NOT START") from None
            self._retries.clear()
            self.error = self._paused_at = self._resume_at = self._floor = None
            self._good.clear()
            self._started = False
            if self._watch_task is None or self._watch_task.done():
                self._watch_task = asyncio.get_running_loop().create_task(self._watch())

    async def _reap(self) -> None:
        proc, self.proc = self.proc, None
        ipc, self.ipc = self.ipc, None
        if ipc is not None:
            await ipc.close()
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), 2.0)
            except asyncio.TimeoutError:
                pass

    def _closed(self, ipc: MpvIpc) -> None:
        """The IPC socket of `ipc` ended: mpv quit or crashed. A late close of an older connection must not clear a newer one."""
        if self.ipc is not ipc:
            return
        log.info("mpv ended")
        self._window_gone()
        self.ipc = None
        self.props = {}
        self._video_shown = self._hidden = self._bar = False
        self._cancel_bar_timer()
        self.on_change()

    def _take_window(self) -> bool:
        """True once per window: was mpv's video window on screen (or about to be)? Clears the flags, so every path can ask and only one acts."""
        shown = self._video_shown or bool(self.props.get("vo-configured"))
        self._video_shown = False
        self.props["vo-configured"] = False
        return shown

    async def _refocus(self) -> None:
        log.info("mpv window gone: refocusing the shell")
        if self.on_gone is not None:
            try:
                await self.on_gone()
            except Exception:
                log.exception("could not refocus the shell")

    def _window_gone(self) -> None:
        """mpv ended or its window went away while it was on screen: sway would stay on the empty app workspace (black panel)."""
        if self._take_window():
            self._spawn_task(self._refocus())

    def _window_gone_later(self) -> None:
        async def check() -> None:
            await asyncio.sleep(self.gone_delay)
            if not self.props.get("vo-configured") and self._video_shown:       # still no video window after the grace time
                self._window_gone()
        self._spawn_task(check())

    def _spawn_task(self, coro: Awaitable) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    def _event(self, msg: dict) -> None:
        ev = msg.get("event")
        if ev == "property-change":
            name, val = msg.get("name"), msg.get("data")
            if name == "time-pos":
                if isinstance(val, (int, float)):
                    if val != self._pos:
                        self._last_adv, self._started = self.clock(), True
                    if self._floor is not None and val >= self._floor - 2:
                        self._floor = None                         # the seek of the reload landed: normal bookkeeping again
                    if self._floor is None:
                        vid = self._current_id()
                        if vid and val > 0:
                            self._good[vid] = float(val)
                        if self.error and val > self._stall_pos + 2:
                            self.error = None                      # real progress past where it stalled (not the reloads' first frames at 0)
                            self.on_change()
                    if self._floor is not None:
                        return                                     # still before the saved position: NOW keeps showing it
                    expect = self._pos + (self.clock() - self._pos_at if self._playing() else 0.0)
                    jumped = abs(val - expect) > DRIFT_S
                    self._pos, self._pos_at = float(val), self.clock()
                    if jumped:
                        self.on_change()
                return
            self.props[name] = val
            if name == "pause":
                if val:
                    self._paused_at = self.clock()
                else:
                    self._last_adv = self.clock()                # the stall clock starts at the unpause
            if name == "path":
                self._started = False
                self._last_adv = self.clock()
            if name == "vo-configured" and val:
                self._spawn_task(self._show_window())
            if name == "vo-configured" and not val and self._video_shown:       # the window unmapped by itself (end of the video, an audio-only entry)
                self._window_gone_later()
            if name == "path" and val is None and self._floor is None:       # (while reloading the saved position stays)
                self._pos, self._pos_at = 0.0, self.clock()
            if name == "path" and val and self._hidden and self.ipc is not None:       # the next entry would bring the window back: keep it off
                self._spawn_task(self.ipc.command("set_property", "vid", "no"))
            self.on_change()
        elif ev == "file-loaded" and self._resume_at is not None:
            pos, self._resume_at = self._resume_at, None
            if pos > 1.0:
                self._spawn_task(self._seek_back(pos))
        elif ev in ("seek", "playback-restart"):
            self._spawn_task(self._resync_pos())
        elif ev == "client-message":
            args = msg.get("args") or []
            if args[:1] == ["amber-tap"]:
                self._spawn_task(self._tap())
            elif args[:1] == ["amber-home"]:
                self._spawn_task(self._go_home())

    # ------------------------------------------------------------ touch bar (osd-overlay drawn by mpv)
    def _cancel_bar_timer(self) -> None:
        if self._bar_timer is not None:
            self._bar_timer.cancel()
            self._bar_timer = None

    async def _draw_bar(self) -> None:
        ipc = self.ipc
        if ipc is None:
            return
        self._cancel_bar_timer()
        self._bar = True
        await ipc.command("osd-overlay", OVERLAY_ID, "ass-events", bar_ass(self._playing()), RES_X, RES_Y)
        self._bar_timer = asyncio.get_running_loop().call_later(self.bar_s, lambda: self._spawn_task(self._hide_bar()))

    async def _hide_bar(self) -> None:
        self._cancel_bar_timer()
        was, self._bar = self._bar, False
        if was and self.ipc is not None:
            try:
                await self.ipc.command("osd-overlay", OVERLAY_ID, "none", "", RES_X, RES_Y)
            except YoutubeError:
                pass

    async def _tap(self) -> None:
        """A tap on the video: the first one shows the bar, the next ones press its buttons (a tap beside them hides it)."""
        ipc = self.ipc
        if ipc is None:
            return
        try:
            if not self._bar:
                await self._draw_bar()
                return
            pos = await ipc.command("get_property", "mouse-pos") or {}
            dim = await ipc.command("get_property", "osd-dimensions") or {}
            hit = hit_button(float(pos.get("x", 0)), float(pos.get("y", 0)), float(dim.get("w", 0)), float(dim.get("h", 0)))
            if hit == "home":
                await self._go_home()
            elif hit == "stop":
                await self._hide_bar()
                if self.on_stop is not None:
                    await self.on_stop()
                else:
                    await self.stop()
            elif hit == "play":
                await self.transport("toggle")
                await asyncio.sleep(0.05)                              # the pause property arrives as an event
                await self._draw_bar()
            elif hit == "bar":
                await self._draw_bar()
            else:
                await self._hide_bar()
        except YoutubeError as e:
            log.info("tap ignored: %s", e)

    async def _go_home(self) -> None:
        await self._hide_bar()
        try:
            if self.on_home is not None:
                await self.on_home()
            else:
                await self.hide_video()
        except Exception:
            log.exception("home from the video failed")

    async def _seek_back(self, pos: float) -> None:
        try:
            await self._need().command("seek", pos, "absolute")
        except YoutubeError:
            pass

    # ------------------------------------------------------------ stalled streams
    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(self.watch_s)
            try:
                await self._check_stall()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("stall check failed")

    async def _reload(self) -> None:
        """Start the current playlist entry again at the saved position: mpv re-runs ytdl, which resolves a fresh stream URL (the
        playlist and the entry's own options stay). The seek follows when mpv reports file-loaded."""
        ipc = self._need()
        idx = self.props.get("playlist-pos")
        if not isinstance(idx, int) or idx < 0:
            raise YoutubeError("NOTHING PLAYING")
        pos = self._good.get(self._current_id() or "", self._pos)      # never the 0 / None of a reload that has not played yet
        self._resume_at, self._floor = pos, (pos if pos > 1.0 else None)
        self._pos, self._pos_at = pos, self.clock()
        self._started, self._last_adv, self._paused_at = False, self.clock(), None
        await ipc.command("set_property", "pause", False)
        await ipc.command("playlist-play-index", idx)

    async def _check_stall(self) -> None:
        """Unpaused with a loaded entry whose time-pos has not moved for `stall_s`: reload it (twice per entry), then say STREAM STALLED."""
        if not self.running or self.error or self.props.get("pause") or not self.props.get("path") or self.props.get("idle-active"):
            return
        if not (self._started or self._retries.get(self._current_id() or "")):       # still loading (or reloaded and not moving yet: keep counting)
            return
        if self.clock() - self._last_adv < self.stall_s:
            return
        vid = self._current_id() or ""
        n = self._retries.get(vid, 0)
        if n >= STALL_RETRIES:
            log.warning("stream of %s stalled for good after %d reloads", vid, n)
            self.error, self._stall_pos = STALL_TEXT, self._good.get(vid, self._pos)
            self.on_change()
            if self.on_error is not None:
                self.on_error(STALL_TEXT)
            return
        self._retries[vid] = n + 1
        log.warning("stream of %s stalled at %.0f s: reload %d of %d", vid, self._good.get(vid, self._pos), n + 1, STALL_RETRIES)
        await self._reload()

    async def _resync_pos(self) -> None:
        try:
            pos = await self.ipc.command("get_property", "time-pos") if self.ipc else None
        except YoutubeError:
            return
        if isinstance(pos, (int, float)):
            self._pos, self._pos_at = float(pos), self.clock()
            self.on_change()

    async def _show_window(self) -> None:
        if self.desktop is None or not hasattr(self.desktop, "show_player"):
            return
        try:
            if await self.desktop.show_player():
                self._video_shown = True
        except Exception:
            log.exception("could not show the mpv window")

    # ------------------------------------------------------------ now
    def _playing(self) -> bool:
        return bool(self.props.get("path")) and not self.props.get("pause") and not self.props.get("idle-active", False)

    def video_hidden(self) -> bool:
        """HOME hid the video of the current entry (an audio-only entry has nothing to show)."""
        vid = self._current_id()
        return bool(self.running and self._hidden and vid and not self.meta.get(vid, {}).get("audio"))

    def video_active(self) -> bool:
        return bool(self.props.get("vo-configured"))

    def _current_id(self) -> str | None:
        m = WATCH_ID.search(str(self.props.get("path") or ""))
        return m.group(1) if m else None

    def now(self) -> dict | None:
        """The `now` fragment (source youtube) of what mpv plays; None when nothing is loaded."""
        vid = self._current_id()
        if not self.running or not vid:
            return None
        m = self.meta.get(vid, {})
        dur = self.props.get("duration")
        return {"source": "youtube", "title": m.get("title") or str(self.props.get("media-title") or ""), "artist": m.get("channel") or "",
                "album": "", "duration": float(dur) if isinstance(dur, (int, float)) else float(m.get("duration") or 0),
                "position": self._pos + (self.clock() - self._pos_at if self._playing() else 0.0), "updated_at": self.wall(),
                "playing": self._playing() and not self.error, "cover_url": thumb_url(vid), "uri": f"youtube:video:{vid}"}

    # ------------------------------------------------------------ playback
    async def play(self, uri: str, action: str = "now", audio: bool | None = None) -> dict:
        """action now: replace the queue by this video and play; next: insert after the current one; queue: append."""
        vid = video_id(uri)
        audio = self.default_audio() if audio is None else bool(audio)
        await self._ensure()
        self.meta.setdefault(vid, {})["audio"] = audio
        opts = _opts(**{"ytdl-format": format_for(self.max_height(), audio)}, **({"vid": "no"} if audio else {}))
        idle = not self.props.get("path")
        if action == "now" or idle:
            self._hidden = False
            self._retries.clear()
            self._good.clear()
            self.error = self._floor = None
            await self.ipc.command("loadfile", watch_url(vid), "replace", -1, opts)
            await self.ipc.command("set_property", "pause", False)
            self._pos, self._pos_at = 0.0, self.clock()
        elif action == "next":
            await self.ipc.command("loadfile", watch_url(vid), "insert-next", -1, opts)
        elif action == "queue":
            await self.ipc.command("loadfile", watch_url(vid), "append", -1, opts)
        else:
            raise YoutubeError(f"unknown play action {action!r}")
        self.on_change()
        return {"action": action if not idle else "now", "added": 1, "audio": audio}

    def _need(self) -> MpvIpc:
        if not self.running or self.ipc is None:
            raise YoutubeError("NOTHING PLAYING")
        return self.ipc

    async def transport(self, action: str) -> None:
        ipc = self._need()
        if action == "toggle":
            action = "pause" if self._playing() else "play"
        if action in ("play", "pause"):
            self.error = None
            if action == "play" and self._paused_at is not None and self.props.get("pause") and self.clock() - self._paused_at > RELOAD_AFTER_PAUSE_S:
                log.info("resuming after a long pause: reloading the stream")
                await self._reload()                         # the stream URL may have expired meanwhile
                return
            await ipc.command("set_property", "pause", action == "pause")
        elif action == "next":
            await ipc.command("playlist-next")
        elif action == "prev":
            if self._pos + (self.clock() - self._pos_at) > 3 or (self.props.get("playlist-pos") or 0) <= 0:
                await ipc.command("seek", 0, "absolute")
            else:
                await ipc.command("playlist-prev")
        else:
            raise YoutubeError(f"unknown transport {action!r}")

    async def seek(self, position: float) -> None:
        self.error = self._floor = None
        await self._need().command("seek", max(0.0, float(position)), "absolute")

    async def stop(self) -> None:
        """Quit mpv: playback, queue and the video window are gone."""
        ipc = self.ipc
        if ipc is not None:
            try:
                await ipc.command("quit")
            except YoutubeError:
                pass
        gone = self._take_window()
        await self._reap()
        self.props, self._video_shown, self._hidden, self._bar = {}, False, False, False
        self._cancel_bar_timer()
        if gone:
            await self._refocus()
        self.on_change()

    async def hide_video(self) -> bool:
        """Home: stop decoding video and drop the window; the audio goes on. True when there was a video to hide."""
        if not self.running or not self.video_active():
            return False
        await self._hide_bar()
        self._video_shown = False                                 # the window going away now is HOME's doing: app.home refocuses the shell itself
        self.props["vo-configured"] = False
        try:
            await self.ipc.command("set_property", "vid", "no")
        except YoutubeError:
            return False
        self._hidden = True
        self.on_change()
        return True

    async def show_video(self) -> None:
        await self._need().command("set_property", "vid", "auto")
        self._hidden = False
        self.on_change()

    async def close(self) -> None:
        if self._watch_task is not None:
            self._watch_task.cancel()
        for t in list(self._tasks):
            t.cancel()
        await self._reap()

    # ------------------------------------------------------------ queue (mpv's playlist)
    async def playlist(self) -> tuple[list[dict], int]:
        if not self.running or self.ipc is None:
            return [], -1
        pl = await self.ipc.command("get_property", "playlist") or []
        cur = next((i for i, e in enumerate(pl) if e.get("current") or e.get("playing")), -1)
        return pl, cur

    def entry_item(self, e: dict, index: int | None) -> dict:
        m = WATCH_ID.search(str(e.get("filename") or ""))
        vid = m.group(1) if m else None
        meta = self.meta.get(vid or "", {})
        uri = f"youtube:video:{vid}" if vid else str(e.get("filename") or "")
        return {"id": f"{uri}#{e.get('id', index)}", "uri": uri, "type": "track", "kind": "video", "name": meta.get("title") or str(e.get("title") or vid or ""),
                "subtitle": meta.get("channel") or "", "image": thumb_url(vid) if vid else None,
                "duration_ms": int(meta["duration"] * 1000) if meta.get("duration") else None, "browsable": False, "playable": True,
                "origin": "queue", "index": index, "jumpable": True}


class YoutubeProvider:
    """Browse provider: "youtube:home" (a hint page; the shell opens the search directly) and search."""

    def __init__(self, service: YoutubeService):
        self.svc = service

    async def browse(self, path: str, offset: int = 0) -> dict:
        if path == "youtube:home":
            return make_page("YOUTUBE", [], None, sections=[{"title": "USE SEARCH TO FIND VIDEOS", "items": [], "notice": True}])
        raise BrowseError(f"unknown YouTube page {path!r}")

    async def search(self, q: str, types: list[str], offset: int = 0) -> dict:
        try:
            items, nxt = await self.svc.search(q, offset)
        except YoutubeError as e:
            raise BrowseError(str(e)) from e
        title = "SEARCH: " + q.strip().upper() if q.strip() else "SEARCH"
        if types:                                        # "more" for the one group: a flat page, like Spotify
            return make_page(title, items, nxt)
        return make_page(title, [], nxt, sections=[{"title": "VIDEOS", "items": items}] if items else [])


class YoutubeQueue:
    name = "YOUTUBE"
    capabilities = {"remove": True, "move": True, "clear": True, "jump": True, "add": True}

    def __init__(self, service: YoutubeService):
        self.svc = service

    async def get(self) -> dict:
        try:
            pl, cur = await self.svc.playlist()
        except YoutubeError:
            pl, cur = [], -1
        if cur < 0:
            return make_queue("youtube", None, [], [], self.capabilities)
        current = {**self.svc.entry_item(pl[cur], None), "origin": "context", "jumpable": False}
        prev = [self.svc.entry_item(e, i - cur) for i, e in enumerate(pl[:cur])]
        up = [self.svc.entry_item(e, i) for i, e in enumerate(pl[cur + 1:])]
        return make_queue("youtube", current, prev[-10:], up, self.capabilities)

    async def _abs(self, index: int | None, id: str | None) -> int:
        pl, cur = await self.svc.playlist()
        if cur < 0:
            raise QueueError("nothing is playing")
        if id is not None:
            for i, e in enumerate(pl):
                if self.svc.entry_item(e, None)["id"] == id:
                    return i
            raise QueueError("that video is no longer in the queue")
        pos = cur + 1 + index if index is not None and index >= 0 else cur + index
        if not 0 <= pos < len(pl):
            raise QueueError("that video is no longer in the queue")
        return pos

    async def _cmd(self, *args: Any) -> None:
        try:
            await self.svc._need().command(*args)
        except YoutubeError as e:
            raise QueueError(str(e)[:60]) from e

    async def jump(self, index: int | None = None, id: str | None = None) -> None:
        await self._cmd("playlist-play-index", await self._abs(index, id))

    async def remove(self, index: int | None = None, id: str | None = None) -> None:
        await self._cmd("playlist-remove", await self._abs(index, id))

    async def move(self, frm: int, to: int) -> None:
        pl, cur = await self.svc.playlist()
        a, b = cur + 1 + frm, cur + 1 + to
        if cur < 0 or not (0 <= a < len(pl) and 0 <= b < len(pl)):
            raise QueueError("that video is no longer in the queue")
        # mpv doc: "playlist-move <index1> <index2>: Move the playlist entry at index1, so that it takes the place of the entry index2.
        # (Paradoxically, the moved entry will not have the index value index2 after moving if index1 was lower than index2, because
        # index2 refers to the target entry, not the index the entry will have after moving.)" Moving forward therefore sends b + 1.
        await self._cmd("playlist-move", a, b + 1 if b > a else b)

    async def clear(self) -> None:
        await self._cmd("playlist-clear")


class MockYoutube(YoutubeService):
    """--mock-hw: canned search results, playback is only bookkeeping (no mpv, no network)."""

    def __init__(self, cfg: Callable[[], dict], **kw: Any):
        super().__init__(cfg, ytdlp="mock-yt-dlp", mpv="mock-mpv", **kw)
        self.queue_ids: list[str] = []
        self.playing = False

    async def search(self, q: str, offset: int = 0) -> tuple[list[dict], int | None]:
        items = []
        for i in range(offset, offset + PAGE):
            vid = f"mock{i:07d}"                                  # 11 characters
            self.meta[vid] = {"title": f"{q.upper()} VIDEO {i}", "channel": "MOCK CHANNEL", "duration": 180.0 + i}
            items.append({"id": f"youtube:video:{vid}", "uri": f"youtube:video:{vid}", "type": "track", "kind": "video", "name": f"{q.upper()} VIDEO {i}",
                          "subtitle": "MOCK CHANNEL", "image": thumb_url(vid), "duration_ms": (180 + i) * 1000, "browsable": False, "playable": True})
        return items, offset + PAGE if offset + PAGE < 30 else None

    @property
    def running(self) -> bool:
        return bool(self.queue_ids)

    async def play(self, uri: str, action: str = "now", audio: bool | None = None) -> dict:
        vid = video_id(uri)
        if action == "now" or not self.queue_ids:
            self.queue_ids, action = [vid], "now"
        else:
            self.queue_ids.insert(1 if action == "next" else len(self.queue_ids), vid)
        self.playing = True
        self.props = {"path": watch_url(self.queue_ids[0]), "pause": False, "idle-active": False}
        self.on_change()
        return {"action": action, "added": 1, "audio": bool(audio)}

    async def transport(self, action: str) -> None:
        self.props["pause"] = action == "pause" or (action == "toggle" and self._playing())
        self.on_change()

    async def stop(self) -> None:
        self.queue_ids, self.props, self.playing = [], {}, False
        self.on_change()

    async def hide_video(self) -> bool:
        return False

    async def playlist(self) -> tuple[list[dict], int]:
        return [{"filename": watch_url(v), "id": i, **({"current": True} if i == 0 else {})} for i, v in enumerate(self.queue_ids)], 0 if self.queue_ids else -1

    async def close(self) -> None:
        return None


__all__ = ["YoutubeService", "YoutubeProvider", "YoutubeQueue", "YoutubeError", "MockYoutube", "parse_search", "format_for", "video_id"]
