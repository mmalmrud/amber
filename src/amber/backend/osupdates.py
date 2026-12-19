"""OS updates (Raspberry Pi OS packages and firmware, via apt): what is waiting, manual install, nightly security install.

Two halves in one module, stdlib only so the root job can import it without the backend's dependencies:

* `OsUpdates` (backend, unprivileged): counts waiting updates with `apt list --upgradable` (read-only, no root), asks root work to
  be done by starting the oneshot units `amber-osupdate@check.service` (apt-get update) and `amber-osupdate@install.service`
  (install everything) through `systemctl start --no-block` (polkit rule 54-amber-osupdate.rules: those two units, the start verb,
  nothing else), and follows the result file the job leaves in STATE_DIR. Nothing blocks the event loop: every external call is an
  awaited subprocess. `apt-get update` never runs during playback and is rate-limited (CHECK_EVERY_S automatic, MIN_MANUAL_GAP_S on request).
* The job (root): `python -m amber.backend.osupdates check|install|security`, run by `amber-osupdate@.service`. `security` is what
  `amber-osupdate-security.timer` starts at night: it installs the SECURITY updates only, only while Amber is idle (see `idle_now`),
  never the HELD_BACK packages, and it aborts when apt would pull a held package in as a dependency or remove anything.
  It never reboots; a needed reboot (/var/run/reboot-required) is only reported to the panel.

Security = the package's origin suite ends in `-security` (Debian `trixie-security`, shown by apt as `stable-security` on Raspberry Pi OS).
"""
from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Awaitable, Callable

log = logging.getLogger("amber.osupdates")

# Packages the automatic nightly job never installs (fnmatch on the package name). The manual panel install includes them, but the
# panel lists them separately, as they may need a reboot and can change the sound. This is the ONLY list; the job and the panel share it.
HELD_BACK = (
    "linux-image-*", "raspberrypi-kernel*", "raspi-firmware", "rpi-eeprom*",
    "*pipewire*", "wireplumber*", "libwireplumber*", "libasound*", "alsa-*", "camilladsp*",
)

STATE_DIR = Path("/var/lib/amber-osupdate")        # StateDirectory= of the unit; readable by the backend's user
RESULT_FILE = "result.json"
SECURITY_STAMP = "security-last"                   # epoch of the last good nightly run
REBOOT_FILE = Path("/var/run/reboot-required")
API_STATE = "http://127.0.0.1:8080/api/state"

CHECK_EVERY_S = 6 * 3600.0         # automatic apt update at most this often
MIN_MANUAL_GAP_S = 60.0            # a check on request (panel) at most this often
FIRST_CHECK_S = 600.0              # automatic check this long after backend start (when never checked)
TICK_S = 60.0
POLL_S = 2.0
CHECK_TIMEOUT_S = 900.0            # waiting for the check job
INSTALL_TIMEOUT_S = 3 * 3600.0     # ... and the install job
LIST_TIMEOUT_S = 60.0
SYSTEMCTL_TIMEOUT_S = 15.0
SECURITY_EVERY_S = 20 * 3600.0     # the nightly timer fires hourly in the night window; one good run per ~day
UNIT = "amber-osupdate@{}.service"

Run = Callable[..., Awaitable[tuple[int, str]]]


# ---------------------------------------------------------------------------------------------- parsing (shared)
_LINE = re.compile(r"^(?P<name>[^/\s]+)/(?P<suites>\S+)\s+(?P<version>\S+)\s+(?P<arch>\S+)(?:\s+\[upgradable from: (?P<old>[^\]]+)\])?")


def is_held(name: str) -> bool:
    return any(fnmatch.fnmatchcase(name, p) for p in HELD_BACK)


def is_security(suites: str) -> bool:
    return any(s.endswith("-security") or s == "security" for s in suites.split(","))


def parse_upgradable(text: str) -> list[dict]:
    """`apt list --upgradable` -> [{name, version, suites, security, held}]; duplicate arch lines of one name collapse."""
    out: dict[str, dict] = {}
    for line in text.splitlines():
        m = _LINE.match(line)
        if not m or not m.group("old"):
            continue                                        # "Listing...", warnings, installed lines
        name = m.group("name")
        out[name] = {"name": name, "version": m.group("version"), "suites": m.group("suites"),
                     "security": is_security(m.group("suites")), "held": is_held(name)}
    return sorted(out.values(), key=lambda p: p["name"])


def summarize(pkgs: list[dict]) -> dict:
    """Counts the panel shows. Held packages are counted separately from security / other (a held security update is held)."""
    held = [p["name"] for p in pkgs if p["held"]]
    return {"security": sum(1 for p in pkgs if p["security"] and not p["held"]),
            "other": sum(1 for p in pkgs if not p["security"] and not p["held"]),
            "held": held[:12], "held_n": len(held), "total": len(pkgs)}


def simulated_names(text: str) -> tuple[set[str], set[str]]:
    """`apt-get -s ...` output -> (names it would install or upgrade, names it would remove)."""
    inst, rem = set(), set()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "Inst":
            inst.add(parts[1])
        elif len(parts) >= 2 and parts[0] == "Remv":
            rem.add(parts[1])
    return inst, rem


def security_plan(pkgs: list[dict]) -> list[str]:
    return [p["name"] for p in pkgs if p["security"] and not p["held"]]


def idle_now(state: dict) -> bool:
    """Amber is idle for the nightly job: nothing plays and the soft standby is on. (/api/state of the backend.)"""
    now = state.get("now") or {}
    usb = state.get("usb") or {}
    return (not now.get("playing")) and usb.get("state") not in ("starting", "running") and bool(state.get("standby"))


async def real_run(*args: str, timeout: float = 30.0) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT)
    except OSError as e:
        return 127, str(e)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "timed out"
    return proc.returncode or 0, out.decode(errors="replace")


class OsUpdateError(Exception):
    pass


def empty_state() -> dict:
    return {"status": "idle", "checked_at": None, "security": 0, "other": 0, "held": [], "held_n": 0, "total": 0,
            "reboot_required": False, "error": None, "last_install": None}


def _first_line(text: str) -> str:
    for line in reversed(text.strip().splitlines()):
        if line.strip():
            return line.strip()[:120]
    return "no details"


# ---------------------------------------------------------------------------------------------- backend side
class OsUpdates:
    def __init__(self, *, run: Run | None = None, wall: Callable[[], float] = time.time, state_dir: Path = STATE_DIR,
                 playing: Callable[[], bool] = lambda: False, on_change: Callable[[], None] | None = None,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep, reboot_file: Path = REBOOT_FILE,
                 first_check_s: float = FIRST_CHECK_S, check_every_s: float = CHECK_EVERY_S, poll_s: float = POLL_S):
        self._run = run or real_run
        self.wall, self.dir, self.playing = wall, Path(state_dir), playing
        self.on_change, self._sleep, self.reboot_file = on_change or (lambda: None), sleep, Path(reboot_file)
        self.first_check_s, self.check_every_s, self.poll_s = first_check_s, check_every_s, poll_s
        self.st = empty_state()
        self._t0 = wall()
        self._seen_result = 0.0           # `finished` of the last result file we have processed
        self._task: asyncio.Task | None = None
        self._last_try = -1e18              # last time an apt update was asked for (manual or automatic)

    def state(self) -> dict:
        return dict(self.st)

    def _set(self, **kw) -> None:
        self.st.update(kw)
        self.on_change()

    # -- files
    def _result(self) -> dict | None:
        try:
            r = json.loads((self.dir / RESULT_FILE).read_text())
            return r if isinstance(r, dict) else None
        except (OSError, ValueError):
            return None

    def _reboot(self) -> bool:
        try:
            return self.reboot_file.exists()
        except OSError:
            return False

    # -- counts (read-only, no root, no network)
    async def refresh(self) -> None:
        rc, out = await self._run("nice", "-n", "19", "env", "LC_ALL=C", "apt", "list", "--upgradable", timeout=LIST_TIMEOUT_S)
        if rc != 0:
            raise OsUpdateError("cannot list updates: " + _first_line(out))
        self._set(**summarize(parse_upgradable(out)), reboot_required=self._reboot())

    # -- jobs
    async def _start(self, mode: str) -> float:
        t0 = self.wall()
        rc, out = await self._run("systemctl", "start", "--no-block", UNIT.format(mode), timeout=SYSTEMCTL_TIMEOUT_S)
        if rc != 0:
            raise OsUpdateError(f"could not start the {mode} job: {_first_line(out)}")
        return t0

    async def _unit_state(self, mode: str) -> str:
        rc, out = await self._run("systemctl", "show", "-p", "ActiveState", UNIT.format(mode), timeout=SYSTEMCTL_TIMEOUT_S)
        return out.strip().split("=", 1)[-1] if rc == 0 else "unknown"

    async def _wait(self, mode: str, t0: float, timeout: float) -> dict:
        """Poll until the job wrote a result newer than t0 (or its unit failed / the time ran out)."""
        waited, misses = 0.0, 0
        while waited < timeout:
            await self._sleep(self.poll_s)
            waited += self.poll_s
            r = self._result()
            if r and r.get("job") == mode and float(r.get("finished") or 0) >= t0:
                return r
            active = await self._unit_state(mode)
            if active == "failed":
                return {"job": mode, "ok": False, "error": f"the job failed; see: journalctl -u {UNIT.format(mode)}"}
            misses = misses + 1 if active in ("inactive", "unknown") else 0
            if misses >= 15 and waited >= 30:                 # never ran (or ran and left nothing)
                return {"job": mode, "ok": False, "error": f"the job did not run; see: journalctl -u {UNIT.format(mode)}"}
        return {"job": mode, "ok": False, "error": "timed out"}

    def _busy(self) -> bool:
        return self.st["status"] in ("checking", "applying") or (self._task is not None and not self._task.done())

    async def check(self, *, manual: bool = True) -> dict:
        """apt update (through the job), then recount. Refused during playback, while busy, and (manual) within MIN_MANUAL_GAP_S."""
        if self._busy():
            raise OsUpdateError("an OS update job is already running")
        if self.playing():
            raise OsUpdateError("PLAYBACK IS RUNNING: CHECK WHEN IT HAS STOPPED")
        gap = MIN_MANUAL_GAP_S if manual else self.check_every_s
        if self.wall() - self._last_try < gap:
            raise OsUpdateError("checked a moment ago: wait a minute")
        self._last_try = self.wall()
        self._set(status="checking", error=None)
        try:
            t0 = await self._start("check")
            r = await self._wait("check", t0, CHECK_TIMEOUT_S)
            if not r.get("ok"):
                self._set(status="failed", error=str(r.get("error") or "apt update failed")[:120])
                return self.state()
            self._seen_result = float(r.get("finished") or 0)
            await self.refresh()
            self._set(status="idle", checked_at=float(r.get("finished") or self.wall()), error=None)
        except OsUpdateError as e:
            self._set(status="failed", error=str(e))
        except Exception as e:
            log.exception("OS update check failed")
            self._set(status="failed", error=f"check failed: {e}")
        return self.state()

    async def install(self) -> None:
        """Start the install-everything job and return; the watcher reports the result. Includes the held-back packages."""
        if self._busy():
            raise OsUpdateError("an OS update job is already running")
        if not self.st["total"]:
            raise OsUpdateError("no OS updates waiting: run CHECK FOR UPDATES first")
        self._set(status="applying", error=None)
        try:
            t0 = await self._start("install")
        except OsUpdateError as e:
            self._set(status="failed", error=str(e))
            raise
        self._task = asyncio.create_task(self._finish_install(t0))

    async def _finish_install(self, t0: float) -> None:
        try:
            r = await self._wait("install", t0, INSTALL_TIMEOUT_S)
            await self._after_job(r)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("OS update install watcher failed")
            self._set(status="failed", error=f"install failed: {e}")

    async def _after_job(self, r: dict) -> None:
        """Record an install result (manual or nightly), recount, reread the reboot flag."""
        self._seen_result = float(r.get("finished") or self._seen_result)
        li = {"at": r.get("finished") or self.wall(), "ok": bool(r.get("ok")), "n": int(r.get("installed") or 0),
              "auto": r.get("job") == "security", "error": None if r.get("ok") else str(r.get("error") or "failed")[:120]}
        try:
            await self.refresh()
        except OsUpdateError:
            pass
        self._set(status="idle" if r.get("ok") else "failed", error=li["error"], last_install=li, reboot_required=self._reboot())

    async def resume(self) -> None:
        """Backend (re)started while the install job runs: show it as applying and follow it."""
        try:
            await self.refresh()
        except OsUpdateError:
            pass
        r = self._result()
        if r:
            self._seen_result = float(r.get("finished") or 0)
            if r.get("job") == "check" and r.get("ok"):
                self.st["checked_at"] = float(r.get("finished") or 0)
            elif r.get("job") in ("install", "security"):
                self.st["last_install"] = {"at": r.get("finished"), "ok": bool(r.get("ok")), "n": int(r.get("installed") or 0),
                                           "auto": r.get("job") == "security", "error": None if r.get("ok") else str(r.get("error") or "")[:120]}
        if await self._unit_state("install") in ("active", "activating"):
            self._set(status="applying")
            self._task = asyncio.create_task(self._finish_install(self.wall() - 1))
        self.on_change()

    async def step(self) -> None:
        """One tick: pick up a result the nightly job left, follow the reboot flag, and run the automatic check when due."""
        if self._busy():
            return
        r = self._result()
        if r and float(r.get("finished") or 0) > self._seen_result:
            if r.get("job") in ("install", "security"):
                await self._after_job(r)
            else:
                self._seen_result = float(r.get("finished") or 0)
                self._set(checked_at=self._seen_result)
                await self.refresh()
        if self._reboot() != self.st["reboot_required"]:
            self._set(reboot_required=self._reboot())
        last = self.st["checked_at"] or 0.0
        due = (self.wall() - last >= self.check_every_s) if last else (self.wall() - self._t0 >= self.first_check_s)
        if due and not self.playing():
            try:
                await self.check(manual=False)
            except OsUpdateError as e:
                log.info("automatic OS update check skipped: %s", e)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)


class MockOsUpdates(OsUpdates):
    """--mock-hw: no apt, no systemd; nothing is ever waiting."""

    async def refresh(self) -> None:
        self._set(**summarize([]), reboot_required=False)

    async def check(self, *, manual: bool = True) -> dict:
        self._set(status="idle", checked_at=self.wall(), error=None)
        return self.state()


# ---------------------------------------------------------------------------------------------- the root job
APT_ENV = {**os.environ, "DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C", "NEEDRESTART_MODE": "l"}
APT_OPTS = ["-y", "-o", "DPkg::Lock::Timeout=300", "-o", "Dpkg::Options::=--force-confold", "-o", "Dpkg::Options::=--force-confdef"]


def _apt(*args: str, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(["apt-get", *args], env=APT_ENV, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def _write_result(state_dir: Path, **kw) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp = state_dir / (RESULT_FILE + ".tmp")
    tmp.write_text(json.dumps({"finished": time.time(), **kw}))
    tmp.chmod(0o644)
    tmp.replace(state_dir / RESULT_FILE)


def _fetch_state() -> dict | None:
    try:
        with urllib.request.urlopen(API_STATE, timeout=5) as f:
            return json.load(f)
    except Exception:
        return None


def _list_upgradable() -> list[dict]:
    r = subprocess.run(["apt", "list", "--upgradable"], env=APT_ENV, capture_output=True, text=True, timeout=LIST_TIMEOUT_S, stdin=subprocess.DEVNULL)
    return parse_upgradable(r.stdout)


def job(mode: str, state_dir: Path = STATE_DIR, *, apt=_apt, lister=_list_upgradable, fetch=_fetch_state, now=time.time) -> int:
    """The root job. Returns the exit code; always leaves a result file (except when it skips, which is logged only)."""
    def done(ok: bool, error: str | None = None, **kw) -> int:
        _write_result(state_dir, job=mode, ok=ok, error=error, **kw)
        return 0 if ok else 1

    try:
        if mode == "check":
            r = apt("update", "-o", "DPkg::Lock::Timeout=300", timeout=CHECK_TIMEOUT_S)
            return done(r.returncode == 0, None if r.returncode == 0 else _first_line(r.stderr or r.stdout))
        if mode == "install":
            r = apt("full-upgrade", *APT_OPTS, timeout=INSTALL_TIMEOUT_S)
            n = len([ln for ln in r.stdout.splitlines() if ln.startswith("Setting up ")])
            return done(r.returncode == 0, None if r.returncode == 0 else _first_line(r.stderr or r.stdout), installed=n)
        if mode == "security":
            return security(state_dir, apt=apt, lister=lister, fetch=fetch, now=now, done=done)
    except subprocess.TimeoutExpired:
        return done(False, "timed out")
    except Exception as e:
        log.exception("job %s failed", mode)
        return done(False, str(e)[:120])
    print(f"unknown mode {mode!r}: check, install or security", file=sys.stderr)
    return 2


def security(state_dir: Path, *, apt, lister, fetch, now, done) -> int:
    """Nightly: security updates only, only when idle, never the held-back packages. Skips (exit 0, no result) when it is not the time."""
    stamp = state_dir / SECURITY_STAMP
    try:
        if now() - float(stamp.read_text()) < SECURITY_EVERY_S:
            print("security updates: done recently, skipping")
            return 0
    except (OSError, ValueError):
        pass
    st = fetch()
    if st is None or not idle_now(st):
        print("security updates: Amber is not idle (or its state is unreadable), trying again at the next timer run")
        return 0
    r = apt("update", "-o", "DPkg::Lock::Timeout=300", timeout=CHECK_TIMEOUT_S)
    if r.returncode != 0:
        return done(False, _first_line(r.stderr or r.stdout))
    pkgs = security_plan(lister())
    if not pkgs:
        stamp.write_text(str(now()))
        return done(True, installed=0)
    sim = apt("-s", "install", "--only-upgrade", *pkgs, timeout=300)
    inst, rem = simulated_names(sim.stdout)
    pulled = sorted(n for n in inst if is_held(n))
    if sim.returncode != 0 or rem or pulled:
        why = ("would remove " + ", ".join(sorted(rem))) if rem else ("would also change held-back " + ", ".join(pulled)) if pulled else _first_line(sim.stderr or sim.stdout)
        return done(False, "skipped: " + why)
    st = fetch()                                           # playback may have started while apt update ran
    if st is None or not idle_now(st):
        print("security updates: Amber got busy, not installing now")
        return 0
    r = apt("install", "--only-upgrade", *APT_OPTS, *pkgs, timeout=INSTALL_TIMEOUT_S)
    if r.returncode != 0:
        return done(False, _first_line(r.stderr or r.stdout))
    stamp.write_text(str(now()))
    return done(True, installed=len(pkgs))


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if len(argv) != 1:
        print("usage: python -m amber.backend.osupdates check|install|security", file=sys.stderr)
        return 2
    return job(argv[0])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
