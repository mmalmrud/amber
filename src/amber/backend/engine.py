"""Status of the Spotify engine (the Soloist binary) for the UI: version, days until it expires, last update check.

Sources: `install-state.json` section "soloist" (written by the installer step and by `amber.soloist_update`: version, build,
build_date, expires, checked, check_ok, restart_pending) and, when that has no expiry yet, `soloist --version`. Reading is blocking
I/O: the controller calls `read_engine` through `asyncio.to_thread`, a few times an hour, and keeps the result; `days_left` is
recomputed from `expires` for every snapshot (`with_days_left`).
Builds expire 90 days after their build date; the warning thresholds live here so the shell and the tests share them.
"""
from __future__ import annotations

import time
from pathlib import Path

from amber import paths, soloist_update as su

WARN_DAYS = 14               # below this many days left the shell shows a dismissable warning
STALE_CHECK_S = 21 * 86400   # an update check older than this counts as failed (the timer runs weekly)


def read_engine(state_path: Path | None = None, binary: Path | None = None) -> dict:
    """{"installed", "version", "build_date", "expires", "checked", "check_ok", "restart_pending"}; unknown values are None."""
    sec = su.read_state(state_path or paths.INSTALL_STATE).get("soloist")
    sec = sec if isinstance(sec, dict) else {}
    binary = binary or su.default_paths()["binary"]
    out = {"installed": binary.exists(), "version": sec.get("version"), "build_date": sec.get("build_date"),
           "expires": sec.get("expires"), "checked": sec.get("checked"), "check_ok": sec.get("check_ok"),
           "restart_pending": bool(sec.get("restart_pending"))}
    if out["installed"] and not isinstance(out["expires"], (int, float)):
        v = su.run_version(binary)                       # no record yet (installed by hand): ask the binary
        if v is not None:
            out.update(version=v.version, build_date=v.date, expires=int(v.expires_at))
    for k in ("expires", "checked"):
        if not isinstance(out[k], (int, float)) or isinstance(out[k], bool):
            out[k] = None
    return out


def with_days_left(info: dict, now: float | None = None) -> dict:
    """`info` plus whole `days_left` (floor, may be negative once expired) and `warn`: None | "expiring" | "check_failed"."""
    now = time.time() if now is None else now
    exp = info.get("expires")
    days = int((exp - now) // 86400) if exp is not None else None
    warn = None
    if info.get("installed"):
        if days is not None and days < WARN_DAYS:
            warn = "expiring"
        elif info.get("check_ok") is False or (info.get("checked") is not None and now - info["checked"] > STALE_CHECK_S):
            warn = "check_failed"
    return {**info, "days_left": days, "warn": warn}
