"""Output bridges: one `amber-bridge@<slug>` systemd unit (a thin CamillaDSP) per extra USB card that has a mapped output
(docs/ARCHITECTURE.md, "Output bridges"; docs/spikes/outputs-spike.md).

The main CamillaDSP renders every output and writes the extra card's channels into a loopback leg. The bridge reads that leg
and plays it on the card at the card's own clock (rate adjust through the loopback's rate shift, a Synchronous resampler only
when the card lacks the main rate, TPDF dither for 16 bit cards). The manager here only decides which bridges must run, writes
their config files (`data/generated/bridge-<slug>.yml` + `.env` with the websocket port), starts/stops/restarts the units and
reports their state. It never touches the main instance: a bridge that dies or a card that disappears leaves the main
chain, the primary output and the other bridges running (the leg just has no reader).

`Systemd` (real) and the tests' fake share a tiny interface: start/stop/restart(unit), show(unit) -> {active, sub, restarts},
xruns(unit, since) -> int. `probe(port)` asks the bridge's own websocket (state, rate adjust, buffer level, processing load).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from amber import camilla_gen, paths
from amber.camilla_gen import BridgePlan

log = logging.getLogger("amber.bridges")

UNIT_PREFIX = "amber-bridge@"
BASE_PORT = 1241                 # 1234 is the main instance; bridges take the next free ports from here
POLL_S = 5.0
STUCK_POLLS = 3                  # polls (POLL_S apart) a bridge may sit inactive/stalled before it is restarted
SYSTEMCTL_TIMEOUT_S = 15.0
XRUN_RESTART = (3, 60.0)         # this many underruns within this many seconds: the rate adjust has run away, restart the bridge (it settles again)
XRUN_GRACE_S = 30.0              # underruns this soon after a (re)start are the start-up's own and never count towards a restart
XRUN_BACKOFF_S = 60.0            # the n-th restart in a row for underruns waits XRUN_BACKOFF_S * 2**(n-1) since the last one (a restart itself underruns)
XRUN_BACKOFF_MAX_S = 480.0              # below XRUN_QUIET_S, which counts from the last restart
XRUN_QUIET_S = 600.0             # this long without an underrun-restart and the backoff starts over
XRUN_WORDS = ("underrun", "xrun", "overrun", "Capture device is stalled")


def unit_name(slug: str) -> str:
    return f"{UNIT_PREFIX}{slug}.service"


class Systemd:
    """systemctl for the bridge units (the backend's user is allowed to manage amber-bridge@* by a polkit rule)."""

    async def _run(self, *args: str) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), SYSTEMCTL_TIMEOUT_S)
        except asyncio.TimeoutError:
            proc.kill()
            return 124, "timed out"
        return proc.returncode or 0, out.decode(errors="replace")

    async def start(self, unit: str) -> bool:
        rc, out = await self._run("systemctl", "start", "--no-block", unit)
        if rc:
            log.warning("systemctl start %s failed: %s", unit, out.strip())
        return rc == 0

    async def restart(self, unit: str) -> bool:
        rc, out = await self._run("systemctl", "restart", "--no-block", unit)
        if rc:
            log.warning("systemctl restart %s failed: %s", unit, out.strip())
        return rc == 0

    async def stop(self, unit: str) -> bool:
        rc, out = await self._run("systemctl", "stop", "--no-block", unit)
        if rc:
            log.warning("systemctl stop %s failed: %s", unit, out.strip())
        return rc == 0

    async def show(self, unit: str) -> dict:
        rc, out = await self._run("systemctl", "show", "-p", "ActiveState,SubState,NRestarts", unit)
        kv = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        try:
            restarts = int(kv.get("NRestarts", "0"))
        except ValueError:
            restarts = 0
        return {"active": kv.get("ActiveState", "unknown"), "sub": kv.get("SubState", ""), "restarts": restarts}

    async def xruns(self, unit: str, since: float) -> int:
        """Warnings in the unit's journal since `since` (epoch s) that mean an underrun or a stalled capture."""
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since))
        rc, out = await self._run("journalctl", "-u", unit, "--since", stamp, "-o", "cat", "--no-pager", "-q")
        return sum(1 for line in out.splitlines() if any(w in line for w in XRUN_WORDS)) if rc == 0 else 0


async def probe_camilla(port: int, host: str = "127.0.0.1") -> dict | None:
    """State and levels of one bridge from its own CamillaDSP websocket; None when it does not answer."""
    try:
        import camilladsp as cdsp
    except ImportError:                                   # pragma: no cover
        return None

    def work() -> dict:
        c = cdsp.CamillaClient(host, port)
        c.connect()
        try:
            st = c.general.state()
            return {"state": getattr(st, "name", str(st)).lower(), "rate_adjust": round(float(c.status.rate_adjust()), 6),
                    "buffer_level": int(c.status.buffer_level()), "load": round(float(c.status.processing_load()), 3),
                    "clipped": int(c.status.clipped_samples())}
        finally:
            c.disconnect()

    try:
        return await asyncio.wait_for(asyncio.to_thread(work), 3.0)
    except Exception:
        return None


class BridgeManager:
    """Keeps the set of running bridge units equal to the plans the controller hands in (`sync`) and reports their state."""

    def __init__(self, systemd: Any = None, *, directory: Path | None = None, probe: Callable[[int], Awaitable[dict | None]] | None = None,
                 wall: Callable[[], float] = time.time, on_change: Callable[[], None] | None = None):
        self.systemd = systemd or Systemd()
        self._dir = directory
        self.probe = probe or probe_camilla
        self.wall = wall
        self.on_change = on_change or (lambda: None)
        self.plans: dict[str, BridgePlan] = {}         # device id -> plan of the bridge that should run
        self.ports: dict[str, int] = {}
        self.started: dict[str, float] = {}            # device id -> epoch s of the last (re)start
        self.info: dict[str, dict] = {}                # device id -> last status
        self._texts: dict[str, dict[str, str]] = {}    # device id -> files last written
        self._lock = asyncio.Lock()
        self._xr_hist: dict[str, list[tuple[float, int]]] = {}   # device id -> (time, xruns) of the recent polls
        self._xr_restarts: dict[str, tuple[float, int]] = {}   # device id -> (time of the last underrun-restart, how many in a row)
        self._stuck: dict[str, int] = {}                 # device id -> consecutive polls with the bridge active but not processing
        self.settle_s = 2.0                              # sync() waits this long for the bridges to run (the caller unmutes behind them)

    @property
    def directory(self) -> Path:
        return self._dir or paths.GENERATED

    # ---- ports: stable per device while the backend lives; an existing .env file keeps its port across a backend restart
    def _port_for(self, plan: BridgePlan) -> int:
        if plan.device in self.ports:
            return self.ports[plan.device]
        env = self.directory / f"bridge-{plan.slug}.env"
        used = set(self.ports.values())
        try:
            port = int(re.search(r"^AMBER_BRIDGE_PORT=(\d+)$", env.read_text(), re.M).group(1))
            if port not in used:
                self.ports[plan.device] = port
                return port
        except (OSError, ValueError, AttributeError):
            pass
        port = BASE_PORT
        while port in used:
            port += 1
        self.ports[plan.device] = port
        return port

    def _write(self, plan: BridgePlan) -> bool:
        """Write the config files; True when anything changed."""
        files = camilla_gen.bridge_files(plan, self._port_for(plan))
        changed = files != self._texts.get(plan.device)
        if changed:
            self.directory.mkdir(parents=True, exist_ok=True)
            for name, text in files.items():
                camilla_gen.write_if_changed(self.directory / name, text)
            self._texts[plan.device] = files
        return changed

    async def sync(self, plans: list[BridgePlan], present: set[str], mapped: set[str] | None = None, *, restart: bool = False) -> None:
        """Make the running bridges match `plans` (devices that have mapped outputs and are rendered) for the cards in
        `present` (connected). New: write config, start. Changed config of a running bridge: restart. Card gone, mapping
        removed: stop (a bridge for a vanished card would only loop in restart-on-failure). `mapped`: every device that has a
        mapped output, so the ones without a plan (card absent) are reported as stopped. `restart`: restart the bridges that
        keep running too (the main instance reopened the loopback legs they read; a capture that lost its writer stalls)."""
        async with self._lock:
            wanted = {p.device: p for p in plans if p.device in present}
            for dev in [d for d in self.plans if d not in wanted]:
                plan = self.plans.pop(dev)
                await self.systemd.stop(unit_name(plan.slug))
                self.started.pop(dev, None)
                self.info[dev] = {"state": "stopped", "reason": "disconnected" if dev not in present else "unmapped"}
                self._texts.pop(dev, None)
                log.info("bridge %s stopped (%s)", plan.slug, self.info[dev]["reason"])
            for dev, plan in wanted.items():
                running = dev in self.plans
                changed = await asyncio.to_thread(self._write, plan)
                self.plans[dev] = plan
                unit = unit_name(plan.slug)
                if running and (changed or restart):
                    await self.systemd.restart(unit)
                    log.info("bridge %s restarted (%s)", plan.slug, "config changed" if changed else "legs reopened")
                elif not running:
                    # a unit that is already up was started by something else (the installer restarting units, a previous
                    # backend) and may run older config files: restart it so it reads the ones just written
                    if (await self.systemd.show(unit))["active"] in ("active", "activating"):
                        await self.systemd.restart(unit)
                    else:
                        await self.systemd.start(unit)
                    log.info("bridge %s started (card %s, %s Hz, %s)", plan.slug, plan.card_id, plan.rate, plan.format)
                else:
                    continue
                self.started[dev] = self.wall()
                self.info[dev] = {"state": "starting"}
            for dev in {p.device for p in plans} | (mapped or set()):
                if dev not in wanted:
                    self.info.setdefault(dev, {"state": "stopped", "reason": "disconnected"})
            for dev in [d for d in self.info if d not in wanted and d not in ({p.device for p in plans} | (mapped or set()))]:
                del self.info[dev]                               # mapping removed long ago: nothing to report any more
            self.on_change()
        if self.plans:
            await self.wait_running(self.settle_s)

    @staticmethod
    def _leg_settings(env: str) -> list[str]:
        return sorted(l for l in env.splitlines() if l and not l.startswith("AMBER_BRIDGE_PORT="))

    async def release_changed(self, plans: list[BridgePlan], wait_s: float = 3.0) -> list[str]:
        """Stop the bridges whose loopback leg (capture PCM, format, channels or rate) is about to change, and wait until their units are
        down. A loopback cable has one rate and format: while an old reader still holds the capture side, the main instance's
        playback open fails (`snd_pcm_hw_params_set_rate: Invalid argument`) and CamillaDSP stays stopped. Called BEFORE the main
        config that reopens the legs; sync() starts them again behind it. Returns the device ids released."""
        async with self._lock:
            gone = []
            for plan in plans:
                new = camilla_gen.bridge_files(plan, self._port_for(plan)).get(f"bridge-{plan.slug}.env", "")
                old = (self._texts.get(plan.device) or {}).get(f"bridge-{plan.slug}.env")
                if old is None:
                    try:
                        old = (self.directory / f"bridge-{plan.slug}.env").read_text()
                    except OSError:
                        old = None
                unit = unit_name(plan.slug)
                if old is None or self._leg_settings(old) == self._leg_settings(new):
                    continue
                if (await self.systemd.show(unit))["active"] not in ("active", "activating", "reloading"):
                    continue
                await self.systemd.stop(unit)
                gone.append(plan.device)
            deadline = time.monotonic() + wait_s
            for dev in gone:
                unit = unit_name((self.plans.get(dev) or next(p for p in plans if p.device == dev)).slug)
                while time.monotonic() < deadline and (await self.systemd.show(unit))["active"] in ("active", "activating", "deactivating"):
                    await asyncio.sleep(0.1)
                self.plans.pop(dev, None)
                self.started.pop(dev, None)
                self._texts.pop(dev, None)
                self.info[dev] = {"state": "starting"}
            if gone:
                log.info("bridges released before the main reopens the legs: %s", ", ".join(gone))
            return gone

    async def wait_running(self, timeout: float = 2.0) -> bool:
        """Wait (at most `timeout` s) until every bridge reports running, so the caller can unmute behind them."""
        deadline = time.monotonic() + timeout
        while True:
            states = [(await self.probe(self._port_for(p))) for p in list(self.plans.values())]
            if all(st and st.get("state") == "running" for st in states):
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.1)

    def xrun_restart_wait(self, dev: str) -> float:
        """Seconds until an underrun-restart of this bridge is allowed again (<= 0: now). Each restart in a row doubles the wait
        (a restart underruns by itself, so restarting at every burst only feeds the next one); a quiet spell resets it."""
        last, n = self._xr_restarts.get(dev, (0.0, 0))
        if n == 0 or self.wall() - last >= XRUN_QUIET_S:
            return 0.0
        return last + min(XRUN_BACKOFF_S * 2 ** (n - 1), XRUN_BACKOFF_MAX_S) - self.wall()

    async def poll(self) -> None:
        """Refresh the status of every bridge that should run."""
        async with self._lock:
            for dev, plan in list(self.plans.items()):
                unit = unit_name(plan.slug)
                sh = await self.systemd.show(unit)
                probe = await self.probe(self._port_for(plan)) if sh["active"] == "active" else None
                if sh["active"] == "active" and probe and probe.get("state") == "running":
                    state = "running"
                elif sh["active"] in ("failed",) or sh["sub"] in ("auto-restart",) or sh["restarts"] > 0 and sh["active"] != "active":
                    state = "error"
                elif sh["active"] == "active" and probe is not None:
                    state = "starting" if probe.get("state") in ("starting", "paused", "inactive") else "error"
                elif sh["active"] == "active":
                    state = "starting"
                else:
                    state = "error" if self.wall() - self.started.get(dev, 0) > 10 else "starting"
                # a bridge whose capture lost its writer (the main instance reopened the legs) sits stalled: restart it
                stuck = (sh["active"] == "active" and probe is not None and probe.get("state") in ("inactive", "stalled")) \
                    or sh["active"] in ("inactive", "failed")       # stopped from outside / gave up: its card is still planned
                self._stuck[dev] = self._stuck.get(dev, 0) + 1 if stuck else 0
                if self._stuck[dev] >= STUCK_POLLS and self.wall() - self.started.get(dev, 0) > 15:
                    log.warning("bridge %s is %s; restarting it", plan.slug, probe.get("state") if probe else sh["active"])
                    await self.systemd.restart(unit)
                    self.started[dev] = self.wall()
                    self._stuck[dev] = 0
                xruns = await self.systemd.xruns(unit, self.started.get(dev, self.wall()))
                hist = self._xr_hist.setdefault(dev, [])
                hist.append((self.wall(), xruns))
                del hist[:-int(XRUN_RESTART[1] / POLL_S) - 2]
                recent = [x for t, x in hist if self.wall() - t <= XRUN_RESTART[1]]
                if sh["active"] == "active" and recent and xruns - recent[0] >= XRUN_RESTART[0] and self.wall() - self.started.get(dev, 0) > XRUN_GRACE_S:
                    if self.xrun_restart_wait(dev) <= 0:
                        log.warning("bridge %s underran %d times in %d s; restarting it", plan.slug, xruns - recent[0], XRUN_RESTART[1])
                        last, n = self._xr_restarts.get(dev, (0.0, 0))
                        self._xr_restarts[dev] = (self.wall(), n + 1 if self.wall() - last < XRUN_QUIET_S else 1)
                        await self.systemd.restart(unit)
                        self.started[dev] = self.wall()
                        hist.clear()
                        xruns = 0
                info = {"state": state, "unit": unit, "rate": plan.rate, "format": plan.format, "resample": plan.resample,
                        "restarts": sh["restarts"], "xruns": xruns}
                if probe:
                    info.update(buffer_level=probe.get("buffer_level"), rate_adjust=probe.get("rate_adjust"), load=probe.get("load"))
                if info != self.info.get(dev):
                    self.info[dev] = info
                    self.on_change()

    def status(self, device: str) -> dict | None:
        """The `bridge` object of state.devices[...] (None: this device has no bridge)."""
        info = self.info.get(device)
        if info is None:
            return None
        plan = self.plans.get(device)
        return {"unit": unit_name(plan.slug) if plan else None, "rate": plan.rate if plan else None, **info}

    async def stop_all(self) -> None:
        async with self._lock:
            for plan in list(self.plans.values()):
                await self.systemd.stop(unit_name(plan.slug))
            self.plans.clear()
            self.started.clear()
            self._texts.clear()


class MockBridges(BridgeManager):
    """No systemd, no files: records what the controller asked for (dev machines, --mock-hw)."""

    class _Fake:
        def __init__(self):
            self.calls: list[tuple[str, str]] = []
            self.up: set[str] = set()

        async def start(self, unit):
            self.calls.append(("start", unit)); self.up.add(unit); return True

        async def restart(self, unit):
            self.calls.append(("restart", unit)); self.up.add(unit); return True

        async def stop(self, unit):
            self.calls.append(("stop", unit)); self.up.discard(unit); return True

        async def show(self, unit):
            return {"active": "active" if unit in self.up else "inactive", "sub": "running" if unit in self.up else "dead", "restarts": 0}

        async def xruns(self, unit, since):
            return 0

    def __init__(self, **kw):
        async def probe(port):
            return {"state": "running", "buffer_level": 1024, "rate_adjust": 1.0, "load": 0.01, "clipped": 0}
        super().__init__(self._Fake(), probe=probe, **kw)

    def _write(self, plan):
        files = camilla_gen.bridge_files(plan, self._port_for(plan))
        changed = files != self._texts.get(plan.device)
        self._texts[plan.device] = files
        return changed
