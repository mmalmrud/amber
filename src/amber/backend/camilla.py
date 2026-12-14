"""CamillaDSP websocket client (pycamilladsp is synchronous: calls run in a worker thread).

Absence is normal (no Pi, CamillaDSP not started yet): every method returns quietly and
`connected` is False; `ensure_connected()` retries. `MockCamilla` is a drop-in fake for dev/tests.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

try:                                   # optional: lets the backend start without it
    import camilladsp as _cdsp
except ImportError:                    # pragma: no cover
    _cdsp = None

# CamillaDSP answering "Error" (bad config, bad argument) is not a lost connection
_REJECTED: tuple = (_cdsp.CamillaError,) if _cdsp else ()
CALL_TIMEOUT_S = 2.0                   # a stuck websocket must not hold the lock (poweroff needs it)
CONFIG_TIMEOUT_S = 5.0                 # loading a config takes longer than a volume change

log = logging.getLogger("amber.camilla")

MAIN, AUX1, AUX2, AUX3 = 0, 1, 2, 3


class CamillaClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 1234):
        self.host, self.port = host, port
        self.connected = False
        self._client = _cdsp.CamillaClient(host, port) if _cdsp else None
        self._lock = asyncio.Lock()
        self._warned = False
        self.config_error: str | None = None   # why CamillaDSP rejected the last set_config, if it did

    async def _call(self, fn, *args, default=None, timeout: float = CALL_TIMEOUT_S, raise_rejected: bool = False):
        """Run a blocking pycamilladsp call. A rejected request (CamillaError) keeps the connection and
        returns default (or raises if raise_rejected); a lost or stuck connection is dropped, returns default."""
        if not self.connected or self._client is None:
            return default
        async with self._lock:
            try:
                return await asyncio.wait_for(asyncio.to_thread(fn, *args), timeout)
            except _REJECTED as e:
                if raise_rejected:
                    raise
                log.warning("CamillaDSP rejected a request (%s)", e)
                return default
            except asyncio.TimeoutError:
                log.warning("CamillaDSP call timed out after %.0f s; will reconnect", timeout)
            except Exception as e:    # websocket closed, CamillaDSP restarted...
                log.warning("CamillaDSP call failed (%s); will reconnect", e)
            self.connected = False
            return default

    async def ensure_connected(self) -> bool:
        """Try to connect if not connected. Returns True only on a fresh (re)connect."""
        if self.connected or self._client is None:
            if self._client is None and not self._warned:
                log.warning("pycamilladsp is not installed; running without CamillaDSP")
                self._warned = True
            return False
        async with self._lock:
            try:
                await asyncio.wait_for(asyncio.to_thread(self._client.connect), CALL_TIMEOUT_S)
            except Exception as e:
                if not self._warned:
                    log.info("CamillaDSP not reachable at %s:%s (%s); will keep trying", self.host, self.port, e)
                    self._warned = True
                return False
        self.connected = True
        self._warned = False
        log.info("connected to CamillaDSP")
        return True

    async def set_config(self, cfg: dict) -> bool:
        """True if CamillaDSP now runs `cfg`. False if it rejected it (connection kept, `config_error`
        says why; the previous config keeps running) or the connection is gone (`connected` is False)."""
        self.config_error = None
        try:
            ok = await self._call(self._client.config.set_active, cfg, default=False,
                                  timeout=CONFIG_TIMEOUT_S, raise_rejected=True)
        except _REJECTED as e:
            self.config_error = str(e) or "rejected"
            return False
        return ok is not False

    def _load_file_if_inactive(self, path: str) -> bool:
        st = self._client.general.state()
        if getattr(st, "name", str(st)).upper() != "INACTIVE" and self._client.config.file_path():
            return False
        self._client.config.set_file_path(path)
        self._client.general.reload()
        return True

    async def ensure_active_config(self, path) -> bool:
        """If CamillaDSP has no config (state Inactive / no config path), load `path`. True if it did."""
        return bool(await self._call(self._load_file_if_inactive, str(path), default=False))

    async def set_main_volume(self, db: float) -> None:
        await self._call(self._client.volume.set_main_volume, db)

    async def set_main_mute(self, on: bool) -> None:
        await self._call(self._client.volume.set_main_mute, on)

    async def set_fader(self, fader: int, *, db: float | None = None, mute: bool | None = None) -> None:
        if db is not None:
            await self._call(self._client.volume.set_volume, fader, db)
        if mute is not None:
            await self._call(self._client.volume.set_mute, fader, mute)

    async def clipped_samples(self) -> int | None:
        return await self._call(self._client.status.clipped_samples)

    async def reset_clipped(self) -> None:
        """Zero CamillaDSP's own clipped-samples counter (pycamilladsp >= 2.0 has status.reset_clipped_samples)."""
        fn = getattr(self._client.status, "reset_clipped_samples", None) if self._client else None
        if fn is not None:
            await self._call(fn)

    async def capture_rms_db(self) -> float | None:
        levels = await self._call(self._client.levels.capture_rms)
        return max(levels) if levels else None

    def _stop_reason_blocking(self) -> str | None:
        st = self._client.general.state()
        if getattr(st, "name", str(st)).upper() != "INACTIVE":
            return None
        return str(self._client.general.stop_reason())

    async def playback_error(self) -> str | None:
        """Why CamillaDSP stopped, when it is Inactive because its playback device failed to open (e.g. the loopback leg is still held
        at another rate by a reader): the text of the error, else None. CamillaDSP does not retry by itself."""
        why = await self._call(self._stop_reason_blocking, default=None)
        return why if why and "PlaybackError" in why else None

    async def state(self) -> str:
        """running | idle | stopped | offline"""
        st = await self._call(self._client.general.state, default=None)
        if st is None:
            return "offline"
        name = getattr(st, "name", str(st)).upper()
        return {"RUNNING": "running", "PAUSED": "idle", "INACTIVE": "idle", "STARTING": "idle"}.get(name, "stopped")

    async def close(self) -> None:
        if self._client is not None and self.connected:
            self.connected = False
            try:
                await asyncio.wait_for(asyncio.to_thread(self._client.disconnect), CALL_TIMEOUT_S)
            except Exception:
                pass


class MockCamilla:
    """In-memory stand-in with the same async interface; records what was asked of it."""

    def __init__(self):
        self.connected = True
        self.config: dict | None = None
        self.config_error: str | None = None
        self.configs_set = 0
        self.main_db = -99.0
        self.main_mute = False
        self.faders: dict[int, dict[str, Any]] = {i: {"db": 0.0, "mute": False} for i in (AUX1, AUX2, AUX3)}
        self.clipped = 0
        self.clip_resets = 0
        self.rms_db = -120.0
        self.proc_state = "running"
        self.reject_configs = False
        self.playback_errors: list[str] = []          # tests: what playback_error() returns, one entry per call

    async def playback_error(self) -> str | None:
        return self.playback_errors.pop(0) if self.playback_errors else None

    async def ensure_connected(self) -> bool:
        return False

    async def ensure_active_config(self, path) -> bool:
        self.loaded_path = str(path) if self.config is None else None
        return self.loaded_path is not None

    async def set_config(self, cfg: dict) -> bool:
        if self.reject_configs:
            self.config_error = "mock rejection"
            return False
        self.config_error = None
        self.config = cfg
        self.configs_set += 1
        return True

    async def set_main_volume(self, db: float) -> None:
        self.main_db = db

    async def set_main_mute(self, on: bool) -> None:
        self.main_mute = on

    async def set_fader(self, fader: int, *, db: float | None = None, mute: bool | None = None) -> None:
        if db is not None:
            self.faders[fader]["db"] = db
        if mute is not None:
            self.faders[fader]["mute"] = mute

    async def clipped_samples(self) -> int | None:
        return self.clipped

    async def reset_clipped(self) -> None:
        self.clipped = 0
        self.clip_resets += 1

    async def capture_rms_db(self) -> float | None:
        return self.rms_db

    async def state(self) -> str:
        return self.proc_state

    async def close(self) -> None:
        pass
