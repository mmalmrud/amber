"""Copy every file under system/ to the same path under / (templates), manage units."""
from __future__ import annotations

import os
from pathlib import Path

from .context import Context, StepError
from . import aloop, settings_step

BEGIN, END = "# BEGIN amber", "# END amber"
SPECIAL = ("boot-config.block", "boot-overlays")   # handled by boot_config.py
HOME_DIRS = ["music", ".config/mpd/playlists", ".config/mpd/cache"]
PRIVATE_DIRS = [".config/mpd", ".config/mpd/cache"]
# our own user units (system/home/.config/systemd/user): enabled by symlink, as `systemctl --user enable` would
OWN_USER_UNITS = {"amber-soloist.service": "default.target.wants", "amber-soloist-update.timer": "timers.target.wants"}
# WirePlumber 0.4 (Bookworm) reads Lua config from main.lua.d; 0.5 (Trixie) reads only wireplumber.conf.d and warns about the Lua dir.
# So the Lua files are installed on Bookworm (and when the release is unknown) and removed everywhere else (exact paths, home-relative).
LUA_DIR = "home/.config/wireplumber/main.lua.d/"
OLD_WIREPLUMBER_LUA = [".config/wireplumber/main.lua.d/51-amber.lua"]


def wireplumber_is_old(ctx: Context) -> bool:
    return ctx.codename in ("", "bookworm")


# oneshot system units that are only started on demand: never enabled, never restarted by the installer
# (amber-update.service runs this very installer)
ONESHOT_UNITS = {"amber-update.service", "amber-osupdate@.service"}
GLOBAL_USER_UNITS = ["mpd.service", "pipewire.socket", "pipewire-pulse.socket",
                     "wireplumber.service"]


# The kiosk never shows a mouse pointer (UX2-43). sway draws its seat cursor from the moment it starts until `hide_cursor` first fires, and
# Chromium draws its own before the page's CSS (cursor:none) has loaded, so both use this fully transparent 1x1 Xcursor theme
# (sway config: `seat * xcursor_theme amber-blank`; chromium.sh: XCURSOR_THEME). xcursor files are binary, so the installer generates them.
BLANK_THEME = ".icons/amber-blank"
BLANK_NAMES = ["left_ptr", "default", "arrow", "top_left_arrow", "pointer", "hand", "hand1", "hand2", "text", "xterm", "ibeam", "watch", "wait",
               "progress", "crosshair", "cross", "grab", "grabbing", "move", "fleur", "not-allowed", "help", "question_arrow", "left_ptr_watch",
               "sb_h_double_arrow", "sb_v_double_arrow", "col-resize", "row-resize", "context-menu", "all-scroll"]


def blank_cursor() -> bytes:
    """A one-image Xcursor file: 1x1 pixel, fully transparent (ARGB 0)."""
    import struct
    image = struct.pack("<9I", 36, 0xFFFD0002, 24, 1, 1, 1, 0, 0, 0) + struct.pack("<I", 0)    # header, type, nominal size, version, w, h, xhot, yhot, delay; pixel
    return b"Xcur" + struct.pack("<3I", 16, 0x10000, 1) + struct.pack("<3I", 0xFFFD0002, 24, 28) + image


def blank_cursor_theme(ctx: Context) -> list[str]:
    changes = []
    data = blank_cursor()
    if ctx.write_file(ctx.home / BLANK_THEME / "index.theme", "[Icon Theme]\nName=amber-blank\nComment=Invisible pointer (Amber kiosk)\n", mode=0o644, root=False):
        changes.append(f"~/{BLANK_THEME}/index.theme")
    for name in BLANK_NAMES:
        if ctx.write_file(ctx.home / BLANK_THEME / "cursors" / name, data, mode=0o644, root=False):
            changes.append(f"~/{BLANK_THEME}/cursors/{name}")
    if changes and not ctx.check:
        ctx.reboot_needed = True                      # sway and Chromium read the theme at start
    return changes


def replace_block(text: str, body: str) -> str:
    """Replace the amber block in text (or append it), leaving everything else alone."""
    block = f"{BEGIN}\n{body.rstrip()}\n{END}\n"
    lines = text.splitlines(keepends=True)
    begins = [n for n, l in enumerate(lines) if l.strip() == BEGIN]
    if begins and not any(n > begins[0] and l.strip() == END for n, l in enumerate(lines)):
        raise StepError(f"found '{BEGIN}' without '{END}': the file was edited by hand; "
                        f"fix it (remove the stray '{BEGIN}' line or add '{END}') and re-run")
    try:
        i = next(n for n, l in enumerate(lines) if l.strip() == BEGIN)
        j = next(n for n, l in enumerate(lines) if n > i and l.strip() == END)
    except StopIteration:
        if text and not text.endswith("\n"):
            text += "\n"
        return text + ("\n" if text else "") + block
    return "".join(lines[:i]) + block + "".join(lines[j + 1:])


def action_for(rel: str, ctx: Context):
    """What a changed file requires: restarts or a reboot."""
    name = Path(rel).name
    if rel.startswith("etc/systemd/system/") and rel.endswith("@.service"):
        ctx.units_changed = True
        if name not in ONESHOT_UNITS:                 # amber-osupdate@: an install may be running
            ctx.restart.add(name.replace("@.service", "@*.service"))      # running instances only (systemctl try-restart)
    elif rel.startswith("etc/systemd/system/") and rel.endswith(".service"):
        ctx.units_changed = True
        if name not in ONESHOT_UNITS:                 # restarting it would run (or kill) an update
            ctx.restart.add(name)
    elif rel.startswith("etc/systemd/system/") and rel.endswith(".timer"):
        ctx.units_changed = True
        ctx.restart.add(name)                         # re-read the schedule
    elif rel.startswith("etc/systemd/system/"):
        ctx.units_changed = True
        ctx.reboot_needed = True                      # getty drop-in
    elif rel.startswith(("etc/modules-load.d/", "etc/systemd/logind.conf.d/")):
        ctx.reboot_needed = True
    elif rel.startswith("etc/modprobe.d/"):
        ctx.aloop_check = True                        # snd-aloop options: reloaded live when idle (installer/aloop.py), else a reboot
    elif rel.startswith("etc/systemd/journald.conf.d/"):
        ctx.restart.add("systemd-journald.service")
    elif rel.startswith("etc/bluetooth/"):
        ctx.restart.add("bluetooth.service")          # only when this file changed (bluetoothd reads it at start)
    elif rel.startswith("etc/dconf/db/"):
        ctx.dconf_update = True
    elif rel.startswith("home/.config/systemd/user/"):
        ctx.user_units_changed = True
        if name in OWN_USER_UNITS:                    # not the oneshot update service: restarting it would run an update
            ctx.user_restart.add(name)
        elif rel.startswith("home/.config/systemd/user/mpd.service.d/"):
            ctx.user_restart.add("mpd.service")       # Restart= is read when the service starts
    elif rel.startswith("home/.config/mpd/"):
        ctx.user_restart.add("mpd.service")
    elif rel.startswith(("home/.config/pipewire/", "home/.config/wireplumber/")):
        ctx.user_restart.update({"pipewire.service", "wireplumber.service"})


STARTUP_GAIN_CEILING_DB = -20.0     # the schema maximum of audio.startup_volume_db


def startup_gain_db(audio: dict) -> str:
    """audio.startup_volume_db for camilladsp.service's -g, never above the safe ceiling."""
    return str(min(float(audio.get("startup_volume_db", -40.0)), STARTUP_GAIN_CEILING_DB))


def systemd_quote(value: str) -> str:
    """Text for use inside "..." in a unit's ExecStart: escape the characters systemd treats specially."""
    return (value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
            .replace("\n", " "))


def enable_own_user_units(ctx: Context) -> list[str]:
    """`systemctl --user enable` equivalent that needs no user bus: the .wants symlinks."""
    changes = []
    udir = ctx.target(ctx.home / ".config/systemd/user")
    for unit, wants in OWN_USER_UNITS.items():
        if not (udir / unit).is_file():
            continue
        link = udir / wants / unit
        if link.is_symlink() and os.readlink(link) == f"../{unit}":
            continue
        changes.append(f"enable user unit {unit}")
        if not ctx.check:
            link.parent.mkdir(parents=True, exist_ok=True)
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to(f"../{unit}")
            ctx.user_units_changed = True
            ctx.user_restart.add(unit)
    return changes


def run(ctx: Context) -> list[str]:
    changes = []
    base = ctx.repo / "system"
    audio = settings_step.effective(ctx).get("audio", {})
    spotify = settings_step.effective(ctx).get("spotify", {})
    eff = settings_step.effective(ctx)
    extra = {"AMBER_SAMPLE_RATE": str(audio.get("sample_rate", 48000)),
             "AMBER_STARTUP_GAIN_DB": startup_gain_db(audio),
             "AMBER_SPOTIFY_NAME": systemd_quote(str(spotify.get("device_name", "Amber"))),
             "AMBER_SPOTIFY_PORT": str(spotify.get("ws_port", 9090))}

    for src in sorted(p for p in base.rglob("*") if p.is_file()):
        rel = src.relative_to(base).as_posix()
        if rel.split("/")[0] in SPECIAL:
            continue
        if rel.startswith(LUA_DIR) and not wireplumber_is_old(ctx):
            continue
        text = ctx.render(src.read_text(), extra)
        if rel.startswith("home/.bash_profile.d/"):
            if write_profile_block(ctx, text):
                changes.append("login hook in shell profile")
            continue
        if rel.startswith("home/"):
            dest = ctx.home / rel[len("home/"):]
            mode = 0o755 if text.startswith("#!") else 0o644
            changed = ctx.write_file(dest, text, mode=mode, root=False)
        else:
            changed = ctx.write_file("/" + rel, text, mode=0o644)
        if changed:
            changes.append(rel)
            if not ctx.check:
                action_for(rel, ctx)

    changes += blank_cursor_theme(ctx)
    changes += multi_asound(ctx, eff)
    changes += aloop.pending(ctx)

    for d in HOME_DIRS:
        if ctx.ensure_dir(ctx.home / d):
            changes.append(f"mkdir ~/{d}")
    # MPD keeps NAS mounts, SMB login included, in its state file and names its per-mount cache after the storage uri: only the user may enter
    for d in PRIVATE_DIRS:
        path = ctx.target(ctx.home / d)
        if path.is_dir() and (path.stat().st_mode & 0o077):
            if not ctx.check:
                path.chmod(0o700)
            changes.append(f"chmod 700 ~/{d}")

    changes += retire_files(ctx)
    changes += enable_own_user_units(ctx)
    changes += dconf(ctx)
    changes += units(ctx)
    return changes


MULTI_ASOUND = "/etc/alsa/conf.d/60-amber-multi.conf"


def multi_asound(ctx: Context, eff: dict) -> list[str]:
    """The ALSA `multi` PCMs of the main playback with extra output cards (camilla_gen.multi_asound), from the settings."""
    core = settings_step.load_core(ctx)
    if core is None or not hasattr(core.camilla_gen, "multi_asound"):
        return []
    text = core.camilla_gen.multi_asound((eff.get("outputs") or {}).get("multi_device", "amber_multi"),
                                         (eff.get("services") or {}).get("loopback_extra", "Loopback2"))
    if ctx.write_file(MULTI_ASOUND, text, mode=0o644):
        return [MULTI_ASOUND.lstrip("/")]
    return []


def retire_files(ctx: Context) -> list[str]:
    """Remove the WirePlumber 0.4 Lua config where WirePlumber is 0.5 or newer; convergent: nothing to do once it is gone."""
    changes = []
    for rel in ([] if wireplumber_is_old(ctx) else OLD_WIREPLUMBER_LUA):
        f = ctx.target(ctx.home / rel)
        if not (f.is_file() or f.is_symlink()):
            continue
        changes.append(f"remove retired ~/{rel}")
        if not ctx.check:
            f.unlink()
            ctx.user_restart.update({"pipewire.service", "wireplumber.service"})
    return changes


def dconf(ctx: Context) -> list[str]:
    """Compile /etc/dconf/db/local.d into the binary db when it changed or was never compiled.
    System-wide defaults need no running session, so squeekboard's layout applies at the next login."""
    if not ctx.live or not (ctx.repo / "system/etc/dconf/db/local.d").is_dir():
        return []
    compiled = ctx.target("/etc/dconf/db/local").exists()
    if not (ctx.dconf_update or not compiled):
        return []
    if not ctx.check:
        r = ctx.runner.run(["dconf", "update"], sudo=True)
        if r.rc != 0:
            ctx.warn(f"dconf update failed (on-screen keyboard layout not applied): {r.err.strip()}")
            return []
        ctx.dconf_update = False
    return ["dconf update"]


def write_profile_block(ctx: Context, body: str) -> bool:
    candidates = [ctx.home / n for n in (".bash_profile", ".bash_login", ".profile")]
    def read(p: Path) -> str | None:
        try:
            return ctx.target(p).read_text()
        except OSError:
            return None
    # the file bash really reads: the first that exists; keep using the one that has our block
    chosen = next((p for p in candidates if read(p) and BEGIN in read(p)), None) \
        or next((p for p in candidates if read(p) is not None), candidates[0])
    return ctx.write_file(chosen, replace_block(read(chosen) or "", body), mode=0o644, root=False)


def units(ctx: Context) -> list[str]:
    """daemon-reload, enable our units, keep Debian's system-wide mpd out of the way."""
    if not ctx.live:
        return []
    changes = []
    run_ = ctx.runner.run
    if ctx.units_changed and not ctx.check:
        run_(["systemctl", "daemon-reload"], sudo=True)

    # templates (amber-bridge@.service) have no [Install]: the backend starts their instances
    ours = sorted(p.name for p in (ctx.repo / "system/etc/systemd/system").glob("*.service") if "@" not in p.name and p.name not in ONESHOT_UNITS)
    for u in ours:
        if run_(["systemctl", "is-enabled", u]).out.strip() != "enabled":
            changes.append(f"enable {u}")
            if not ctx.check:
                run_(["systemctl", "enable", u], sudo=True)
                ctx.restart.add(u)

    for t in sorted(p.name for p in (ctx.repo / "system/etc/systemd/system").glob("*.timer")):
        if run_(["systemctl", "is-enabled", t]).out.strip() != "enabled":
            changes.append(f"enable {t}")
            if not ctx.check:
                run_(["systemctl", "enable", t], sudo=True)
                ctx.restart.add(t)

    if run_(["systemctl", "is-enabled", "mpd.service"]).out.strip() == "enabled":
        changes.append("disable system-wide mpd.service")
        if not ctx.check:
            run_(["systemctl", "disable", "--now", "mpd.service", "mpd.socket"], sudo=True)

    for u in GLOBAL_USER_UNITS:
        if run_(["systemctl", "--global", "is-enabled", u]).out.strip() != "enabled":
            changes.append(f"enable user unit {u}")
            if not ctx.check:
                r = run_(["systemctl", "--global", "enable", u], sudo=True)
                if r.rc != 0:
                    ctx.warn(f"could not enable user unit {u}: {r.err.strip()}")
                ctx.user_restart.add(u)
    return changes
