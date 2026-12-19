"""Updates: look for a newer version of the clone and apply it.

`check` runs `git fetch` and compares HEAD with the branch's upstream (offline or no upstream: status failed with a reason,
nothing else changes). `apply` starts the oneshot `amber-update.service` (system/etc/systemd/system), which runs
`git pull --ff-only && ./install.sh --yes` as the login user (the installer uses sudo itself). The backend never runs the
installer in its own process: the installer restarts amber-backend.service, which would kill it half way. The backend's user may
start exactly that unit (polkit rule 53-amber-update.rules). The unit outlives the backend restart, so after a restart `resume`
reads the unit's result (`systemctl show`) and reports a failure with a journal hint instead of failing silently.

Everything external is injectable (`run`, `wall`, `sleep`) so tests never touch git or systemd.
Auto update: with `auto()` true, check daily (and a few minutes after start) and apply only when `playing()` is false;
otherwise the update stays "available" and is applied at the first quiet moment.
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from amber import paths
from amber.backend import osupdates

log = logging.getLogger("amber.updates")

UNIT = "amber-update.service"
GIT_TIMEOUT_S = 20.0
FETCH_TIMEOUT_S = 60.0
SYSTEMCTL_TIMEOUT_S = 15.0
FIRST_CHECK_S = 300.0              # auto update: first check this long after start
CHECK_EVERY_S = 86400.0            # ... then daily
TICK_S = 60.0                      # how often the auto loop looks at the clock / at playback
START_TIMEOUT_S = 60.0             # the unit must have started (new InvocationID or seen running) within this
SETTLE_S = 6.0                     # inactive and never seen running this long: judge by whether HEAD moved
WATCH_S = 3.0                      # while applying: how often the unit is polled
CHANGELOG_MAX = 5                  # commit subjects shown between the installed and the available version
PROBE_RETRY_S = 300.0              # a start-up check that found no network is retried this often (until one succeeds)
INSTALL_ONLY = "install-only"       # marker in the data dir: the next run of the unit installs without `git pull`
JOURNAL_HINT = "journalctl -u amber-update.service"

Run = Callable[..., Awaitable[tuple[int, str]]]


async def real_run(*args: str, timeout: float = GIT_TIMEOUT_S, cwd: str | None = None) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(*args, cwd=cwd, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    except OSError as e:
        return 127, str(e)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "timed out"
    return proc.returncode or 0, out.decode(errors="replace")


def empty_state() -> dict:
    return {"status": "idle", "current": None, "current_date": None, "available": None, "behind": 0,
            "last_checked": None, "error": None, "changelog": [], "os": osupdates.empty_state()}


class UpdateError(Exception):
    pass


def _first_line(text: str) -> str:
    for line in text.strip().splitlines():
        if line.strip():
            return line.strip()[:120]
    return "no details"


class UpdateService:
    def __init__(self, *, run: Run | None = None, wall: Callable[[], float] = time.time, root: Path | None = None,
                 auto: Callable[[], bool] = lambda: False, playing: Callable[[], bool] = lambda: False,
                 on_change: Callable[[], None] | None = None, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
                 first_check_s: float = FIRST_CHECK_S, check_every_s: float = CHECK_EVERY_S, tick_s: float = TICK_S,
                 watch_s: float = WATCH_S, os_updates: "osupdates.OsUpdates | None" = None):
        self._run = run or real_run
        self.os = os_updates or osupdates.OsUpdates(playing=playing, on_change=lambda: self.on_change())
        self.wall, self.root = wall, str(root or paths.ROOT)
        self.auto, self.playing, self.on_change, self._sleep = auto, playing, on_change or (lambda: None), sleep
        self.first_check_s, self.check_every_s, self.tick_s, self.watch_s = first_check_s, check_every_s, tick_s, watch_s
        self.st = empty_state()
        self._next_check: float | None = None
        self._watch: asyncio.Task | None = None
        self._inv_before = ""
        self._head_before: str | None = None
        self._probe_at: float | None = None         # next start-up probe (set by startup() when it found no network)
        self._starting = False                      # a start is under way (before status says applying): a second press is refused
        self._install_only = False                  # the running job installs the current checkout (no git pull / fetch)
        self._unit_failed = False                   # the failed status comes from the unit (kept across backend restarts)

    # ------------------------------------------------------------ state
    def state(self) -> dict:
        return {**self.st, "os": self.os.state()}

    def _set(self, **kw) -> None:
        self.st.update(kw)
        self.on_change()

    async def _git(self, *args: str, timeout: float = GIT_TIMEOUT_S) -> tuple[int, str]:
        return await self._run("git", "-C", self.root, *args, timeout=timeout)

    # ------------------------------------------------------------ check
    async def check(self) -> dict:
        """git fetch + compare with the tracked upstream. A failure (offline, no upstream) is status=failed with `error`."""
        if self.st["status"] == "checking":
            raise UpdateError("an update check is already running")
        if self.st["status"] == "applying":
            raise UpdateError("an update is being installed")
        was_failed = self.st["status"] == "failed" and self._unit_failed
        self._set(status="checking", error=None)
        try:
            res = await self._check()
        except Exception as e:                       # a bug must not leave the screen on "checking"
            log.exception("update check failed")
            res = {"error": f"check failed: {e}"}
        if res.get("error"):
            keep = {k: v for k, v in res.items() if k in ("current", "current_date")}
            self._set(status="failed", error=res["error"], **keep)
        else:
            if was_failed:                                                    # a good check clears the sticky failure of the unit too
                await self._run("systemctl", "reset-failed", UNIT, timeout=SYSTEMCTL_TIMEOUT_S)
                self._unit_failed = False
            self._set(status="available" if res["behind"] else "up_to_date", error=None, last_checked=self.wall(), **res)
        return {"current": self.st["current"], "available": self.st["available"], "behind": self.st["behind"],
                "checked_at": self.st["last_checked"]}

    async def _check(self) -> dict:
        rc, out = await self._git("log", "-1", "--format=%h %cs", "HEAD")
        if rc != 0:
            return {"error": "not a git checkout: " + _first_line(out)}
        cur = out.strip().split(" ", 1)
        res: dict = {"current": cur[0], "current_date": cur[1] if len(cur) > 1 else None}
        rc, out = await self._git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
        if rc != 0:
            return {**res, "error": "no upstream branch to compare with"}
        upstream = out.strip()
        rc, out = await self._git("fetch", "--quiet", timeout=FETCH_TIMEOUT_S)
        if rc != 0:
            return {**res, "error": "cannot reach the update server (offline?): " + _first_line(out)}
        rc, out = await self._git("rev-list", "--count", "HEAD..@{u}")
        if rc != 0 or not out.strip().isdigit():
            return {**res, "error": "cannot compare with " + upstream + ": " + _first_line(out)}
        behind = int(out.strip())
        res.update(behind=behind, available=None, changelog=[])
        if behind:
            rc, out = await self._git("log", "--format=%s", f"--max-count={CHANGELOG_MAX}", "HEAD..@{u}")
            if rc == 0:
                res["changelog"] = [ln.strip()[:80] for ln in out.splitlines() if ln.strip()]
            rc, out = await self._git("rev-parse", "--short", "@{u}")
            res["available"] = out.strip() if rc == 0 and out.strip() else upstream
        return res

    # ------------------------------------------------------------ apply
    async def apply(self) -> None:
        """Start amber-update.service (returns at once). The result is watched; it survives the backend's restart."""
        if self.st["status"] == "applying":
            raise UpdateError("an update is already being installed")
        if self._starting:
            raise UpdateError("an update is already being installed")
        if self.st["status"] != "available":
            raise UpdateError("no update available: run CHECK FOR UPDATES first")
        self._starting = True
        try:
            self._clear_marker()
            self._install_only = False
            await self._start_unit()
        finally:
            self._starting = False

    async def install_current(self) -> None:
        """Run the installer on the current checkout only: no git pull, fetch or compare, here or in the unit. Same unit, same watcher;
        the marker file `INSTALL_ONLY` tells the unit (which consumes it first thing) to skip the pull. Used to finish settings that only
        install.sh can apply (the sample rate). Refused while an install or update runs (a second press must not start a second job)."""
        if self.st["status"] == "applying":
            raise UpdateError("an update is already being installed")
        if self._starting:
            raise UpdateError("an update is already being installed")
        if self.st["status"] == "checking":
            raise UpdateError("an update check is running: try again in a moment")
        self._starting = True                              # set before the first await: two presses in one tick start one job
        try:
            marker = self._marker()
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text("install the current checkout only\n")
            except OSError as e:
                msg = f"cannot prepare the install: {e.strerror or e}"
                log.error("install of the current checkout: %s", msg)
                self._set(status="failed", error=msg)
                raise UpdateError(msg) from e
            self._install_only = True
            try:
                await self._start_unit()
            except UpdateError:
                self._clear_marker()
                self._install_only = False
                raise
        finally:
            self._starting = False

    def _marker(self) -> Path:
        return Path(self.root) / "data" / INSTALL_ONLY        # where the unit looks (its WorkingDirectory is the checkout), whatever AMBER_DATA says

    def _clear_marker(self) -> None:
        try:
            self._marker().unlink()
        except OSError:
            pass

    async def _start_unit(self) -> None:
        self._head_before = None if self._install_only else await self._head()
        self._inv_before = (await self._unit())["inv"]          # a finished earlier run keeps Result=success: tell runs apart
        rc, out = await self._run("systemctl", "start", "--no-block", UNIT, timeout=SYSTEMCTL_TIMEOUT_S)
        if rc != 0:
            msg = f"could not start {UNIT}: {_first_line(out)}"
            log.error("%s", msg)
            self._set(status="failed", error=msg)
            raise UpdateError(msg)
        log.warning("%s started (%s)", "install of the current checkout" if self._install_only else "update",
                    self.st["current"] if self._install_only else f"{self.st['current']} -> {self.st['available']}")
        self._set(status="applying", error=None)
        self._start_watch()

    def _start_watch(self) -> None:
        if self._watch is None or self._watch.done():
            self._watch = asyncio.create_task(self._watch_unit())

    async def _unit(self) -> dict:
        rc, out = await self._run("systemctl", "show", "-p", "ActiveState,SubState,Result,ExecMainStatus,InvocationID", UNIT,
                                  timeout=SYSTEMCTL_TIMEOUT_S)
        kv = dict(line.split("=", 1) for line in out.splitlines() if "=" in line) if rc == 0 else {}
        return {"active": kv.get("ActiveState", "unknown"), "result": kv.get("Result", ""), "code": kv.get("ExecMainStatus", ""),
                "inv": kv.get("InvocationID", "")}

    def _failure(self, u: dict) -> str:
        code = f", exit {u['code']}" if u["code"] not in ("", "0") else ""
        return f"the update failed ({u['result'] or 'error'}{code}); see: {JOURNAL_HINT}"

    async def _head(self) -> str | None:
        rc, out = await self._git("log", "-1", "--format=%h", "HEAD")
        return out.strip() if rc == 0 and out.strip() else None

    async def _finished_ok(self) -> None:
        """The unit ended fine: re-read the checkout (current/available/behind) so the panel shows the new version."""
        if self._install_only:                          # nothing was pulled: no fetch either; the version is what it was
            self._install_only = False
            rc, out = await self._git("log", "-1", "--format=%h %cs", "HEAD")
            cur = out.strip().split(" ", 1) if rc == 0 and out.strip() else None
            self._set(status="available" if self.st["behind"] else "up_to_date", error=None, **({"current": cur[0], "current_date": cur[1] if len(cur) > 1 else None} if cur else {}))
            log.warning("install of the current checkout finished")
            return
        try:
            res = await self._check()
        except Exception as e:
            res = {"error": str(e)}
        if res.get("error"):
            # The installer ran but the follow-up check could not (offline right after the pull): show the HEAD we can read and
            # say we could not check, instead of claiming "up to date".
            head = {k: v for k, v in res.items() if k in ("current", "current_date")} or {"current": await self._head()}
            self._set(status="failed", error="updated, but could not check for newer versions: " + str(res["error"])[:100],
                      available=None, behind=0, **head)
        else:
            self._set(status="available" if res["behind"] else "up_to_date", error=None, last_checked=self.wall(), **res)
        log.warning("update finished (now %s)", self.st["current"])

    async def _watch_unit(self) -> None:
        """Poll the unit until it has finished. Normally the installer restarts the backend before this sees the end.

        A oneshot without RemainAfterExit is unloaded as soon as it succeeds, and an unloaded unit reports no InvocationID, so
        a run that starts and ends between two polls looks exactly like "never started". Finished is therefore decided by
        any of: the unit was seen running, InvocationID changed, or (after SETTLE_S of inactive) HEAD moved since the apply.
        A failed unit stays loaded, so failure is always visible."""
        misses, started, t0, quiet = 0, False, self.wall(), None
        while self.st["status"] == "applying":
            await self._sleep(self.watch_s)
            u = await self._unit()
            running = u["active"] in ("activating", "active", "deactivating")
            started = started or running or bool(u["inv"] and u["inv"] != self._inv_before)
            if running:
                misses, quiet = 0, None
            elif u["active"] == "failed" or (started and u["result"] not in ("", "success")):
                self._unit_failed = True
                log.error("%s", self._failure(u))
                self._clear_marker()
                self._set(status="failed", error=self._failure(u))
            elif u["active"] == "inactive":
                quiet = self.wall() if quiet is None else quiet
                if started:
                    await self._finished_ok()
                elif self._install_only and self.wall() - quiet >= SETTLE_S and not self._marker().exists():
                    await self._finished_ok()           # the unit consumed the marker, so it ran, and was unloaded between two polls
                elif self.wall() - quiet >= SETTLE_S and self._head_before is not None and (await self._head()) != self._head_before:
                    await self._finished_ok()           # ran and was unloaded between two polls
                elif self.wall() - t0 >= START_TIMEOUT_S:
                    log.error("%s did not start", UNIT)
                    self._clear_marker()
                    self._set(status="failed", error=f"{UNIT} did not start; see: {JOURNAL_HINT}")
            else:
                misses += 1
                if misses >= 3:
                    self._set(status="failed", error=f"cannot read the state of {UNIT}; see: {JOURNAL_HINT}")

    async def resume(self) -> None:
        """At backend start: an update that was running when the installer restarted the backend, or one that failed."""
        u = await self._unit()
        if u["active"] in ("activating", "active"):
            self._set(status="applying")
            self._start_watch()
        elif u["active"] == "failed":
            self._unit_failed = True
            self._set(status="failed", error=self._failure(u))

    # ------------------------------------------------------------ at start
    async def startup(self) -> None:
        """Fill `current` / `current_date` from git, and check once when the last check is unknown or old (it is unknown after every
        backend start, also the one the installer causes after an update). Quiet: offline or no upstream leaves the status alone
        (no error on the screen the user did not ask for); the probe is retried every PROBE_RETRY_S until a check succeeds."""
        if self.st["status"] in ("checking", "applying"):
            return
        rc, out = await self._git("log", "-1", "--format=%h %cs", "HEAD")
        if rc == 0 and out.strip():
            cur = out.strip().split(" ", 1)
            self._set(current=cur[0], current_date=cur[1] if len(cur) > 1 else None)
        last = self.st["last_checked"]
        if last is not None and self.wall() - last < self.check_every_s:
            self._probe_at = None
            return
        if self.st["status"] != "idle":                           # failed (unit result): leave it showing
            self._probe_at = None
            return
        try:
            res = await self._check()
        except Exception:
            log.exception("start-up update check failed")
            res = {"error": "check failed"}
        if res.get("error"):
            self._probe_at = self.wall() + PROBE_RETRY_S
            return
        self._probe_at = None
        self._set(status="available" if res["behind"] else "up_to_date", error=None, last_checked=self.wall(), **res)

    # ------------------------------------------------------------ automatic updates
    async def auto_step(self) -> None:
        """One look at the clock: check when due, apply when something is available and nothing plays."""
        if self._probe_at is not None and self.wall() >= self._probe_at and self.st["status"] == "idle":
            await self.startup()
        if not self.auto():
            self._next_check = None
            return
        now = self.wall()
        if self._next_check is None:
            self._next_check = now + self.first_check_s
        if now >= self._next_check and self.st["status"] not in ("checking", "applying"):
            self._next_check = now + self.check_every_s
            await self.check()
        if self.st["status"] == "available" and not self.playing():
            try:
                await self.apply()
            except UpdateError as e:
                log.warning("automatic update: %s", e)

    async def run(self) -> None:
        """Background loop (a Controller task): resume, then auto_step every tick."""
        try:
            await self.resume()
        except Exception:
            log.exception("update resume failed")
        try:
            await self.startup()
        except Exception:
            log.exception("update start-up check failed")
        try:
            await self.os.resume()
        except Exception:
            log.exception("OS update start-up failed")
        while True:
            try:
                await self.os.step()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("OS update step failed")
            try:
                await self.auto_step()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("automatic update step failed")
            await self._sleep(self.tick_s)

    async def stop(self) -> None:
        await self.os.stop()
        if self._watch is not None:
            self._watch.cancel()
            await asyncio.gather(self._watch, return_exceptions=True)


class MockUpdates(UpdateService):
    """--mock-hw: no git, no systemd; always up to date."""

    def __init__(self, **kw):
        async def run(*args, **_):
            if args[0] == "systemctl":
                return 0, "ActiveState=inactive\nResult=success\nExecMainStatus=0\n"
            if "log" in args:
                return 0, "0000000 2026-01-01\n"
            if "rev-list" in args:
                return 0, "0\n"
            return 0, "origin/main\n"
        kw.setdefault("os_updates", osupdates.MockOsUpdates(playing=kw.get("playing", lambda: False)))
        super().__init__(run=run, **kw)
