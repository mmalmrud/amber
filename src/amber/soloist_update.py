"""Download, verify-by-running and install the Spotify Soloist binary; used by the installer step and
by the weekly `amber-soloist-update.timer` (`python -m amber.soloist_update`).

Soloist is Spotify's headless Connect client. Terms: the binary is never committed or redistributed;
it is downloaded on the user's own device. Builds expire 90 days after the build date (the binary then
exits with status 10), so the device must keep updating. Spotify publishes no checksum or manifest: the
only integrity checks are TLS, a sane archive (a single regular member named `soloist`) and that the
candidate runs and prints a parsable `--version`.

Policy of the timer run (`run_update`):
  * download -> extract -> run `--version` -> install atomically to ~/.local/bin/soloist only if the
    candidate is a different AND not older build;
  * restart `amber-soloist.service` only if nothing is playing (backend /api/state), or the running build
    expires within RESTART_FORCE_DAYS; otherwise the restart stays pending (install-state.json) and the
    next run retries;
  * always log the remaining days until the installed build expires.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

log = logging.getLogger("amber.soloist_update")

URL = "https://soloist-builds.spotifycdn.com/soloist_release_{arch}.tar.gz"
ARCHES = {"aarch64": "arm64", "arm64": "arm64", "armv7l": "arm32", "armv6l": "arm32", "x86_64": "x86_64", "amd64": "x86_64"}
EXPIRY_DAYS = 90
RESTART_FORCE_DAYS = 7
EXPIRED_EXIT_STATUS = 10
MAX_BINARY_BYTES = 200 << 20
VERSION_RE = re.compile(r"soloist\s+(\S+)\s+build\s+(\d+)\s+\((\d{8})\)")
UNIT = "amber-soloist.service"


class SoloistError(Exception):
    pass


@dataclass(frozen=True)
class Version:
    raw: str
    version: str
    build: int          # build epoch (s)
    date: str           # YYYYMMDD

    @property
    def expires_at(self) -> float:
        return self.build + EXPIRY_DAYS * 86400

    def days_left(self, now: float | None = None) -> float:
        return (self.expires_at - (time.time() if now is None else now)) / 86400


def parse_version(text: str) -> Version | None:
    m = VERSION_RE.search(text or "")
    if not m:
        return None
    return Version(raw=text.strip().splitlines()[0], version=m.group(1), build=int(m.group(2)), date=m.group(3))


def arch_name(machine: str | None = None) -> str | None:
    return ARCHES.get((machine or platform.machine()).lower())


def download_url(arch: str) -> str:
    return URL.format(arch=arch)


def default_paths(home: Path | None = None) -> dict:
    home = home or Path.home()
    return {"binary": home / ".local" / "bin" / "soloist"}


def default_fetch(url: str, dest: Path) -> None:
    """Like `curl --fail --location`: HTTP errors raise, redirects are followed."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "amber-soloist-update"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as f:
        while chunk := resp.read(1 << 16):
            f.write(chunk)
    tmp.replace(dest)


def run_version(binary: Path) -> Version | None:
    """`binary --version` parsed, or None if it is missing / does not run / prints something else."""
    try:
        p = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_version(p.stdout + p.stderr)


def extract_binary(archive: Path, dest: Path) -> None:
    """Copy the top-level regular file `soloist` out of the archive (nothing else is extracted)."""
    try:
        with tarfile.open(archive) as tf:
            member = next((m for m in tf.getmembers() if m.name.lstrip("./") == "soloist"), None)
            if member is None or not member.isreg():
                raise SoloistError("archive has no regular file 'soloist' at top level")
            if member.size <= 0 or member.size > MAX_BINARY_BYTES:
                raise SoloistError(f"archive member 'soloist' has an implausible size ({member.size})")
            src = tf.extractfile(member)
            with open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
    except tarfile.TarError as e:
        raise SoloistError(f"not a valid archive: {e}") from e
    os.chmod(dest, 0o755)


# ---- install-state.json (shared with the installer; only the "soloist" key is ours)
def read_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def record_state(path: Path, v: Version | None, *, now: float | None = None, **extra) -> dict:
    """Read-modify-write of the 'soloist' section, atomic."""
    st = read_state(path)
    sec = dict(st.get("soloist") or {})
    if v is not None:
        sec.update(version=v.version, build=v.build, build_date=v.date, expires=int(v.expires_at))
    sec["checked"] = int(time.time() if now is None else now)
    sec.update(extra)
    st["soloist"] = sec
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w") as f:
        json.dump(st, f, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return sec


@dataclass
class Result:
    changed: bool
    installed: Version | None
    previous: Version | None
    note: str = ""


def fetch_and_install(binary: Path, cache_dir: Path, *, arch: str, fetch: Callable | None = None,
                      version_of: Callable[[Path], Version | None] | None = None) -> Result:
    """Download the current build and install it when it differs from (and is not older than) `binary`."""
    fetch, version_of = fetch or default_fetch, version_of or run_version
    previous = version_of(binary) if binary.exists() else None
    cache_dir.mkdir(parents=True, exist_ok=True)
    archive = cache_dir / f"soloist_release_{arch}.tar.gz"
    fetch(download_url(arch), archive)
    cand = cache_dir / "soloist.candidate"
    try:
        extract_binary(archive, cand)
        new = version_of(cand)
        if new is None:
            raise SoloistError("the downloaded soloist does not run or prints no recognisable --version")
        if previous is not None and new.raw == previous.raw:
            return Result(False, previous, previous, "already the latest build")
        if previous is not None and new.build < previous.build:
            return Result(False, previous, previous, f"download ({new.version}) is older than the installed build; kept")
        binary.parent.mkdir(parents=True, exist_ok=True)
        staged = binary.with_name(f".{binary.name}.new")
        shutil.copyfile(cand, staged)
        os.chmod(staged, 0o755)
        os.replace(staged, binary)            # atomic; a running soloist keeps its old inode
        return Result(True, new, previous, "installed")
    finally:
        cand.unlink(missing_ok=True)
        archive.unlink(missing_ok=True)


# ---- restart policy
def backend_playing(url: str = "http://127.0.0.1:8080/api/state", timeout: float = 3.0) -> bool:
    """True when the Amber backend says something is playing. Unreachable backend: nothing is playing."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return bool(json.load(r).get("now", {}).get("playing"))
    except Exception:
        return False


def should_restart(running_expires: float | None, *, playing: bool, now: float) -> bool:
    """running_expires: expiry epoch of the build still running (None: unknown or nothing running)."""
    if not playing or running_expires is None:
        return True
    return (running_expires - now) / 86400 < RESTART_FORCE_DAYS


def systemctl_user(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, env=env, timeout=60)


def _restart_unit() -> bool:
    try:
        return systemctl_user("restart", UNIT).returncode == 0
    except (OSError, subprocess.SubprocessError) as e:      # systemctl missing, or hung past its timeout
        log.warning("could not restart %s: %s", UNIT, e)
        return False


def run_update(*, binary: Path, cache_dir: Path, state_path: Path, arch: str | None = None,
               fetch: Callable | None = None, version_of: Callable[[Path], Version | None] | None = None,
               playing: Callable[[], bool] = backend_playing, restart: Callable[[], bool] | None = None,
               now: Callable[[], float] = time.time) -> int:
    """One timer run. Returns a process exit code (0 ok, 1 failed)."""
    arch = arch or arch_name()
    if arch is None:
        log.error("unsupported machine %s", platform.machine())
        return 1
    version_of = version_of or run_version
    restart = restart or _restart_unit
    state = read_state(state_path).get("soloist") or {}
    try:
        res = fetch_and_install(binary, cache_dir, arch=arch, fetch=fetch, version_of=version_of)
    except (SoloistError, OSError, ValueError) as e:     # urllib.error.URLError is an OSError
        log.error("soloist update failed: %s", e)
        installed = version_of(binary) if binary.exists() else None
        try:                                              # the UI warns about a failed check (backend/engine.py)
            record_state(state_path, installed, now=now(), check_ok=False, check_error=str(e)[:120])
        except OSError as e2:
            log.warning("could not record the failed check: %s", e2)
        if installed:
            log.info("installed soloist %s expires in %.0f days", installed.version, installed.days_left(now()))
        return 1
    log.info("%s%s", res.note, f" ({res.installed.version}, build {res.installed.date})" if res.installed else "")
    running_expires = state.get("running_expires")          # of the build still running (deferred restart)
    if res.changed:
        running_expires = res.previous.expires_at if res.previous else None
        record_state(state_path, res.installed, now=now(), restart_pending=True, running_expires=running_expires,
                     check_ok=True, check_error=None)
    elif res.installed:
        record_state(state_path, res.installed, now=now(), check_ok=True, check_error=None)
    if res.changed or state.get("restart_pending"):
        if should_restart(running_expires, playing=playing(), now=now()):
            ok = restart()
            log.info("restarted %s: %s", UNIT, "ok" if ok else "failed")
            if ok:
                record_state(state_path, None, now=now(), restart_pending=False, running_expires=None)
        else:
            log.info("new soloist installed; restart deferred (playback active)")
    if res.installed:
        log.info("soloist %s expires in %.0f days", res.installed.version, res.installed.days_left(now()))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m amber.soloist_update", description=__doc__.split("\n")[0])
    ap.add_argument("--status", action="store_true", help="only print the installed build and its remaining days")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from amber import paths
    p = default_paths()
    if args.status:
        v = run_version(p["binary"])
        print("soloist not installed" if v is None else f"{v.raw}\nexpires in {v.days_left():.0f} days")
        return 0 if v else 1
    return run_update(binary=p["binary"], cache_dir=paths.DATA / "cache" / "soloist", state_path=paths.INSTALL_STATE)


if __name__ == "__main__":
    sys.exit(main())
