"""Restart only what changed, record the install state, offer a reboot."""
from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path

from . import aloop
from .context import Context


def boot_id(ctx: Context) -> str:
    try:
        return ctx.target("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def read_state(ctx: Context) -> dict:
    try:
        return json.loads((ctx.data / "install-state.json").read_text())
    except (OSError, ValueError):
        return {}


def load_pending_reboot(ctx: Context):
    """A reboot asked for by an earlier run still counts until the machine has rebooted."""
    st = read_state(ctx)
    if st.get("reboot_needed") and st.get("boot_id") == boot_id(ctx) and boot_id(ctx):
        ctx.reboot_needed = True


def git_rev(ctx: Context) -> str:
    r = ctx.runner.run(["git", "rev-parse", "HEAD"], cwd=str(ctx.repo))
    return r.out.strip() if r.rc == 0 and r.out.strip() else "unknown"


def running_backend_version(url: str = "http://127.0.0.1:8080/api/state", timeout: float = 3.0) -> str | None:
    """The `version` (short git sha) the running backend loaded at its start; None when it is unreachable."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            v = json.load(r).get("version")
        return v if isinstance(v, str) and v else None
    except Exception:
        return None


def backend_restart_reasons(ctx: Context) -> list[str]:
    """Why the running backend (which imported the old code and settings) must be restarted.

    The recorded install rev says what the last installer run saw; the running backend's own version says what it actually
    loaded. Either differing from HEAD means stale code, so the update never ends with a backend that still runs old files."""
    reasons = []
    rev = git_rev(ctx)
    if read_state(ctx).get("rev") != rev:
        reasons.append("new version")
    else:
        running = running_backend_version()
        if running and running != "dev" and rev != "unknown" and not rev.startswith(running):
            reasons.append("running backend is stale")
    if ctx.requirements_changed:
        reasons.append("requirements reinstalled")
    if ctx.settings_migrated:
        reasons.append("settings migrated")
    return reasons


def restart(ctx: Context) -> list[str]:
    """Restart marked units. Returns descriptions (what happened, or would happen)."""
    if not (ctx.check or not ctx.live) and backend_restart_reasons(ctx):
        ctx.restart.add("amber-backend.service")      # camilladsp restarts only when its own files changed
    if ctx.check or not ctx.live:
        return []
    changes = aloop.reload(ctx)                        # may add camilladsp, the backend and the user audio units to the restarts
    system = sorted(ctx.restart, key=lambda u: (u == "amber-backend.service", u))
    user = sorted(ctx.user_restart)
    if ctx.target("/proc/modules").exists() and "snd_aloop" not in ctx.target("/proc/modules").read_text():
        ctx.runner.run(["modprobe", "snd-aloop"], sudo=True)
    for u in system:
        r = ctx.runner.run(["systemctl", "try-restart" if "@" in u else "restart", u], sudo=True)
        changes.append(f"restarted {u}" if r.rc == 0 else f"could not restart {u}")
        if r.rc != 0:
            ctx.warn(f"restart {u} failed: {r.err.strip()}")
    env = {"XDG_RUNTIME_DIR": f"/run/user/{ctx.uid}",
           "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{ctx.uid}/bus"}
    if ctx.user_units_changed:
        ctx.runner.run(["systemctl", "--user", "daemon-reload"], env=env)
    for u in user:
        r = ctx.runner.run(["systemctl", "--user", "restart", u], env=env)
        if r.rc != 0:
            ctx.warn(f"user unit {u} not restarted (no user session yet; it starts at next login)")
    return changes


def write_state(ctx: Context, changed: bool):
    prev = read_state(ctx)
    rev = git_rev(ctx)
    wanted_reboot = ctx.reboot_needed
    if (not changed and prev.get("rev") == rev
            and prev.get("reboot_needed") == wanted_reboot
            and prev.get("eeprom_pending") == ctx.eeprom_pending):
        return
    state = {
        "rev": rev,
        "previous_rev": prev.get("rev") if prev.get("rev") != rev else prev.get("previous_rev"),
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "reboot_needed": wanted_reboot,
        "boot_id": boot_id(ctx),
    }
    if prev.get("soloist"):                      # written by the soloist step / timer, not ours to drop
        state["soloist"] = prev["soloist"]
    if ctx.eeprom_pending:
        state["eeprom_pending"] = ctx.eeprom_pending
    path = ctx.data / "install-state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def offer_reboot(ctx: Context, no_prompt: bool) -> bool:
    if not ctx.reboot_needed:
        return False
    print("A reboot is needed to finish (boot config, groups or EEPROM).")
    if ctx.check or no_prompt or not ctx.interactive or ctx.yes or not ctx.live:
        print("Reboot when convenient: sudo reboot")
        return False
    if input("Reboot now? [y/N] ").strip().lower() == "y":
        ctx.runner.run(["systemctl", "reboot"], sudo=True)
        return True
    return False
