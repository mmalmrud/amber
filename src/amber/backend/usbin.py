"""USB inputs as a source: the analog input of a USB capture card (a line-in dongle, an audio interface) plays through the normal Amber chain.

    USB capture card --(WirePlumber rule 53: the card's capture node exists, its output node does not)--> PipeWire source
        --> pw-loopback (supervised child process) --> PipeWire sink "Amber" (aloop) --> CamillaDSP --> outputs

Pieces
    UsbIn       the service: pick the card, start/stop pw-loopback, a meter (pw-cat reading the same source) for the live level
                and the optional auto-switch, trim, hot-unplug, `state()` for the snapshot
    Pw          what it needs from PipeWire (node list from pw-dump, the stream volume through pw-cli); FakePw in the tests
    spawn       how processes start (asyncio subprocess); the tests pass a fake that returns scripted processes

Exclusion rules (docs/ARCHITECTURE.md, "USB inputs"): one card cannot be captured by a USB input and by room correction at once, so the
controller refuses `rc.start` while a USB input plays and the input refuses to start while the wizard's SETUP/MEASURE has the card open.
Nothing here touches the system outside the injected `spawn` and `Pw`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import sys
import time
from array import array
from typing import Any, Awaitable, Callable

log = logging.getLogger("amber.usbin")

SINK = "amber_loopback"                # the PipeWire sink of the aloop (system/home/.config/pipewire/pipewire.conf.d)
CAP_NAME = "amber_usb_in"           # the loopback's capture stream node (reads the card's source)
OUT_NAME = "amber_usb_out"          # its playback stream node (feeds the Amber sink); trim is applied here
RATE = 48000                           # the meter's rate (PipeWire converts); the loopback itself follows the graph
METER_WINDOW_S = 0.1                   # peak over this much audio per reading
PUBLISH_S = 0.2                        # level updates reach the clients at most this often (and only when the rounded value moved)
FIND_TRIES, FIND_WAIT_S = 12, 0.5      # the capture node appears a moment after the card (WirePlumber creates it)
MONITOR_RETRY_S = 5.0
STOP_WAIT_S = 2.0
FLOOR_DB = -120.0


class UsbInError(Exception):
    """A refused or failed USB input action; the text is shown on the panel (uppercase, short)."""


# ------------------------------------------------------------------ pure helpers

def peak_dbfs(buf: bytes) -> float:
    """Peak of interleaved signed 16-bit little-endian samples in dBFS (FLOOR_DB for silence or nothing)."""
    n = len(buf) // 2
    if not n:
        return FLOOR_DB
    a = array("h")
    a.frombytes(buf[:n * 2])
    if sys.byteorder == "big":
        a.byteswap()
    p = max(max(a), -min(a))
    return FLOOR_DB if p <= 0 else max(FLOOR_DB, 20.0 * math.log10(min(p, 32768) / 32768.0))


def trim_to_linear(db: float) -> float:
    return 10.0 ** (float(db) / 20.0)


def source_node(nodes: list[dict], card) -> dict | None:
    """The PipeWire capture node of `card` (a hardware.Card) among `nodes` ([{id, name, props}] from Pw.nodes): an Audio/Source whose
    ALSA card index (`alsa.card`) is the card's, else whose card name or hw path names it. Prefers the analog node."""
    found = []
    for n in nodes:
        p = n.get("props", {})
        if p.get("media.class") != "Audio/Source" or not str(n.get("name", "")).startswith("alsa_input."):
            continue
        path = str(p.get("api.alsa.path", ""))
        if (str(p.get("alsa.card", "")) == str(card.index) or p.get("alsa.card_name") == card.name
                or re.search(rf"(CARD={re.escape(card.card_id)}\b|^hw:{re.escape(card.card_id)}\b)", path)):
            found.append(n)
    found.sort(key=lambda n: ("analog" not in n["name"], n["name"]))
    return found[0] if found else None


def loopback_argv(source_name: str, latency_ms: int) -> list[str]:
    """pw-loopback from the card's source into the Amber sink. The capture side never falls back to another source (a vanished
    card must not make it record something else) and does not reconnect on its own: the backend decides what happens next."""
    cap = f"node.name={CAP_NAME} target.object={source_name} node.dont-fallback=true node.dont-reconnect=true node.passive=false"
    play = f"node.name={OUT_NAME} target.object={SINK} node.dont-fallback=true node.dont-reconnect=true media.role=Music"
    return ["pw-loopback", "-n", "amber_usb", "-l", str(int(latency_ms)), "-i", cap, "-o", play]


def meter_argv(source_name: str) -> list[str]:
    return ["pw-cat", "--record", "--target", source_name, "--rate", str(RATE), "--channels", "2", "--format", "s16",
            "--latency", "50ms", "-P", "node.name=amber_usb_meter", "-"]


# ------------------------------------------------------------------ system side

async def real_spawn(argv: list[str], *, stdout: bool = False):
    """Start a child process; stdout is only piped for the meter. stderr is piped (the last lines tell why it died)."""
    return await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE if stdout else asyncio.subprocess.DEVNULL,
                                                stderr=asyncio.subprocess.PIPE)


class Pw:
    """The PipeWire facts and the one knob a USB input needs (pw-dump, pw-cli)."""

    async def _run(self, *argv: str, timeout: float = 5.0, merge: bool = True) -> tuple[int, str]:
        """merge: stderr goes into the output (messages); off for JSON, where a warning on stderr must not break the parse."""
        proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT if merge else asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return 124, "timed out"
        return proc.returncode or 0, out.decode(errors="replace")

    async def nodes(self) -> list[dict]:
        rc, out = await self._run("pw-dump", "Node", merge=False)
        if rc:
            raise UsbInError("PIPEWIRE NOT RESPONDING")
        try:
            data = json.loads(out)
        except ValueError:
            raise UsbInError("PIPEWIRE NOT RESPONDING")
        res = []
        for o in data:
            props = (o.get("info") or {}).get("props") or {}
            if o.get("type") == "PipeWire:Interface:Node" and props.get("node.name"):
                res.append({"id": o["id"], "name": props["node.name"], "props": props, "state": (o.get("info") or {}).get("state")})
        return res

    async def set_volume(self, node_name: str, linear: float) -> bool:
        node = next((n for n in await self.nodes() if n["name"] == node_name), None)
        if node is None:
            return False
        rc, out = await self._run("pw-cli", "set-param", str(node["id"]), "Props", "{ volume: %.5f }" % linear)
        if rc:
            log.warning("pw-cli set-param %s failed: %s", node_name, out.strip()[-200:])
        return rc == 0


class UsbIn:
    """The USB inputs service: one input plays at a time, chosen by registry id. Callbacks keep it free of the controller:
        cfg() -> settings tree (usb.*), cards() -> [hardware.Card], changed(), rc_busy(card) -> bool (room correction has the card open),
        source() -> current source name, playing() -> something else is audibly playing, trigger(id) -> awaitable (auto-switch to that input)."""

    def __init__(self, cfg: Callable[[], dict], cards: Callable[[], list], changed: Callable[[], None], *,
                 rc_busy: Callable[[Any], bool] = lambda c: False, source: Callable[[], str] = lambda: "",
                 playing: Callable[[], bool] = lambda: False, trigger: Callable[[str], Awaitable[None]] | None = None,
                 spawn=real_spawn, pw: Pw | None = None, clock: Callable[[], float] = time.monotonic,
                 find_wait_s: float = FIND_WAIT_S, monitor_retry_s: float = MONITOR_RETRY_S):
        self.cfg, self.cards, self.changed, self.rc_busy, self.source, self.playing, self.trigger = cfg, cards, changed, rc_busy, source, playing, trigger
        self.spawn, self.pw, self.clock = spawn, pw or Pw(), clock
        self.find_wait_s, self.monitor_retry_s = find_wait_s, monitor_retry_s
        self.state_name = "idle"                  # idle | starting | running | error
        self.error: str | None = None
        self.level_db: float | None = None        # peak of the last window, after trim, rounded to 0.1; None: not measured
        self.card = None                          # the card in use while starting/running
        self.selected: str | None = None          # the input chosen last (shown on NOW after an error, tried again by `start()` without an id)
        self._loop_proc = None
        self._tasks: list[asyncio.Task] = []
        self._monitors: dict[str, asyncio.Task] = {}
        self._above: dict[str, float] = {}
        self._lock = asyncio.Lock()
        self._published = (None, 0.0)
        self._err_tail = ""
        self.hold_monitors = False                # room correction handover in progress: no monitor may (re)start

    # ---- what the shell sees
    def capture_cards(self) -> list:
        return [c for c in self.cards() if getattr(c, "capture", False)]

    def input_cfg(self, did: str) -> dict:
        """trim_db / auto_switch of one input (the registry id keys `usb.inputs`; nothing stored = the defaults)."""
        return {"trim_db": 0.0, "auto_switch": False, **self.cfg()["usb"]["inputs"].get(did, {})}

    def pick_card(self, did: str | None = None):
        """The card of registry id `did` (None if it is not present or cannot capture); without an id the input chosen last, else the first one."""
        cards = self.capture_cards()
        if did:
            return next((c for c in cards if c.id == did), None)
        return next((c for c in cards if c.id == self.selected), None) or (cards[0] if cards else None)

    @property
    def active(self) -> bool:
        return self.state_name in ("starting", "running")

    def state(self) -> dict:
        cards = self.capture_cards()
        sel = self.card if self.active else self.pick_card()
        inputs = []
        for c in cards:
            st = "playing" if self.active and self.card is not None and self.card.id == c.id else "busy" if self.rc_busy(c) else "available"
            inputs.append({"id": c.id, "name": c.name, "state": st, **self.input_cfg(c.id)})
        return {"available": bool(cards), "state": self.state_name, "error": self.error,
                "device": sel.id if sel else None, "name": sel.name if sel else None,
                "level_db": self.level_db if self.state_name == "running" else None, "inputs": inputs}

    # ---- start / stop
    async def start(self, did: str | None = None, wait_link: bool = True) -> None:
        """Start the loopback on input `did`. Failures leave state `error` (with the reason) and raise UsbInError.
        `wait_link`: wait for the playback stream to run (needs a consumer on the Amber sink: not without CamillaDSP)."""
        async with self._lock:
            if self.active:
                return
            await self._stop_monitor()
            card = self.pick_card(did)
            if card is None:
                self._fail("INPUT NOT AVAILABLE" if did else "NO USB AUDIO INPUTS", did)
            if self.rc_busy(card):
                self._fail("ROOM CORRECTION HAS THE INPUT: LEAVE IT FIRST", did)
            self.card, self.selected, self.state_name, self.error, self.level_db = card, card.id, "starting", None, None
            self._published = (None, 0.0)
            self.changed()
            node = None
            for i in range(FIND_TRIES):
                try:
                    node = source_node(await self.pw.nodes(), card)
                except UsbInError as e:
                    self._fail(str(e))
                if node or i == FIND_TRIES - 1:
                    break
                await asyncio.sleep(self.find_wait_s)
            if node is None:
                self._fail("INPUT NOT READY: " + card.name.upper())
            try:
                self._loop_proc = await self.spawn(loopback_argv(node["name"], int(self.cfg()["usb"]["latency_ms"])))
            except (OSError, FileNotFoundError) as e:
                self._fail("PW-LOOPBACK MISSING" if isinstance(e, FileNotFoundError) else f"CANNOT START: {e}"[:60].upper())
            self._err_tail = ""
            if wait_link:
                await self._wait_linked()
            self.state_name = "running"
            self._tasks = [asyncio.ensure_future(self._watch(self._loop_proc)),
                           asyncio.ensure_future(self._drain(self._loop_proc)),
                           asyncio.ensure_future(self._meter_loop(node["name"], card, publish=True))]
            self.changed()
        await self.apply_trim()                     # before the caller unmutes: the stream starts at the input's trim

    async def _wait_linked(self) -> None:
        """Until the loopback's playback stream is running (linked into the Amber sink and pulling data); the caller unmutes after this.
        Gives up after the same time as the node search (the input then still starts, the first moment may click)."""
        for _ in range(FIND_TRIES):
            try:
                node = next((n for n in await self.pw.nodes() if n["name"] == OUT_NAME), None)
            except UsbInError:
                return
            if node is not None and node.get("state") == "running":
                return
            await asyncio.sleep(self.find_wait_s)
        log.warning("USB input: the loopback stream did not reach the running state in time")

    def _fail(self, text: str, did: str | None = None):
        if did:
            self.selected = did
        self.state_name, self.error, self.level_db, self.card = "error", text, None, None
        self.changed()
        raise UsbInError(text)

    async def stop(self, error: str | None = None) -> None:
        """Stop the loopback and the meter; `error` (the reason shown on NOW) puts the state to `error`, else `idle`."""
        async with self._lock:
            tasks, self._tasks = self._tasks, []
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            proc, self._loop_proc = self._loop_proc, None
            if proc is not None:
                await self._kill(proc)
            self.state_name, self.error, self.level_db, self.card = ("error" if error else "idle"), error, None, None
            self.changed()
        self.sync_monitor()

    @staticmethod
    async def _kill(proc) -> None:
        if proc.returncode is not None:
            return
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), STOP_WAIT_S)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
        except ProcessLookupError:
            pass

    async def _drain(self, proc) -> None:
        """Keep the tail of stderr (it says why pw-loopback died) and never let the pipe fill up."""
        if proc.stderr is None:
            return
        while True:
            line = await proc.stderr.readline()
            if not line:
                return
            self._err_tail = line.decode(errors="replace").strip()[-120:] or self._err_tail

    async def _watch(self, proc) -> None:
        """pw-loopback ended on its own: the input stops with the reason (the meter goes with it)."""
        rc = await proc.wait()
        if self._loop_proc is not proc:
            return
        log.warning("pw-loopback exited with %s: %s", rc, self._err_tail)
        for t in self._tasks:
            if t is not asyncio.current_task():
                t.cancel()
        self._tasks = []
        self._loop_proc = None
        self.state_name, self.error, self.level_db, self.card = "error", "INPUT STOPPED UNEXPECTEDLY", None, None
        self.changed()
        self.sync_monitor()

    async def card_removed(self, ids: set[str]) -> None:
        """DeviceWatcher: these card ids went away. Hot-unplug of the card in use stops the input cleanly."""
        if self.active and self.card is not None and self.card.id in ids:
            await self.stop(f"{self.card.name.upper()} UNPLUGGED")
        for did in ids & set(self._monitors):
            await self._stop_monitor(did)

    # ---- trim
    async def apply_trim(self) -> None:
        """The stream volume of the playback side, from the input's trim_db (retried while the stream nodes are still appearing)."""
        for _ in range(10):
            if not self.active or self.card is None:
                return
            try:
                if await self.pw.set_volume(OUT_NAME, trim_to_linear(self.input_cfg(self.card.id)["trim_db"])):
                    return
            except UsbInError:
                pass
            await asyncio.sleep(self.find_wait_s)
        log.warning("USB input trim could not be applied (stream node %s not found)", OUT_NAME)

    async def inputs_changed(self) -> None:
        """usb.set_input stored something: trim applies live, the auto-switch monitors follow."""
        if self.active:
            await self.apply_trim()
        self.sync_monitor()
        self.changed()

    async def settings_changed(self, key: str) -> None:
        if key == "usb.latency_ms" and self.state_name == "running":
            did = self.card.id
            await self.stop()
            try:
                await self.start(did)
            except UsbInError:
                pass
        self.sync_monitor()
        self.changed()

    # ---- meter (level while running, signal detection for the auto-switch)
    async def _meter_loop(self, node_name: str, card, *, publish: bool) -> None:
        """Read the card's source with pw-cat and publish the peak level (or feed the signal detector); ends when the stream ends."""
        proc = None
        try:
            proc = await self.spawn(meter_argv(node_name), stdout=True)
            win = int(RATE * METER_WINDOW_S) * 4
            while True:
                peak = peak_dbfs(await proc.stdout.readexactly(win))
                if not publish and self.rc_busy(card):         # room correction took the card: let go of it at once
                    break
                if publish:
                    self._publish(peak + float(self.input_cfg(card.id)["trim_db"]))
                else:
                    self._detect(card.id, peak)
        except (asyncio.IncompleteReadError, OSError, ConnectionError):
            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("USB input meter")
        finally:
            if proc is not None:
                await self._kill(proc)
        if publish and self.state_name == "running":
            self.level_db = None
            self.changed()

    def _publish(self, db: float) -> None:
        db = round(max(FLOOR_DB, db), 1)
        prev, at = self._published
        now = self.clock()
        if prev is None or (db != prev and now - at >= PUBLISH_S):
            self._published = (db, now)
            self.level_db = db
            self.changed()

    # ---- auto-switch: per input, while no USB input plays and the option is on for it, watch the input for a signal
    def _monitor_ids(self) -> set[str]:
        if self.trigger is None or self.active or self.hold_monitors:
            return set()
        return {c.id for c in self.capture_cards() if self.input_cfg(c.id)["auto_switch"] and not self.rc_busy(c)}

    def sync_monitor(self) -> None:
        want = self._monitor_ids()
        for did in list(self._monitors):
            if did not in want or self._monitors[did].done():
                t = self._monitors.pop(did)
                t.cancel()
        for did in want - set(self._monitors):
            self._monitors[did] = asyncio.ensure_future(self._monitor_run(did))

    async def release(self, timeout: float = 3.0) -> None:
        """Hand the cards over to room correction: stop every auto-switch monitor, wait until its pw-cat has exited (the kill is awaited)
        and until no capture card's PipeWire source is still `running`, so the wizard's arecord cannot meet a busy card. No monitor starts
        again while this runs (`hold_monitors`); the caller changes the wizard's step right after, which keeps them off for that card."""
        self.hold_monitors = True
        try:
            await self._stop_monitor()
            if self.active:
                return                                   # the playing input itself is refused elsewhere (rc blocker); nothing to wait for
            tries = max(1, int(timeout / max(self.find_wait_s, 0.001)))
            for _ in range(tries):
                try:
                    nodes = await self.pw.nodes()
                except UsbInError:
                    return
                if not any((n := source_node(nodes, c)) is not None and n.get("state") == "running" for c in self.capture_cards()):
                    return
                await asyncio.sleep(self.find_wait_s)
            log.warning("USB input release: a capture source is still running after %.1f s", timeout)
        finally:
            self.hold_monitors = False

    async def _stop_monitor(self, did: str | None = None) -> None:
        """Stop the monitor of `did` (all of them without an id); never cancels the task it is called from."""
        for k in [did] if did else list(self._monitors):
            t = self._monitors.pop(k, None)
            if t is not None and not t.done() and t is not asyncio.current_task():
                t.cancel()
                await asyncio.gather(t, return_exceptions=True)

    async def _monitor_run(self, did: str) -> None:
        while True:
            card = self.pick_card(did)
            try:
                node = source_node(await self.pw.nodes(), card) if card else None
            except UsbInError:
                node = None
            if node is not None and not self.rc_busy(card):
                self._above.pop(did, None)
                await self._meter_loop(node["name"], card, publish=False)
            await asyncio.sleep(self.monitor_retry_s)

    def _detect(self, did: str, peak_db: float) -> None:
        """One meter window: a signal above the threshold for the hold time (and nothing else audibly playing) triggers the switch.
        The trigger runs as its own task: it ends in start(), which cancels the monitors."""
        c = self.cfg()["usb"]                                  # the threshold is on the raw input peak, before the input's trim
        now = self.clock()
        if peak_db < float(c["auto_threshold_db"]):
            self._above.pop(did, None)
            return
        since = self._above.setdefault(did, now)
        if now - since >= float(c["auto_hold_s"]) and not self.playing() and self.trigger is not None:
            self._above.pop(did, None)
            asyncio.ensure_future(self.trigger(did))

    async def close(self) -> None:
        await self._stop_monitor()
        if self.active:
            await self.stop()


class MockUsbIn(UsbIn):
    """--mock-hw: a pretend USB capture card and a wandering level, no processes."""

    class _Card:
        id, card_id, index, name, capture = "usb:mock:0001", "MOCKIN", 9, "Mock USB Input", True

    def capture_cards(self) -> list:
        return [self._Card()]

    async def start(self, did: str | None = None, wait_link: bool = True) -> None:
        async with self._lock:
            if self.active:
                return
            self.card = self.pick_card(did)
            self.selected, self.state_name, self.error = self.card.id, "running", None
            self._published = (None, 0.0)
            self._tasks = [asyncio.ensure_future(self._wander())]
            self.changed()

    async def _wander(self) -> None:
        t = 0.0
        while True:
            t += 0.3
            self._publish(-24.0 + 14.0 * math.sin(t) + 4.0 * math.sin(t * 2.7) + float(self.input_cfg(self.card.id)["trim_db"]))
            await asyncio.sleep(0.25)

    async def apply_trim(self) -> None:
        return None
