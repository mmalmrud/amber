"""snd-aloop options (system/etc/modprobe.d/amber-aloop.conf) and the guarded live reload.

The module's parameters are fixed when it loads, so a changed options line needs a reload, which interrupts the main chain
(PipeWire holds the player side, CamillaDSP the capture side). The installer therefore compares the loaded parameters with
the file on every run (convergent) and reloads only when nothing is playing (backend /api/state), stopping and restarting in
the installer's usual order; otherwise it falls back to "reboot needed" with a warning."""
from __future__ import annotations

import re

from .context import Context

PARAMS = ("index", "id", "enable", "pcm_substreams", "timer_source")
CONF = "/etc/modprobe.d/amber-aloop.conf"
USER_AUDIO = ["amber-soloist.service", "mpd.service", "pipewire.socket", "pipewire-pulse.socket", "pipewire.service",
              "pipewire-pulse.service", "wireplumber.service"]


def parse_options(text: str) -> dict[str, list[str]]:
    """`options snd-aloop a=1,2 b=x` -> {"a": ["1", "2"], "b": ["x"]} (the last options line wins per parameter)."""
    out: dict[str, list[str]] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("options") or "snd-aloop" not in line.split()[:2] + line.split()[1:2]:
            continue
        for tok in line.split()[2:]:
            if "=" in tok:
                k, v = tok.split("=", 1)
                out[k] = v.split(",")
    return out


def loaded_params(ctx: Context) -> dict[str, list[str]] | None:
    """Parameters of the loaded module, None when it is not loaded."""
    base = ctx.target("/sys/module/snd_aloop/parameters")
    if not base.is_dir():
        return None
    out = {}
    for p in PARAMS:
        try:
            out[p] = (base / p).read_text().strip().split(",")
        except OSError:
            out[p] = []
    return out


def _norm(v: str) -> str:
    if v in ("(null)", "null"):
        return ""
    return {"Y": "1", "N": "0"}.get(v, v)         # bool arrays read back from sysfs as Y/N


def differs(wanted: dict, loaded: dict) -> bool:
    """True if a wanted parameter is not what the loaded module has (the loaded arrays are padded with defaults). A parameter
    the file does not mention must be at its default: only timer_source is checked for that (unset)."""
    for key in PARAMS:
        want = wanted.get(key)
        got = [_norm(x) for x in loaded.get(key, [])]
        if want is None:
            if key == "timer_source" and any(got):
                return True
            continue
        want = [_norm(x) for x in want]
        if got[:len(want)] != want:
            return True
    return False


def reload_needed(ctx: Context) -> bool:
    try:
        wanted = parse_options(ctx.target(CONF).read_text())
    except OSError:
        return False
    loaded = loaded_params(ctx)
    return bool(wanted) and loaded is not None and differs(wanted, loaded)


def backend_playing_now() -> bool:
    try:
        from amber import soloist_update
        return bool(soloist_update.backend_playing())
    except Exception:
        return False


def reload(ctx: Context, playing=None) -> list[str]:
    """Reload snd-aloop with the file's options if they differ from the loaded ones and nothing is playing. Stops the units that
    hold the loopbacks, unloads and loads the module, and marks them for restart (finish.restart does that, in its usual order).
    Not idle or unload refused: a warning and `reboot_needed`."""
    if ctx.check or not ctx.live or not reload_needed(ctx):
        return []
    if (playing or backend_playing_now)():
        ctx.warn("snd-aloop options changed but audio is playing: reload skipped; run the installer again when idle or reboot")
        ctx.reboot_needed = True
        return []
    run = ctx.runner.run
    env = {"XDG_RUNTIME_DIR": f"/run/user/{ctx.uid}", "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{ctx.uid}/bus"}
    for u in ("amber-backend.service", "amber-bridge@*.service", "camilladsp.service"):
        run(["systemctl", "stop", u], sudo=True)
    run(["systemctl", "--user", "stop", *USER_AUDIO], env=env)
    r = run(["modprobe", "-r", "snd-aloop"], sudo=True)
    if r.rc != 0:
        ctx.warn(f"could not unload snd-aloop ({r.err.strip()}): reboot to apply the new options")
        ctx.reboot_needed = True
    else:
        r = run(["modprobe", "snd-aloop"], sudo=True)
        if r.rc != 0:
            ctx.warn(f"could not load snd-aloop ({r.err.strip()})")
    ctx.restart.update({"camilladsp.service", "amber-backend.service"})
    ctx.user_restart.update(USER_AUDIO)
    return ["reloaded snd-aloop (new options)"]


def pending(ctx: Context) -> list[str]:
    """For --check: the options differ from the loaded module."""
    return ["snd-aloop options differ from the loaded module (reload when idle)"] if ctx.check and ctx.live and reload_needed(ctx) else []
