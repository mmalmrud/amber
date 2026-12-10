"""Spotify Soloist: API key (asked once), per-user binary in ~/.local/bin, install-state record.

The binary is downloaded here, on the user's device, never committed or redistributed (Spotify's terms).
The units (system/home/.config/systemd/user/amber-soloist*) are copied and enabled by the
`system files` step; this step provides what they need: the key file, the binary, and the key in Soloist's own store.
The key is handed to `soloist setup-api-key` on stdin (stored, obfuscated, in ~/.local/share/soloist/credentials), so
the unit starts Soloist without `-k <key>` and the key is not readable in /proc/<pid>/cmdline.
Without a key (`--yes`, no terminal, or an empty answer) Soloist is skipped with a warning, not a failure.
"""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import platform
import re
import time
from pathlib import Path

from amber import soloist_update as su

from .context import Context, StepError

KEY_RE = re.compile(r"^[A-Za-z0-9_.~+/=:-]{8,}$")     # no spaces, quotes or '#': safe unquoted in an EnvironmentFile
RECHECK_S = 24 * 3600                                  # re-runs of install.sh within a day do not download again


KEY_STORE = Path(".local/share/soloist/credentials/api_key")   # written by `soloist setup-api-key`, under the home


def secrets_file(ctx: Context) -> Path:
    return ctx.data / "secrets" / "soloist.env"


def read_key(path: Path) -> str | None:
    try:
        for l in path.read_text().splitlines():
            if l.startswith("SOLOIST_API_KEY="):
                return l.split("=", 1)[1].strip() or None
    except OSError:
        pass
    return None


def key_fingerprint(key: str) -> str:
    """Short fingerprint, so install-state can tell that the stored key is the current one (the key itself is never recorded)."""
    return hashlib.sha256(("amber-soloist-key:" + key).encode()).hexdigest()[:16]


def _record_fingerprint(state_path: Path, fp: str) -> None:
    st = su.read_state(state_path)
    st["soloist"] = {**(st.get("soloist") or {}), "key_fp": fp}
    tmp = state_path.with_name(state_path.name + ".tmp")
    with open(tmp, "w") as f:
        json.dump(st, f, indent=2)
        f.write("\n")
    os.replace(tmp, state_path)


def sync_key(ctx: Context, binary: Path, keyfile: Path, state_path: Path) -> list[str]:
    """Put the key from soloist.env into Soloist's own key store (`soloist setup-api-key`, key on stdin) when it changed
    or the store is missing. Returns the changes; failures are warnings (Soloist then does not start: see the unit)."""
    key = read_key(keyfile)
    if key is None or not binary.exists():
        return []
    fp = key_fingerprint(key)
    stored = ctx.target(ctx.home / KEY_STORE).exists()
    if stored and (su.read_state(state_path).get("soloist") or {}).get("key_fp") == fp:
        return []
    what = "store the Soloist API key in Soloist's key store (not on its command line)"
    if ctx.check:
        return [what]
    if ctx.live:      # setup-api-key needs the data directory's lock, which a running Soloist holds (verified on the Pi)
        env = {"XDG_RUNTIME_DIR": f"/run/user/{ctx.uid}", "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{ctx.uid}/bus"}
        ctx.runner.run(["systemctl", "--user", "stop", su.UNIT], env=env)
    r = ctx.runner.run([str(binary), "setup-api-key"], input=key + "\n")
    if r.rc != 0:
        ctx.warn(f"soloist setup-api-key failed (exit {r.rc}); Spotify will not start until ./install.sh is re-run")
        return []
    _record_fingerprint(state_path, fp)
    ctx.user_restart.add(su.UNIT)
    return ["stored the Soloist API key in Soloist's key store (data/secrets/soloist.env stays the source)"]


def has_key(path: Path) -> bool:
    try:
        return any(l.startswith("SOLOIST_API_KEY=") and len(l.strip()) > len("SOLOIST_API_KEY=")
                   for l in path.read_text().splitlines())
    except OSError:
        return False


def ask_key(ctx: Context) -> str | None:
    """The key from --answers (tests), or typed without echo; None when none can be had."""
    key = ctx.answers.get("soloist_api_key")
    if key is None and ctx.interactive and not ctx.yes:
        print("Spotify Soloist needs an API key: create one at https://developer.spotify.com/dashboard/soloist")
        key = getpass.getpass("Soloist API key (input hidden, Enter to skip Spotify): ")
    key = (key or "").strip()
    if not key:
        return None
    if not KEY_RE.match(key):
        ctx.warn("that does not look like a Soloist API key (unexpected characters); not saved")
        return None
    return key


def write_key(path: Path, key: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"SOLOIST_API_KEY={key}\n")
    os.replace(tmp, path)


def _run(ctx: Context) -> list[str]:
    changes: list[str] = []
    binary = ctx.target(ctx.home / ".local" / "bin" / "soloist")
    keyfile = secrets_file(ctx)
    state_path = ctx.data / "install-state.json"
    skip_note = "Spotify (Soloist) skipped: "
    how = (f"create a key at https://developer.spotify.com/dashboard/soloist, put SOLOIST_API_KEY=<key> in "
           f"{ctx.data / 'secrets' / 'soloist.env'} (mode 600) and re-run ./install.sh")

    if not has_key(keyfile):
        if ctx.check:
            changes.append("ask for the Soloist API key")
        else:
            key = ask_key(ctx)
            if key is None:
                ctx.warn(skip_note + "no API key; " + how)
                return changes
            write_key(keyfile, key)
            changes.append("saved the Soloist API key (data/secrets/soloist.env)")
            ctx.user_restart.add(su.UNIT)
    elif not ctx.check:
        os.chmod(keyfile, 0o600)

    arch = su.arch_name(ctx.machine)
    if arch is None:
        ctx.warn(skip_note + f"no Soloist build for this machine ({ctx.machine or platform.machine()})")
        return changes

    if ctx.check:
        if not binary.exists():
            changes.append("install soloist")
        return changes

    sec = su.read_state(state_path).get("soloist") or {}
    current = su.run_version(binary) if binary.exists() else None
    if current is not None and current.days_left() > su.RESTART_FORCE_DAYS and sec.get("check_ok") is not False \
            and time.time() - float(sec.get("checked", 0)) < RECHECK_S:
        ctx.note = f"(soloist {current.version}, {current.days_left():.0f} days left)"
        return changes
    try:
        res = su.fetch_and_install(binary, ctx.data / "cache" / "soloist", arch=arch,
                                   fetch=ctx.fetch or su.default_fetch)
    except (su.SoloistError, OSError) as e:
        if current is not None:
            su.record_state(state_path, current, check_ok=False, check_error=str(e)[:120])
        if current is None:
            ctx.warn(skip_note + f"download failed: {e}")
        else:
            ctx.warn(f"could not check for a newer soloist ({e}); keeping {current.version}")
        return changes
    # the unit is restarted at the end of this run, so nothing is pending any more
    su.record_state(state_path, res.installed, restart_pending=False, running_expires=None, check_ok=True, check_error=None)
    if res.changed:
        ctx.user_restart.add(su.UNIT)
        changes.append(f"installed soloist {res.installed.version} (build {res.installed.date}, "
                       f"{res.installed.days_left():.0f} days until it expires)")
    else:
        ctx.note = f"(soloist {res.installed.version}, {res.installed.days_left():.0f} days left)"
    return changes


def run(ctx: Context) -> list[str]:
    """Key file, binary (_run), then the key into Soloist's store (sync_key)."""
    changes = _run(ctx)
    binary = ctx.target(ctx.home / ".local" / "bin" / "soloist")
    return changes + sync_key(ctx, binary, secrets_file(ctx), ctx.data / "install-state.json")
