"""Room-correction wizard (SYS > ROOM CORRECTION): the state machine behind the rc.* commands and state.roomcorr.

Steps: setup (mic and calibration file, level meter) -> measure (a log sweep per channel per mic position, "move mic"
prompts between positions) -> design (calibrate, average the positions, fit a PEQ inside the guard rails) -> result
(live preview, A/B, APPLY or DISCARD) -> applied (A/B, UNDO, DONE). The maths is amber.rcmath; this module is the
orchestration, the audio backends and the storage.

Nothing here touches the system directly: audio capture/playback is an injectable `Audio` (AlsaAudio on the Pi, FakeAudio in
tests and --mock-hw) and everything that reaches the Controller goes through `Host` callables. numpy is needed (deps/requirements.txt);
without it the service reports `available: false` and every command says why.

Persistence: the correction filters live in data/room-correction/<output mode>.json (the file camilla_gen reads when
room_correction.enabled), mic calibration files next to it as umik1-<serial>-<0deg|90deg>.txt. A preview is never written:
the Controller renders it from memory (Host.set_override), so a crash during the wizard leaves the old state in place.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import shlex
import socket
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from aiohttp import web

from amber import paths
from amber.jsonio import atomic_write_bytes, atomic_write_json, read_json

try:
    import numpy as np

    from amber import rcmath
    HAVE_NUMPY = True
except ImportError:                                     # numpy is a runtime requirement; keep the backend importable without it
    np = rcmath = None                                  # type: ignore[assignment]
    HAVE_NUMPY = False

log = logging.getLogger("amber.roomcorr")

FS = 48000
SWEEP_S = 6.0
LEAD_S, TAIL_S = 0.6, 2.2                               # silence before (noise floor, device latency) and after (room decay + noise estimate)
MIN_SNR_DB = 25.0                                       # below this a sweep is too weak to trust
CAPTURE_START_S = 0.4                                   # arecord needs a moment before the sweep starts
CAL_WINDOW_S = 120.0
CAL_MAX_POST = 300 * 1024
STEPS = ("idle", "setup", "measure", "move", "design", "result", "applied")
CAL_PORT = 8081                                         # the LAN upload listener (room_correction.upload_port)
DEFAULT_PLAYER = "pw-play --target amber_loopback {wav}"
CHANNELS = ("L", "R")
RESULT_STEP = 2                                         # the state's curves use every 2nd grid point (1/12 octave)


class RcError(Exception):
    """A refused or failed wizard action; the text is shown on the panel (uppercase, short)."""


# ------------------------------------------------------------------ audio backends

def parse_arecord_l(text: str) -> list[dict]:
    """`arecord -l` -> [{"id": ALSA card id, "name": card name, "mic": looks like a measurement mic}], skipping cards that cannot be a
    microphone input here (the Loopback cards carry Amber's own signal, HDMI has no input)."""
    out, seen = [], set()
    for m in re.finditer(r"^card\s+(\d+):\s+(\S+)\s+\[([^\]]*)\]", text, re.M):
        cid, name = m.group(2), m.group(3).strip()
        if cid in seen or cid.lower().startswith(("loopback", "vc4")) or "hdmi" in cid.lower():
            continue
        seen.add(cid)
        out.append({"id": cid, "name": name, "card": int(m.group(1)), "mic": "umik" in (cid + name).lower()})
    return out


def pick_device(devices: list[dict], wanted: str) -> dict | None:
    """The configured card, else a UMIK, else the only/first capture card."""
    if wanted:
        return next((d for d in devices if d["id"] == wanted), None)
    return next((d for d in devices if d["mic"]), devices[0] if devices else None)


def arecord_cmd(card: str) -> list[str]:
    """Raw 32-bit stereo capture, endless (the reader takes exactly the bytes it needs). plughw converts whatever the card
    delivers (UMIK-1 mono 24-bit, USB CODEC 16-bit stereo); addressed by card id because the index changes between boots."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", card or ""):
        raise RcError("BAD CAPTURE DEVICE")
    return ["arecord", "-q", "-D", f"plughw:CARD={card},DEV=0", "-f", "S32_LE", "-r", str(FS), "-c", "2", "-t", "raw"]


def player_cmd(template: str, wav: str) -> list[str]:
    return [wav if a == "{wav}" else a for a in shlex.split(template)]


def write_wav32(path, data) -> None:
    """Stereo float array [n, 2] (-1..1) -> 32-bit PCM WAV (stdlib wave)."""
    ints = np.clip(np.round(data * 2147483647.0), -2147483648, 2147483647).astype("<i4")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(ints.shape[1])
        w.setsampwidth(4)
        w.setframerate(FS)
        w.writeframes(ints.tobytes())


def level_of(peak_db: float, rms_db: float) -> str:
    """The SETUP meter with nothing playing: only dead (digital silence), clipping, or a plain number. A working mic in a quiet room and an
    uncabled input both sit near -70 dBFS, so the verdict on the signal is the sweep's SNR check, not this meter."""
    if peak_db > -3:
        return "high"
    if rms_db < -105:
        return "none"
    return "ok"


def _level_of(x) -> dict:
    if x.size == 0:
        return {"peak_db": -120.0, "rms_db": -120.0}
    return {"peak_db": float(rcmath.to_db(np.max(np.abs(x)))), "rms_db": float(rcmath.to_db(np.sqrt(np.mean(x ** 2))))}


class Audio:
    """What the wizard needs from the sound system. All methods are async; errors are AudioError-free RcError texts."""

    async def devices(self) -> list[dict]:
        raise NotImplementedError

    async def level(self, device: str, seconds: float = 0.25) -> dict:
        raise NotImplementedError

    async def play_record(self, device: str, stereo, record_s: float):
        """Play the stereo float array through the Amber chain and record `record_s` from the capture device at the same time.
        -> float array [n, channels]."""
        raise NotImplementedError

    def usb_serial(self, device: str) -> str | None:
        return None


class AlsaAudio(Audio):
    """arecord for capture (by ALSA card id), pw-play into the Amber loopback sink for playback (as tools/measure/run_cases.py does)."""

    def __init__(self, player: str = DEFAULT_PLAYER, spawn=None):
        self.player = player
        self._spawn = spawn or asyncio.create_subprocess_exec

    async def _run(self, *cmd: str, timeout: float = 10.0) -> str:
        try:
            p = await self._spawn(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(p.communicate(), timeout)
        except (OSError, asyncio.TimeoutError) as e:
            raise RcError(f"{cmd[0].upper()} FAILED") from e
        return out.decode(errors="replace")

    async def devices(self) -> list[dict]:
        try:
            return parse_arecord_l(await self._run("arecord", "-l"))
        except RcError:
            return []

    async def _capture(self, card: str, nbytes: int, *, started: asyncio.Event | None = None, timeout: float) -> bytes:
        try:
            p = await self._spawn(*arecord_cmd(card), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        except OSError as e:
            raise RcError("ARECORD NOT AVAILABLE") from e
        try:
            if started is not None:
                started.set()
            return await asyncio.wait_for(p.stdout.readexactly(nbytes), timeout)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError) as e:
            raise RcError("CAPTURE DEVICE STOPPED DELIVERING") from e
        finally:
            if p.returncode is None:
                p.kill()
            await p.wait()

    @staticmethod
    def _decode(raw: bytes):
        return np.frombuffer(raw, dtype="<i4").reshape(-1, 2).astype(float) / 2147483648.0

    async def level(self, device: str, seconds: float = 0.25) -> dict:
        n = int(FS * (seconds + 0.1)) * 8
        x = self._decode(await self._capture(device, n, timeout=seconds + 3.0))
        return _level_of(x[int(0.1 * FS):])

    async def play_record(self, device: str, stereo, record_s: float):
        import tempfile
        with tempfile.TemporaryDirectory(prefix="amber-rc-") as d:
            wav = Path(d) / "sweep.wav"
            await asyncio.to_thread(write_wav32, wav, stereo)
            started = asyncio.Event()
            cap = asyncio.ensure_future(self._capture(device, int(record_s * FS) * 8, started=started, timeout=record_s + 5.0))
            try:
                await started.wait()
                await asyncio.sleep(CAPTURE_START_S)
                p = await self._spawn(*player_cmd(self.player, str(wav)), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
                try:
                    _, err = await asyncio.wait_for(p.communicate(), len(stereo) / FS + 15.0)
                except asyncio.TimeoutError:
                    raise RcError("PLAYBACK TIMED OUT")
                finally:
                    if p.returncode is None:            # cancelled (CANCEL, shutdown) or timed out: the sweep must stop NOW
                        p.kill()
                        await asyncio.shield(p.wait())
                if p.returncode:
                    raise RcError("PLAYBACK FAILED: " + err.decode(errors="replace").strip()[:40].upper())
                return self._decode(await cap)
            except OSError as e:
                raise RcError("PLAYER NOT AVAILABLE") from e
            finally:
                if not cap.done():
                    cap.cancel()
                await asyncio.gather(cap, return_exceptions=True)     # _capture kills and reaps arecord in its own finally

    def usb_serial(self, device: str) -> str | None:
        """Best effort: the USB serial of the card (sysfs), None when it has none."""
        try:
            for c in Path("/sys/class/sound").glob("card*"):
                if (c / "id").read_text().strip() == device:
                    return (c / "device" / ".." / "serial").resolve().read_text().strip() or None
        except OSError:
            pass
        return None


def synthetic_room(modes=((45.0, 8.0, 3.5), (63.0, -6.0, 4.0), (110.0, 6.0, 3.0), (170.0, -4.0, 2.5)), *, delay_s: float = 0.012,
                   noise_dbfs: float = -90.0, spread: float = 0.15, seed: int = 1):
    """A fake room for tests and --mock-hw: flat plus peaking `modes` (freq, gain dB, Q), a delay and noise. Each mic position
    (successive pairs of calls) gets slightly different gains, the way real positions differ."""
    rng = np.random.default_rng(seed)
    calls = [0]

    def room(mono):
        pos = calls[0] // 2
        calls[0] += 1
        r = np.random.default_rng(seed + pos)
        nfft = 1 << 16
        f = np.fft.rfftfreq(nfft, 1 / FS)
        f[0] = 1.0
        mag = np.zeros_like(f)
        for f0, g, q in modes:
            mag += rcmath.peq_response(f, f0 * (1 + spread * (r.random() - 0.5) * 0.2), q, g * (1 + spread * (r.random() - 0.5)), FS)
        ir = np.fft.irfft(10 ** (mag / 20), nfft)
        ir = np.roll(ir, int(delay_s * FS)) * 0.3
        out = rcmath.fft_convolve(mono, ir)[: len(mono)]
        return out + rng.standard_normal(len(out)) * 10 ** (noise_dbfs / 20)
    return room


class FakeAudio(Audio):
    """No hardware: the 'room' is a function mono signal -> recording. `realtime` > 0 sleeps that fraction of the real duration."""

    def __init__(self, room=None, devices=None, *, realtime: float = 0.0, fail: str | None = None, serial: str | None = None):
        self.room = room or (synthetic_room() if HAVE_NUMPY else None)
        self._devices = [{"id": "UMIK", "name": "UMIK-1", "card": 1, "mic": True}] if devices is None else devices
        self.realtime, self.fail, self.serial = realtime, fail, serial
        self.plays: list[tuple[str, int]] = []
        self.level_db = -48.0

    async def devices(self) -> list[dict]:
        return [dict(d) for d in self._devices]

    async def level(self, device: str, seconds: float = 0.25) -> dict:
        if self.fail:
            raise RcError(self.fail)
        return {"peak_db": self.level_db + 12.0, "rms_db": self.level_db}

    async def play_record(self, device: str, stereo, record_s: float):
        if self.fail:
            raise RcError(self.fail)
        ch = 0 if np.max(np.abs(stereo[:, 0])) >= np.max(np.abs(stereo[:, 1])) else 1
        self.plays.append((device, ch))
        if self.realtime:
            await asyncio.sleep(len(stereo) / FS * self.realtime)
        mono = stereo[:, ch]
        rec = self.room(mono)[: int(record_s * FS)] if self.room else mono
        return np.stack([rec, rec], axis=1)

    def usb_serial(self, device: str) -> str | None:
        return self.serial


# ------------------------------------------------------------------ storage

def room_file(mode: str) -> Path:
    return paths.ROOM_CORRECTION / f"{mode}.json"


def prev_file(mode: str) -> Path:
    return paths.ROOM_CORRECTION / f"{mode}.prev.json"


def read_active(mode: str) -> dict | None:
    try:
        return read_json(room_file(mode), None)
    except ValueError:
        return None


def cal_name(serial: str | None, orientation: str) -> str:
    return f"umik1-{serial or 'unknown'}-{orientation}deg.txt"


def list_cal_files() -> list[dict]:
    """The saved calibration files with what their header says (parsed fresh: a handful of small files)."""
    out = []
    try:
        files = sorted(paths.ROOM_CORRECTION.glob("umik1-*.txt"))
    except OSError:
        return []
    for f in files:
        m = re.fullmatch(r"umik1-(.+)-(0|90)deg\.txt", f.name)
        try:
            cal = rcmath.parse_cal(f.read_bytes())
        except (OSError, rcmath.CalError):
            continue
        out.append({"name": f.name, "serial": cal["serial"] or (m.group(1) if m else None), "orientation": m.group(2) if m else None,
                    "f_lo": cal["f_lo"], "f_hi": cal["f_hi"]})
    return out


def guess_orientation(filename: str) -> str:
    n = (filename or "").lower()
    return "90" if re.search(r"90\s*deg|90deg|90_|_90|-90|90°", n) else "0"


# ------------------------------------------------------------------ the service

@dataclass
class Host:
    """The Controller side. Every callable is replaced in tests."""
    cfg: Callable[[], dict]                                      # effective settings
    mode: Callable[[], str]                                      # current output mode
    blocker: Callable[[], str | None]                            # why measuring is impossible right now (headphones, standby, muted, DSP offline)
    playing: Callable[[], bool]                                  # other audio is playing
    set_flat: Callable[[bool], Awaitable[None]]                  # render without EQ and without correction (the measurement chain)
    set_override: Callable[[dict | None], Awaitable[None]]       # {"room": {...}} preview, {"off": True} bypass, None normal
    set_setting: Callable[[str, Any], Awaitable[Any]]
    changed: Callable[[], None]
    release_input: Callable[[], Awaitable[None]] = lambda: _noop()    # let go of the capture cards (a USB input's auto-switch listener) before arecord
    lan_ips: Callable[[], list[str]] = lambda: []                # the Pi's usable IPv4 addresses (Ethernet first, then Wi-Fi)
    mdns_name: Callable[[], str | None] = lambda: None           # "<hostname>.local" when avahi answers for it


async def _noop() -> None:
    return None


def default_mdns_name() -> str | None:
    """`<hostname>.local` if the avahi daemon is running (its socket exists), else None."""
    try:
        if Path("/run/avahi-daemon/socket").exists():
            return socket.gethostname().split(".")[0] + ".local"
    except OSError:
        pass
    return None


_PAGE_CSS = "body{font:22px monospace;background:#000;color:#ffb000;padding:24px}"


def _reply_page(title: str, detail: str = "", status: int = 200) -> web.Response:
    body = f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>amber</title>" \
           f"<style>{_PAGE_CSS}</style><h2>{html.escape(title)}</h2><p>{html.escape(detail)}</p>"
    return web.Response(text=body, status=status, content_type="text/html", headers={"Cache-Control": "no-store"})


class RoomCorrection:
    def __init__(self, host: Host, audio: Audio, *, clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 tick_s: float = 0.25, meter_s: float = 0.5, cal_window_s: float = CAL_WINDOW_S, listen_host: str = "0.0.0.0"):
        self.host, self.audio, self.clock, self.wall = host, audio, clock, wall
        self.tick_s, self.meter_s, self.cal_window_s = tick_s, meter_s, cal_window_s
        self.step = "idle"
        self._reset_session()
        self.devices: list[dict] = []
        self.mic: dict = {"level": "none", "peak_db": None, "rms_db": None, "error": None}
        self._task: asyncio.Task | None = None
        self._meter_task: asyncio.Task | None = None
        self._scan_cache: tuple | None = None
        self._cal_cache: tuple | None = None
        self._lm = 0.0                                          # level-match offset (dB) of the correction being compared
        self._cal_until = 0.0
        self._cal_pending: dict | None = None
        self._cal_error: str | None = None
        self._cal_timer: asyncio.TimerHandle | None = None
        self._listen_host = listen_host
        self._runner: web.AppRunner | None = None               # the LAN listener, up only while the upload window is open
        self._port: int | None = None
        self._stoppers: set[asyncio.Task] = set()
        self.can_run = HAVE_NUMPY

    # ---- helpers
    def _rc(self) -> dict:
        return self.host.cfg()["room_correction"]

    def _changed(self) -> None:
        self.host.changed()

    def _reset_session(self) -> None:
        self.position = 0
        self.channel: str | None = None
        self.progress = 0.0
        self.phase = ""
        self.error: str | None = None
        self.warnings: list[str] = []
        self._meas: dict[tuple[int, str], Any] = {}
        self._quality: dict[int, dict] = {}
        self.n_positions = 0
        self.result: dict | None = None
        self.preview = "off"
        self.next_position = 1
        self._design_args: dict = {}

    def _device(self) -> dict | None:
        return pick_device(self.devices, self._rc().get("mic_device", ""))

    def _need_numpy(self) -> None:
        if not self.can_run:
            raise RcError("NUMPY MISSING: RUN ./INSTALL.SH")

    def _invalidate(self) -> None:
        """Every writer calls this: the directory mtime has a coarse tick, so the stat key alone can miss a change made in the same tick
        (it stays as the backstop for changes made from outside)."""
        self._scan_cache = self._cal_cache = None

    def _stamp(self) -> tuple:
        try:
            st = paths.ROOM_CORRECTION.stat()
            return (str(paths.ROOM_CORRECTION), st.st_mtime_ns, st.st_nlink)
        except OSError:
            return (str(paths.ROOM_CORRECTION), None, 0)

    def _scan(self) -> dict:
        """What data/room-correction holds: the profile of every output mode, which have an undo slot, the calibration files.
        Cached until the directory changes (state() runs on every push, twice a second during SETUP)."""
        key = self._stamp()
        if self._scan_cache and self._scan_cache[0] == key:
            return self._scan_cache[1]
        modes, prevs = {}, set()
        try:
            for f in paths.ROOM_CORRECTION.glob("*.json"):
                if f.name.endswith(".prev.json"):
                    prevs.add(f.name[:-10])
                else:
                    try:
                        modes[f.stem] = read_json(f, None)
                    except ValueError:
                        pass
        except OSError:
            pass
        out = {"modes": modes, "prevs": prevs, "cal_files": list_cal_files()}
        self._scan_cache = (key, out)
        return out

    def _active_cal(self) -> dict | None:
        name = self._rc().get("cal_file", "")
        if not name:
            return None
        key = (self._stamp(), name)
        if self._cal_cache and self._cal_cache[0] == key:
            return self._cal_cache[1]
        try:
            cal = rcmath.parse_cal((paths.ROOM_CORRECTION / name).read_bytes())
        except (OSError, rcmath.CalError):
            cal = None
        self._cal_cache = (key, cal)
        return cal

    # ---- state
    def cal_window_open(self) -> bool:
        return self.clock() < self._cal_until

    def state(self) -> dict:
        rc = self._rc() if self.host.cfg() else {}
        mode = self.host.mode()
        dev = self._device()
        blocker = self.host.blocker()
        playing = bool(self.host.playing())
        cal_name_ = rc.get("cal_file", "")
        cal_ok = bool(cal_name_) and self._active_cal() is not None if self.can_run else False
        active = None
        if self.can_run:
            scan = self._scan()
            data = scan["modes"].get(mode)
            meta = (data or {}).get("meta", {}) if data else {}
            active = {"mode": mode, "has": bool(data and data.get("mains")),
                      "others": sorted(m for m, d in scan["modes"].items() if m != mode and d and d.get("mains")), "enabled": bool(rc.get("enabled")),
                      "bands": meta.get("bands", 0), "created": meta.get("created"), "limit_hz": meta.get("limit_hz"),
                      "target": meta.get("target"), "positions": meta.get("positions"), "preamp_db": meta.get("preamp_db", 0.0),
                      "uncalibrated": meta.get("uncalibrated", False)}
        out = {
            "available": self.can_run, "step": self.step, "position": self.position, "positions": self.n_positions or int(rc.get("positions", 4)),
            "next_position": self.next_position, "done": [all((p, c) in self._meas for c in CHANNELS) for p in range(1, (self.n_positions or 0) + 1)],
            "channel": self.channel, "progress": round(self.progress, 3), "phase": self.phase, "error": self.error, "warnings": list(self.warnings),
            "outliers": (self.result or {}).get("outliers", []), "preview": self.preview,
            "mic": {**self.mic, "device": dev["id"] if dev else None, "name": dev["name"] if dev else None, "present": dev is not None,
                    "devices": [{"id": d["id"], "name": d["name"]} for d in self.devices], "selected": rc.get("mic_device", "")},
            "checks": {"mic": dev is not None, "audio_stopped": not playing, "cal": cal_ok, "blocker": blocker,
                       "can_start": dev is not None and not playing and blocker is None},
            "cal": {"active": cal_name_ or None, "files": self._scan()["cal_files"] if self.can_run else [],
                    "window": {"open": self.cal_window_open(), "remaining_s": max(0.0, round(self._cal_until - self.clock(), 1))},
                    "lan": self.lan_urls(),
                    "pending": self._cal_pending and {k: v for k, v in self._cal_pending.items() if k != "data"}, "error": self._cal_error},
            "active": active, "can_undo": bool(self.can_run and self.host.mode() in self._scan()["prevs"]),
            "result": self.result and {k: v for k, v in self.result.items() if k != "filters"},
        }
        return out

    # ---- commands (the Controller maps RcError to CommandError)
    async def command(self, name: str, a: dict) -> Any:
        if name == "status":
            return self.state()
        fn = {"start": self.start, "next": self.next, "measure": self.measure, "cancel": self.cancel, "apply": self.apply,
              "discard": self.discard, "undo": self.undo, "disable": self.disable, "preview": self.set_preview, "done": self.done,
              "devices": self.refresh_devices, "cal_open": self.cal_open, "cal_close": self.cal_close, "cal_accept": self.cal_accept,
              "cal_reject": self.cal_reject, "cal_select": self.cal_select, "cal_delete": self.cal_delete}.get(name)
        if fn is None:
            raise RcError(f"unknown command rc.{name}")
        res = await fn(**self._args(fn, a))
        self._changed()
        return res

    @staticmethod
    def _args(fn, a: dict) -> dict:
        import inspect
        names = [p for p in inspect.signature(fn).parameters]
        return {k: v for k, v in (a or {}).items() if k in names}

    async def refresh_devices(self) -> list[dict]:
        self.devices = await self.audio.devices()
        self._changed()
        return [{"id": d["id"], "name": d["name"]} for d in self.devices]

    async def start(self) -> None:
        """Enter the wizard at SETUP (also the REDO of a finished or abandoned run)."""
        self._need_numpy()
        if self.step in ("measure", "design") and self._task and not self._task.done():
            raise RcError("A MEASUREMENT IS RUNNING: CANCEL FIRST")
        await self._end_session()
        self._reset_session()
        self.n_positions = int(self._rc()["positions"])
        self.step = "setup"
        await self.refresh_devices()
        await self.host.release_input()               # a listener on the capture card ends first (its exit is awaited), then the meter opens it
        self._meter_task = asyncio.ensure_future(self._meter())

    async def _meter(self) -> None:
        while self.step == "setup":
            dev = self._device()
            if dev is None:
                self.mic.update(level="none", peak_db=None, rms_db=None, error="NO CAPTURE DEVICE")
            else:
                try:
                    lv = await self.audio.level(dev["id"], 0.25)
                    self.mic.update(peak_db=round(lv["peak_db"], 1), rms_db=round(lv["rms_db"], 1), error=None,
                                    level=level_of(lv["peak_db"], lv["rms_db"]))
                except RcError as e:
                    self.mic.update(level="none", peak_db=None, rms_db=None, error=str(e))
                except Exception as e:                                      # a bug must not stop the meter
                    log.exception("mic level")
                    self.mic.update(level="none", error=str(e)[:40].upper())
            self._changed()
            await asyncio.sleep(self.meter_s)

    async def _stop_meter(self) -> None:
        t, self._meter_task = self._meter_task, None
        if t and not t.done():
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)

    async def _stop_task(self) -> None:
        t, self._task = self._task, None
        if t and not t.done():
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)

    async def _end_session(self) -> None:
        """Stop everything the wizard runs and put the Controller's rendering back to normal."""
        await self._stop_meter()
        await self._stop_task()
        await self.host.set_flat(False)
        await self.host.set_override(None)

    async def next(self) -> None:
        """SETUP -> first sweep; MOVE MIC -> the next position's sweep."""
        self._need_numpy()
        if self.step == "setup":
            dev = self._device()
            if dev is None:
                raise RcError("NO CAPTURE DEVICE")
            if self.host.playing():
                raise RcError("STOP THE OTHER AUDIO FIRST")
            if (why := self.host.blocker()):
                raise RcError(why)
            await self._stop_meter()
            self._reset_session_keep_setup()
            await self.host.set_flat(True)
            await self.host.release_input()
            self._begin(1)
        elif self.step == "move":
            await self.host.set_flat(True)
            await self.host.release_input()
            self._begin(self.next_position)
        else:
            raise RcError("NOTHING TO CONTINUE")

    def _reset_session_keep_setup(self) -> None:
        n = int(self._rc()["positions"])
        self._reset_session()
        self.n_positions = n

    async def measure(self, position: int | None = None) -> None:
        """(Re)measure one position: REDO after an error, a flagged outlier, or from the result screen."""
        self._need_numpy()
        if self.step not in ("measure", "move", "result"):
            raise RcError("NOTHING TO MEASURE")
        if self._task and not self._task.done():
            raise RcError("A MEASUREMENT IS RUNNING")
        p = int(position or (self.position if self.step != "move" else self.next_position) or 1)
        if not 1 <= p <= self.n_positions:
            raise RcError("NO SUCH POSITION")
        if (why := self.host.blocker()) or self.host.playing():
            raise RcError(why or "STOP THE OTHER AUDIO FIRST")
        if self.step == "result":
            await self.host.set_override(None)
            self.result, self.preview = None, "off"
        for c in CHANNELS:
            self._meas.pop((p, c), None)
        await self.host.set_flat(True)
        await self.host.release_input()
        self._begin(p)

    def _begin(self, pos: int) -> None:
        """Start measuring a position; the step changes now, so the state is right before the task has run."""
        self.step, self.position, self.error, self.progress, self.channel, self.phase = "measure", pos, None, 0.0, None, "STARTING"
        self._task = asyncio.ensure_future(self._measure_position(pos))

    async def cancel(self) -> None:
        if self.step == "idle":
            return
        await self._end_session()
        self._reset_session()
        self.step = "idle"

    # ---- measuring
    def _stimulus(self, ch: str, level_db: float):
        sw = rcmath.sweep(SWEEP_S, FS, level_db=level_db)
        n = int((LEAD_S + SWEEP_S + TAIL_S) * FS)
        sig = np.zeros((n, 2))
        a = int(LEAD_S * FS)
        sig[a:a + len(sw), 0 if ch == "L" else 1] = sw
        return sig, n / FS

    def _analyse(self, rec, level_db: float) -> dict:
        rec = np.asarray(rec, float)
        if rec.ndim == 1:
            rec = rec[:, None]
        k = int(np.argmax(np.sqrt(np.mean(rec ** 2, axis=0))))      # the channel the mic is on (a mono mic is duplicated, a loopback may be swapped)
        r = rcmath.impulse_response(rec[:, k], FS, SWEEP_S, level_db)
        r["resp"] = rcmath.smoothed_response(r["ir"], FS)
        return r

    async def _measure_position(self, pos: int) -> None:
        self.step, self.position, self.error, self.progress = "measure", pos, None, 0.0
        level_db = float(self._rc()["sweep_db"])
        dev = self._device()
        try:
            if dev is None:
                raise RcError("NO CAPTURE DEVICE")
            for ch in CHANNELS:
                self.channel, self.phase, self.progress = ch, f"SWEEP {ch}", 0.0
                self._changed()
                sig, play_s = self._stimulus(ch, level_db)
                rec_s = play_s + CAPTURE_START_S + 0.5
                job = asyncio.ensure_future(self.audio.play_record(dev["id"], sig, rec_s))
                t0 = self.clock()
                try:
                    while True:
                        done, _ = await asyncio.wait({job}, timeout=self.tick_s)
                        if done:
                            break
                        self.progress = min(0.99, (self.clock() - t0) / (play_s + CAPTURE_START_S))
                        self._changed()
                    rec = job.result()
                finally:
                    if not job.done():
                        job.cancel()
                self.phase, self.progress = "ANALYSING", 1.0
                self._changed()
                r = await asyncio.to_thread(self._analyse, rec, level_db)
                level = "high" if r["clipped"] or r["peak_dbfs"] > -1 else "low" if r["snr_db"] < MIN_SNR_DB else "ok"
                self.mic.update(peak_db=round(r["peak_dbfs"], 1), rms_db=round(r["noise_dbfs"], 1), level=level)
                self._quality[pos] = {"snr_db": round(r["snr_db"], 1), "peak_db": round(r["peak_dbfs"], 1), "level": level}
                if level == "high":
                    raise RcError("MIC CLIPPED: LOWER THE VOLUME OR THE MIC GAIN")
                if level == "low":
                    raise RcError(f"SIGNAL TOO WEAK (SNR {r['snr_db']:.0f} DB): RAISE THE VOLUME OR THE MIC GAIN")
                self._meas[(pos, ch)] = r["resp"]
        except asyncio.CancelledError:
            raise
        except RcError as e:
            self.error, self.phase = str(e), "ERROR"
            log.warning("measurement position %d: %s", pos, e)
            self._changed()
            return
        except Exception as e:
            log.exception("measurement failed")
            self.error, self.phase = "INTERNAL ERROR: " + str(e)[:30].upper(), "ERROR"
            self._changed()
            return
        self.channel, self.progress, self.phase = None, 1.0, "DONE"
        await self._after_position()

    async def _after_position(self) -> None:
        missing = [p for p in range(1, self.n_positions + 1) if not all((p, c) in self._meas for c in CHANNELS)]
        if missing:
            self.step, self.next_position = "move", missing[0]
            self._changed()
            return
        await self._design()

    # ---- design
    async def _design(self) -> None:
        self.step, self.phase = "design", "DESIGNING"
        self._changed()
        rc = self._rc()
        keys = sorted(self._meas)
        cal = self._active_cal()
        args = dict(cal=cal, target=rc["target"], min_hz=float(rc["min_hz"]), max_hz=float(rc["max_hz"]), max_boost_db=float(rc["max_boost_db"]))
        try:
            d = await asyncio.to_thread(rcmath.design, [self._meas[k] for k in keys], groups=[k[0] for k in keys], **args)
        except Exception as e:
            log.exception("design failed")
            self.step, self.error, self.phase = "measure", "DESIGN FAILED: " + str(e)[:30].upper(), "ERROR"
            self._changed()
            return
        outliers = sorted({keys[i][0] for i in d["outliers"]})
        warnings = []
        if not cal:
            warnings.append("UNCALIBRATED MIC")
        if outliers:
            warnings.append("POSITION " + ", ".join(map(str, outliers)) + " DIFFERS FROM THE REST: REDO?")
        if self.n_positions < 3:
            warnings.append("FEW POSITIONS: LESS RELIABLE")
        ls = [self._meas[k] for k in keys if k[1] == "L"]
        rs = [self._meas[k] for k in keys if k[1] == "R"]
        if ls and rs:
            band = (rcmath.GRID >= args["min_hz"]) & (rcmath.GRID <= args["max_hz"])
            diff = rcmath.normalise(np.mean(ls, axis=0)) - rcmath.normalise(np.mean(rs, axis=0))
            if float(np.sqrt(np.mean(diff[band] ** 2))) > 4.0:
                warnings.append("LEFT AND RIGHT DIFFER: ONE FILTER SET FOR BOTH")
        self.warnings = warnings
        self._lm = float(d["level_match_db"])
        sl = slice(None, None, RESULT_STEP)
        r1 = lambda x: [round(float(v), 1) for v in x[sl]]
        filters = rcmath.camilla_filters(d["bands"], d["preamp_db"])
        self.result = {
            "freqs": [round(float(v), 1) for v in d["grid"][sl]], "measured": r1(d["measured"]), "corrected": r1(d["corrected"]),
            "target": r1(d["target"]), "bands": d["bands"], "preamp_db": d["preamp_db"], "outliers": outliers, "issues": d["issues"],
            "level_match_db": round(d["level_match_db"], 1), "limit_hz": args["max_hz"], "target_name": args["target"],
            "positions": self.n_positions, "uncalibrated": cal is None, "filters": filters,
            "min_hz": args["min_hz"], "max_boost_db": args["max_boost_db"],
        }
        await self.host.set_flat(False)
        await self.host.set_override({"room": {"mains": filters, "sub": []}})
        self.step, self.phase, self.preview, self.error, self.channel = "result", "", "on", None, None
        self._changed()

    # ---- preview, apply, undo
    def _bypass(self) -> dict:
        """A/B bypass, level matched: the correction chain is on average `_lm` dB quieter (the preamp, the cuts); the bypassed
        side gets the same gain (one Gain filter in the correction slot), so only the response differs, not the loudness."""
        if abs(self._lm) < 0.1:
            return {"off": True}
        return {"room": {"mains": [{"type": "Gain", "parameters": {"gain": round(self._lm, 1), "scale": "dB", "inverted": False}}], "sub": []}}

    async def set_preview(self, on: bool | None = None) -> str:
        """A/B: corrected (on) or bypassed (off); toggles without an argument. Only on the result and applied screens."""
        if self.step not in ("result", "applied"):
            raise RcError("NO CORRECTION TO COMPARE")
        want = (self.preview != "on") if on is None else bool(on)
        if self.step == "result":
            await self.host.set_override({"room": {"mains": self.result["filters"], "sub": []}} if want else self._bypass())
        else:
            await self.host.set_override(None if want else self._bypass())
        self.preview = "on" if want else "off"
        return self.preview

    async def apply(self) -> dict:
        if self.step != "result" or not self.result:
            raise RcError("NOTHING TO APPLY")
        r, rc, mode = self.result, self._rc(), self.host.mode()
        bands, pre = rcmath.bands_from_filters(r["filters"])
        issues = rcmath.guard_issues(bands, pre, min_hz=float(rc["min_hz"]), max_hz=float(rc["max_hz"]), max_boost_db=float(rc["max_boost_db"]))
        if issues:
            raise RcError("GUARD RAIL: " + issues[0])
        if not bands and pre > -0.05:
            raise RcError("NOTHING TO CORRECT: WITHIN TOLERANCE OF THE TARGET")
        prev = read_active(mode)
        self._lm = float(r["level_match_db"])
        meta = {"created": int(self.wall()), "bands": len(bands), "limit_hz": r["limit_hz"], "target": r["target_name"], "positions": r["positions"],
                "preamp_db": pre, "uncalibrated": r["uncalibrated"], "mode": mode, "level_match_db": r["level_match_db"]}
        data = {"mains": r["filters"], "sub": [], "meta": meta}
        await asyncio.to_thread(self._save, mode, data, prev, bool(rc.get("enabled")))
        self._invalidate()
        await self.host.set_setting("room_correction.enabled", True)
        await self.host.set_override(None)
        self.step, self.preview = "applied", "on"
        return {"bands": len(bands), "mode": mode}

    @staticmethod
    def _save(mode: str, data: dict, prev: dict | None, prev_enabled: bool) -> None:
        # the undo slot first (it survives a restart): what was there, and whether it was switched on
        atomic_write_json(prev_file(mode), {"prev": prev, "prev_enabled": prev_enabled})
        atomic_write_json(room_file(mode), data)

    async def undo(self) -> None:
        """Back to what was active before the last APPLY (the old profile, or no correction at all)."""
        mode = self.host.mode()
        try:
            slot = read_json(prev_file(mode), None)
        except ValueError:
            slot = None
        if not isinstance(slot, dict) or "prev" not in slot:
            raise RcError("NOTHING TO UNDO")
        await asyncio.to_thread(self._restore, mode, slot["prev"])
        self._invalidate()
        # back to the setting as it was before APPLY (the effective value is recorded; a value equal to the default drops the
        # override from settings.json, so a first-ever APPLY leaves no `enabled` key behind after UNDO)
        await self.host.set_setting("room_correction.enabled", bool(slot.get("prev_enabled", True)))
        await self.host.set_override(None)
        self.step = "idle"
        self._reset_session()

    @staticmethod
    def _restore(mode: str, prev: dict | None) -> None:
        if prev is None:
            room_file(mode).unlink(missing_ok=True)
        else:
            atomic_write_json(room_file(mode), prev)
        prev_file(mode).unlink(missing_ok=True)

    async def discard(self) -> None:
        if self.step != "result":
            raise RcError("NOTHING TO DISCARD")
        await self._end_session()
        self._reset_session()
        self.step = "idle"

    async def done(self) -> None:
        """Leave the APPLIED screen (the correction stays, UNDO stays available until the next run)."""
        if self.step != "applied":
            raise RcError("NOTHING TO FINISH")
        await self._end_session()
        self._reset_session()
        self.step = "idle"

    async def disable(self) -> None:
        """Correction off (the file stays; the room_correction.enabled switch turns it back on)."""
        await self.host.set_setting("room_correction.enabled", False)
        if self.step == "applied":
            self.preview = "off"
            await self.host.set_override(None)

    # ---- microphone calibration file (upload window)
    def lan_urls(self) -> list[str]:
        """Where a phone reaches the upload page: the primary LAN address, then `<host>.local` when avahi is there. Empty without
        a LAN address."""
        ips = [ip for ip in self.host.lan_ips() if ip]
        if not ips:
            return []
        port = self._port if self._runner is not None and self._port else int(self._rc().get("upload_port", CAL_PORT))
        urls = [f"http://{ips[0]}:{port}/cal"]
        if (name := self.host.mdns_name()):
            urls.append(f"http://{name}:{port}/cal")
        return urls

    async def _start_listener(self) -> None:
        """A second HTTP server on all interfaces that serves ONLY /cal (no /ws, no /api, no shell)."""
        await self._stop_listener()
        port = int(self._rc().get("upload_port", CAL_PORT))
        app = web.Application(client_max_size=CAL_MAX_POST)
        app.router.add_route("*", "/cal", self.cal_http)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=1.0)
        await runner.setup()
        try:
            site = web.TCPSite(runner, self._listen_host, port)
            await site.start()
        except OSError as e:
            await runner.cleanup()
            raise RcError(f"PORT {port} IS IN USE") from e
        self._runner, self._port = runner, site._server.sockets[0].getsockname()[1]

    async def _stop_runner(self, runner: web.AppRunner | None) -> None:
        """Clean up exactly this runner; a newer one started meanwhile is left alone."""
        if runner is None:
            return
        if self._runner is runner:
            self._runner, self._port = None, None
        await runner.cleanup()

    async def _stop_listener(self) -> None:
        await self._stop_runner(self._runner)

    def _stop_listener_soon(self) -> None:
        """From a request handler of the listener itself (or a timer): stop the CURRENT runner after the reply has gone out."""
        if self._runner is not None:
            t = asyncio.ensure_future(self._stop_runner(self._runner))
            self._stoppers.add(t)
            t.add_done_callback(self._stoppers.discard)

    def _expire(self) -> None:
        if not self.cal_window_open():
            self._stop_listener_soon()
        self._changed()

    async def cal_open(self) -> dict:
        self._need_numpy()
        if not self.host.lan_ips():
            raise RcError("NO NETWORK ADDRESS: CONNECT WI-FI OR ETHERNET")
        await self._start_listener()
        self._cal_pending, self._cal_error = None, None
        self._cal_until = self.clock() + self.cal_window_s
        if self._cal_timer:
            self._cal_timer.cancel()
        self._cal_timer = asyncio.get_running_loop().call_later(self.cal_window_s + 0.05, self._expire)
        return {"seconds": self.cal_window_s, "urls": self.lan_urls()}

    async def cal_close(self) -> None:
        self._cal_until = 0.0
        await self._stop_listener()

    def close_window(self) -> None:
        self._cal_until = 0.0
        self._stop_listener_soon()
        self._changed()

    def notify(self) -> None:
        self._changed()

    async def cal_http(self, request: web.Request) -> web.Response:
        """GET /cal: the upload form; POST /cal: one multipart text file. Only while the window is open; also served on 127.0.0.1:8080."""
        if not self.cal_window_open():
            return web.Response(status=404, text="calibration upload window is not open")
        if request.method == "GET":
            return web.Response(text=self.cal_page(), content_type="text/html", headers={"Cache-Control": "no-store"})
        if request.method != "POST":
            return web.Response(status=405)
        if (request.content_length or 0) > CAL_MAX_POST:
            self._cal_error = "FILE TOO LARGE (MAX 200 KB)"
            self._changed()
            return web.Response(status=413, text="file too large (max 200 KB)")
        data, name = b"", ""
        try:
            part = await (await request.multipart()).next()
            if part is None:
                raise ValueError("no file")
            name = part.filename or ""
            while chunk := await part.read_chunk(32768):
                data += chunk
                if len(data) > 200 * 1024 + 1:
                    break
        except Exception:
            return web.Response(status=400, text="bad upload")
        try:
            await self.cal_upload(data, name)
        except RcError as e:
            self.notify()
            return _reply_page("File rejected", str(e), 400)
        self.notify()
        return _reply_page("Uploaded", "Continue on the panel.")

    def cal_page(self) -> str:
        return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>amber</title>"
                "<body style='font:20px monospace;background:#000;color:#ffb000;padding:24px'><h2>MIC CALIBRATION FILE</h2>"
                "<p>Choose the .txt file for your UMIK-1 (0 or 90 degree).</p>"
                "<form method=post enctype=multipart/form-data><input type=file name=f accept='.txt,text/plain' required>"
                "<p><button style='font:inherit;padding:8px 24px'>UPLOAD</button></form>")

    async def cal_upload(self, data: bytes, filename: str) -> str:
        """The POST body of /cal. Returns a line for the reply page. An accepted file closes the window (one file per window); a rejected
        one leaves window and listener open (same timeout) so the phone can try again."""
        if not self.cal_window_open():
            raise RcError("THE UPLOAD WINDOW IS CLOSED")
        try:
            cal = rcmath.parse_cal(data)
        except rcmath.CalError as e:
            self._cal_error, self._cal_pending = str(e), None
            self._changed()
            raise RcError(str(e))
        self._cal_until = 0.0
        self._stop_listener_soon()
        dev = self._device()
        usb = self.audio.usb_serial(dev["id"]) if dev else None
        mismatch = bool(cal["serial"] and usb and cal["serial"] != usb)
        self._cal_error = None
        self._cal_pending = {"data": data, "serial": cal["serial"], "f_lo": cal["f_lo"], "f_hi": cal["f_hi"], "rows": len(cal["freqs"]),
                             "orientation": guess_orientation(filename), "filename": (filename or "")[:60], "serial_mismatch": mismatch, "mic_serial": usb}
        self._changed()
        return "OK"

    async def cal_accept(self, orientation: str, confirm: bool = False) -> dict:
        p = self._cal_pending
        if p is None:
            raise RcError("NO FILE WAITING")
        if orientation not in ("0", "90"):
            raise RcError("ORIENTATION MUST BE 0 OR 90")
        if p["serial_mismatch"] and confirm is not True:
            raise RcError(f"SERIAL {p['serial']} IS NOT THE CONNECTED MIC ({p['mic_serial']}): CONFIRM")
        name = cal_name(p["serial"], orientation)
        await asyncio.to_thread(atomic_write_bytes, paths.ROOM_CORRECTION / name, p["data"])     # saved unchanged
        self._invalidate()
        await self.host.set_setting("room_correction.cal_file", name)
        self._cal_pending = None
        return {"name": name}

    async def cal_reject(self) -> None:
        self._cal_pending = self._cal_error = None

    async def cal_select(self, name: str) -> None:
        if name not in {f["name"] for f in list_cal_files()}:
            raise RcError("NO SUCH CALIBRATION FILE")
        await self.host.set_setting("room_correction.cal_file", name)

    async def cal_delete(self, name: str) -> None:
        if name not in {f["name"] for f in list_cal_files()}:
            raise RcError("NO SUCH CALIBRATION FILE")
        await asyncio.to_thread((paths.ROOM_CORRECTION / name).unlink, True)
        self._invalidate()
        if self._rc().get("cal_file") == name:
            await self.host.set_setting("room_correction.cal_file", "")

    async def stop(self) -> None:
        await self._stop_meter()
        await self._stop_task()
        if self._cal_timer:
            self._cal_timer.cancel()
        self._cal_until = 0.0
        await self._stop_listener()


def empty_state(available: bool = False) -> dict:
    return {"available": available, "step": "idle"}
