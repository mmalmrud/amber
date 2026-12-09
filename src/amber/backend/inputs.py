"""Hardware inputs via evdev: rotary encoder (REL_X), push (KEY_PLAYPAUSE), headphone switch.

python-evdev is optional (not available on non-Linux dev machines) and missing devices are normal:
we log once and rescan every few seconds. Everything is reported through one async callback
`emit(name, value)` with names: "encoder" (+/-n), "push", "long", "headphones" (bool).
"""
from __future__ import annotations

import asyncio
import logging
import struct
import sys
from typing import Awaitable, Callable

try:
    import evdev
    from evdev import ecodes
except ImportError:                    # pragma: no cover - non-Linux dev machines
    evdev = None
    ecodes = None

log = logging.getLogger("amber.inputs")
Emit = Callable[[str, object], Awaitable[None]]

LONG_PRESS_S = 1.0       # held this long -> "long" (home)
GIVE_UP_S = 4.0          # held longer than this -> ignore the whole press (stuck / ghost key)


class PushDetector:
    """short press -> "push" on release; hold LONG_PRESS_S -> "long" once; ignore after GIVE_UP_S."""

    def __init__(self, emit: Emit, long_s: float = LONG_PRESS_S, give_up_s: float = GIVE_UP_S):
        self.emit, self.long_s, self.give_up_s = emit, long_s, give_up_s
        self._timer: asyncio.TimerHandle | None = None
        self._held_since: float | None = None
        self._long_fired = False
        self._tasks: set[asyncio.Task] = set()

    def _spawn(self, name: str) -> None:
        t = asyncio.get_running_loop().create_task(self.emit(name, None))
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    def press(self) -> None:
        if self._held_since is not None:        # repeat / duplicate down event
            return
        loop = asyncio.get_running_loop()
        self._held_since, self._long_fired = loop.time(), False
        self._timer = loop.call_later(self.long_s, self._long)

    def _long(self) -> None:
        self._long_fired = True
        self._spawn("long")

    def release(self) -> None:
        if self._held_since is None:
            return
        held = asyncio.get_running_loop().time() - self._held_since
        if self._timer:
            self._timer.cancel()
        self._held_since = self._timer = None
        if not self._long_fired and held < self.give_up_s:
            self._spawn("push")


def _switch_state(dev, code: int) -> bool | None:
    """Initial state of an EV_SW switch via EVIOCGSW (python-evdev has no wrapper)."""
    try:
        import fcntl
        n = 8
        buf = bytearray(n)
        req = (2 << 30) | (n << 16) | (ord("E") << 8) | 0x1B
        fcntl.ioctl(dev.fd, req, buf)
        return bool(buf[code // 8] & (1 << (code % 8)))
    except Exception:
        return None


class EvdevInputs:
    def __init__(self, emit: Emit):
        self.emit = emit
        self.encoder = False            # device found
        self.headphone_detect = False
        self._warned = False
        self._tasks: dict[str, asyncio.Task] = {}

    async def run(self) -> None:
        if evdev is None or not sys.platform.startswith("linux"):
            log.info("evdev not available; hardware inputs disabled")
            return
        while True:
            self._scan()
            await asyncio.sleep(5)

    def _scan(self) -> None:
        wanted = {}
        for path in evdev.list_devices():
            if path in self._tasks and not self._tasks[path].done():
                continue
            try:
                dev = evdev.InputDevice(path)
                caps = dev.capabilities()
            except Exception:
                continue
            rel = ecodes.REL_X in caps.get(ecodes.EV_REL, [])
            key = ecodes.KEY_PLAYPAUSE in caps.get(ecodes.EV_KEY, [])
            sw = ecodes.SW_HEADPHONE_INSERT in caps.get(ecodes.EV_SW, [])
            if rel or key or sw:
                wanted[path] = dev
            else:
                dev.close()
        for path, dev in wanted.items():
            log.info("input device %s (%s)", dev.name, path)
            self._tasks[path] = asyncio.create_task(self._read(dev))
        found = bool(wanted) or any(not t.done() for t in self._tasks.values())
        if not found and not self._warned:
            log.info("no encoder / headphone-detect input devices found; will keep looking")
            self._warned = True

    async def _read(self, dev) -> None:
        push = PushDetector(self.emit)
        caps = dev.capabilities()
        if ecodes.SW_HEADPHONE_INSERT in caps.get(ecodes.EV_SW, []):
            self.headphone_detect = True
            state = _switch_state(dev, ecodes.SW_HEADPHONE_INSERT)
            if state is not None:
                await self.emit("headphones", state)
        if ecodes.REL_X in caps.get(ecodes.EV_REL, []):
            self.encoder = True
        try:
            async for ev in dev.async_read_loop():
                if ev.type == ecodes.EV_REL and ev.code == ecodes.REL_X:
                    await self.emit("encoder", int(ev.value))
                elif ev.type == ecodes.EV_KEY and ev.code == ecodes.KEY_PLAYPAUSE:
                    if ev.value == 1:
                        push.press()
                    elif ev.value == 0:
                        push.release()
                elif ev.type == ecodes.EV_SW and ev.code == ecodes.SW_HEADPHONE_INSERT:
                    await self.emit("headphones", bool(ev.value))
        except OSError:
            log.warning("input device %s went away", dev.path)
        finally:
            dev.close()


class MockInputs:
    """No hardware; the mock HTTP endpoints (see app.py) call emit() directly."""

    encoder = True
    headphone_detect = True

    def __init__(self, emit: Emit):
        self.emit = emit

    async def run(self) -> None:
        await asyncio.Event().wait()
