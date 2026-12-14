"""Touch watchdog: power-cycle the panel's USB port when the touch controller drops off the bus.

The Waveshare panel's touch controller (USB 0712:0009) sometimes fails to enumerate ("device descriptor read/64, error -71")
and stays gone until its power is cut. This root service (amber-touchwatch.service, root because uhubctl switches port power)
polls /sys/bus/usb/devices every 2 s. When the device has been missing for 10 s it runs `uhubctl -l <hub> -p <port> -a cycle -d 3`
for the ONE hub/port from settings (hardware.touch_usb), checks that the device came back and logs both. Failed attempts back off
(30 s, 2 min, 10 min, then every 10 min); the back-off resets once the device has been present for 10 min.
Nothing is done in the first 30 s after boot. Every decision is logged to the journal: journalctl -u amber-touchwatch.

    python -m amber.touchwatch [--dry-run] [--once]
"""
from __future__ import annotations

import argparse
import logging
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("amber.touchwatch")

SYSFS_USB = Path("/sys/bus/usb/devices")
STATE_FILE = Path("/var/lib/amber-touchwatch/last-seen")      # StateDirectory=amber-touchwatch in the unit
POLL_S = 2.0
MISSING_S = 10.0           # missing this long before the first cycle
BOOT_GRACE_S = 30.0        # no action while uptime is below this
OFF_S = 3                  # uhubctl -d: how long the port stays off
VERIFY_S = 15.0            # after a cycle: wait this long for the device
BACKOFF_S = (30.0, 120.0, 600.0)   # wait after attempt 1, 2, 3; then 600 s again and again
STABLE_S = 600.0           # present this long: back-off starts over
UHUBCTL_TIMEOUT_S = 30.0
HUB_RE = re.compile(r"[0-9]{1,2}(-[0-9]{1,2}(\.[0-9]{1,2}){0,5})?")
ID_RE = re.compile(r"([0-9a-fA-F]{4}):([0-9a-fA-F]{4})")
DEFAULTS = {"enabled": True, "id": "0712:0009", "hub": "3", "port": 2}


@dataclass(frozen=True)
class Target:
    vendor: str
    product: str
    hub: str
    port: int

    @property
    def id(self) -> str:
        return f"{self.vendor}:{self.product}"

    @property
    def location(self) -> str:
        return f"{self.hub}/{self.port}"

    def cycle_cmd(self) -> list[str]:
        return ["uhubctl", "-l", self.hub, "-p", str(self.port), "-a", "cycle", "-d", str(OFF_S)]


def parse_target(cfg: dict) -> Target | None:
    """Validated Target from hardware.touch_usb, or None when it is invalid (nothing is ever cycled on a bad config)."""
    m = ID_RE.fullmatch(str(cfg.get("id", "")))
    hub, port = str(cfg.get("hub", "")), cfg.get("port")
    if not m or not HUB_RE.fullmatch(hub) or isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 16:
        return None
    return Target(m.group(1).lower(), m.group(2).lower(), hub, port)


def find_device(target: Target, sysfs: Path = SYSFS_USB) -> str | None:
    """sysfs name of the device ("3-2"), or None. Interfaces ("3-2:1.0") are skipped."""
    try:
        entries = sorted(sysfs.iterdir())
    except OSError:
        return None
    for d in entries:
        if ":" in d.name:
            continue
        try:
            if ((d / "idVendor").read_text().strip().lower() == target.vendor
                    and (d / "idProduct").read_text().strip().lower() == target.product):
                return d.name
        except OSError:
            continue
    return None


def location_of(name: str) -> str:
    """hub/port as uhubctl names them: "3-2" -> "3/2", "1-1.4" -> "1-1/4"."""
    if "." in name:
        hub, port = name.rsplit(".", 1)
    else:
        hub, _, port = name.rpartition("-")
    return f"{hub}/{port}"


class Watchdog:
    """The decision logic; all I/O is injected (find: () -> name|None, uptime: () -> s, run: (cmd) -> (rc, text),
    sleep, clock) so the tests drive it with fakes."""

    def __init__(self, target: Target, find, uptime, run, sleep=time.sleep, clock=time.monotonic,
                 dry_run: bool = False, remember=lambda loc: None, last_seen: str = ""):
        self.target, self.find, self.uptime, self.run = target, find, uptime, run
        self.sleep, self.clock, self.dry_run, self.remember = sleep, clock, dry_run, remember
        self.last_seen = last_seen
        self.present = None             # unknown until the first poll
        self.missing_since = None
        self.present_since = None
        self.attempts = 0               # cycles since the back-off was last reset
        self.next_allowed = 0.0

    def backoff(self) -> float:
        return BACKOFF_S[min(self.attempts, len(BACKOFF_S)) - 1] if self.attempts else 0.0

    def poll(self) -> str:
        """One check. Returns what happened: present, grace, missing, wait, cycled, failed (for the tests)."""
        now = self.clock()
        name = self.find()
        if name is not None:
            return self._seen(now, name)
        if self.present is not False:
            log.warning("touch device %s is not on the USB bus (last seen at %s)", self.target.id, self.last_seen or "never")
            self.present, self.missing_since, self.present_since = False, now, None
        up = self.uptime()
        if up < BOOT_GRACE_S:
            self.missing_since = now          # the clock for the 10 s starts after the grace period
            return "grace"
        if now - self.missing_since < MISSING_S:
            return "missing"
        if now < self.next_allowed:
            return "wait"
        return self._cycle(now)

    def _seen(self, now: float, name: str) -> str:
        loc = location_of(name)
        if self.present is not True:
            log.info("touch device %s is on the USB bus at %s", self.target.id, loc)
            self.present_since = now
        elif self.attempts and now - self.present_since >= STABLE_S:
            log.info("touch device stable for %d s: back-off reset", int(STABLE_S))
            self.attempts = 0
        self.present, self.missing_since = True, None
        if loc != self.last_seen:
            if self.last_seen and loc != self.target.location:
                log.warning("touch device is at %s but hardware.touch_usb says %s; only %s is ever cycled",
                            loc, self.target.location, self.target.location)
            self.last_seen = loc
            self.remember(loc)
        return "present"

    def _cycle(self, now: float) -> str:
        t = self.target
        self.attempts += 1
        n = self.attempts
        cmd = t.cycle_cmd()
        log.warning("attempt %d: touch device %s missing for %d s; power-cycling hub %s port %d: %s",
                    n, t.id, int(now - self.missing_since), t.hub, t.port, " ".join(cmd))
        if self.dry_run:
            log.warning("attempt %d: dry run, not executing", n)
            self.next_allowed = self.clock() + self.backoff()
            return "cycled"
        try:
            rc, text = self.run(cmd)
        except Exception as e:
            rc, text = 127, str(e)
        text = " | ".join(l.strip() for l in text.splitlines() if l.strip())[-300:]
        if rc != 0:
            log.error("attempt %d: uhubctl failed (exit %s): %s", n, rc, text)
        deadline = self.clock() + VERIFY_S
        name = self.find()
        while name is None and self.clock() < deadline:
            self.sleep(1.0)
            name = self.find()
        end = self.clock()
        self.next_allowed = end + self.backoff()
        if name is not None:
            log.warning("attempt %d: touch device is back at %s after the cycle (%.0f s); next cycle not before %d s of back-off "
                        "if it drops again", n, location_of(name), end - now, int(self.backoff()))
            self.present, self.missing_since, self.present_since = True, None, end
            self.last_seen = location_of(name)
            self.remember(self.last_seen)
            return "cycled"
        log.error("attempt %d: touch device did NOT come back within %d s of the cycle; next attempt in %d s",
                  n, int(VERIFY_S), int(self.backoff()))
        self.missing_since = end - MISSING_S      # still missing: the next attempt only waits for the back-off
        return "failed"


def run_cmd(cmd: list[str]) -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=UHUBCTL_TIMEOUT_S)
        return r.returncode, r.stdout + r.stderr
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)


def uptime_s() -> float:
    try:
        return float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0          # unknown: behave as just booted


def read_last_seen(path: Path = STATE_FILE) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def write_last_seen(loc: str, path: Path = STATE_FILE) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(loc + "\n")
    except OSError as e:
        log.warning("cannot remember the touch location: %s", e)


def load_config() -> dict:
    try:
        from amber import settings
        cfg = (settings.effective().get("hardware") or {}).get("touch_usb")
        if isinstance(cfg, dict):
            return {**DEFAULTS, **cfg}
    except Exception as e:                                   # a broken settings file must not stop the watchdog
        log.warning("cannot read settings (%s); using the built-in defaults", e)
    return dict(DEFAULTS)


def safe_poll(wd: Watchdog) -> None:
    """One poll that never raises: a bug or a failing uhubctl is logged and the loop goes on (no crash loop)."""
    try:
        wd.poll()
    except Exception:
        log.exception("touch watchdog poll failed")


def serve(cfg: dict, dry_run: bool = False, run=run_cmd, sleep=time.sleep, polls: int | None = None) -> int:
    """The service loop (polls = None: forever). Returns the exit code when it ends (2 = invalid config)."""
    if not cfg.get("enabled", True):
        log.info("touch watchdog disabled (hardware.touch_usb.enabled = false)")
        for _ in iter(int, 1) if polls is None else range(polls):
            sleep(3600)                                     # stay up and idle; a settings change needs a restart of this unit
        return 0
    target = parse_target(cfg)
    if target is None:
        log.error("hardware.touch_usb is invalid (%r); the watchdog does nothing", cfg)
        return 2
    wd = Watchdog(target, find=lambda: find_device(target), uptime=uptime_s, run=run, sleep=sleep,
                  dry_run=dry_run, remember=write_last_seen, last_seen=read_last_seen())
    log.info("touch watchdog started: device %s, hub %s port %d%s, uptime %d s",
             target.id, target.hub, target.port, " (dry run)" if dry_run else "", uptime_s())
    for _ in iter(int, 1) if polls is None else range(polls):
        safe_poll(wd)
        sleep(POLL_S)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="amber.touchwatch", description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="log what would be cycled, never run uhubctl")
    ap.add_argument("--once", action="store_true", help="one check, print the result and exit (0 = device present)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(message)s")
    cfg = load_config()
    if args.once:
        target = parse_target(cfg)
        if target is None:
            print(f"hardware.touch_usb is invalid: {cfg!r}")
            return 2
        name = find_device(target)
        print(f"target {target.id} hub {target.hub} port {target.port}: "
              + (f"present at sysfs {name} (hub/port {location_of(name)})" if name else "NOT present")
              + f"; command if missing: {' '.join(target.cycle_cmd())}")
        return 0 if name else 1
    return serve(cfg, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
