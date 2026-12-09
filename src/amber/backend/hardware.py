"""Audio device discovery and hot-plug (docs/ARCHITECTURE.md, "Devices").

`DeviceWatcher` lists the ALSA cards from /proc/asound/cards, /proc/asound/cardN/{usbid,stream0} and
/sys/class/sound/cardN/device/.. (the USB device: idVendor, idProduct, serial, product, busnum), and reports
changes. Stdlib only. Change detection is a rescan every `interval_s` (2-5 s, the source of truth) plus an immediate
rescan when a netlink uevent socket (NETLINK_KOBJECT_UEVENT, the udev group, readable without root) sees a `sound` or
`usb` event. pyudev is not used: the socket gives the same trigger without a new pinned dependency, and a missing
socket (or a non-Linux dev machine) only means the periodic rescan does the job.

Device ids never use the ALSA card index (it changes with the enumeration order):
  usb:VID:PID:SERIAL     when the USB device has a serial number
  usb:VID:PID@usbB/PORT  without one (B = bus number, PORT = the port path under it, e.g. usb1/1-2), so a second
                         identical serial-less card is told apart by its port
  alsa:CARDID            everything that is not USB (HDMI, the DAC8x, the Pi's headphone jack)
The ALSA name of a card is hw:CARD=<card id>. The Loopback card (the player side of the main chain) is ignored. HDMI
cards are listed with kind "hdmi".
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

log = logging.getLogger("amber.hardware")

PROC_ASOUND = Path("/proc/asound")
SYS_SOUND = Path("/sys/class/sound")
SCAN_INTERVAL_S = 3.0
UEVENT_SETTLE_S = 0.4          # after an event: let the card finish probing (stream0 appears a moment later)
NETLINK_KOBJECT_UEVENT = 15
UDEV_GROUP = 2
STANDARD_RATES = (8000, 11025, 16000, 22050, 32000, 44100, 48000, 88200, 96000, 176400, 192000)
CARD_RE = re.compile(r"^\s*(\d+)\s+\[(\S+?)\s*\]:\s*(\S+)\s+-\s+(.*?)\s*$")


@dataclass(frozen=True)
class Card:
    id: str                       # stable id, see the module docstring
    card_id: str                  # ALSA card id (hw:CARD=<card_id>)
    index: int                    # current card index (informational only, never stored)
    name: str
    kind: str                     # "usb" | "hdmi" | "platform"
    channels: int = 0             # playback; 0 = unknown (no stream0, e.g. HDMI)
    rates: tuple = ()
    formats: tuple = ()
    capture: bool = False         # has a capture stream (LINE IN later)
    vid_pid: str | None = None
    port: str | None = None

    def snapshot(self) -> dict:
        return {"id": self.id, "card_id": self.card_id, "name": self.name, "kind": self.kind, "channels": self.channels,
                "rates": list(self.rates), "formats": list(self.formats), "capture": self.capture}


def _read(p: Path) -> str:
    try:
        return p.read_text(errors="replace").strip()
    except OSError:
        return ""


def parse_cards(text: str) -> list[tuple[int, str, str, str, str]]:
    """/proc/asound/cards -> [(index, card id, driver, short name, long name)]."""
    out, cur = [], None
    for line in text.splitlines():
        m = CARD_RE.match(line)
        if m:
            cur = [int(m.group(1)), m.group(2), m.group(3), m.group(4), ""]
            out.append(cur)
        elif cur is not None and line.strip() and not cur[4]:
            cur[4] = line.strip()
    return [tuple(c) for c in out]


def _expand_rates(spec: str) -> list[int]:
    spec = spec.strip()
    if "continuous" in spec or " - " in spec:
        m = re.match(r"^(\d+)\s*-\s*(\d+)", spec)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            return [r for r in STANDARD_RATES if lo <= r <= hi]
    return [int(x) for x in re.findall(r"\d+", spec)]


def parse_stream(text: str) -> dict:
    """/proc/asound/cardN/stream0 -> {"playback": {channels, rates, formats} | None, "capture": ... | None}.
    One block per altset; the capability is the union (max channels, all rates and formats)."""
    out: dict = {"playback": None, "capture": None}
    section = None
    for line in text.splitlines():
        s = line.strip()
        if s in ("Playback:", "Capture:"):
            section = s[:-1].lower()
            out[section] = {"channels": 0, "rates": set(), "formats": []}
            continue
        if section is None:
            continue
        cap = out[section]
        if s.startswith("Format:"):
            for f in s.split(":", 1)[1].split():
                if f not in cap["formats"]:
                    cap["formats"].append(f)
        elif s.startswith("Channels:"):
            try:
                cap["channels"] = max(cap["channels"], int(s.split(":", 1)[1]))
            except ValueError:
                pass
        elif s.startswith("Rates:"):
            cap["rates"].update(_expand_rates(s.split(":", 1)[1]))
    for sec in ("playback", "capture"):
        if out[sec] is not None:
            out[sec]["rates"] = sorted(out[sec]["rates"])
    return out


def _usb_device_dir(sys_sound: Path, index: int) -> Path | None:
    """The USB device directory of a card: /sys/class/sound/cardN/device is the USB interface, its parent the device."""
    dev = sys_sound / f"card{index}" / "device"
    try:
        d = dev.resolve(strict=True)
    except OSError:
        return None
    for _ in range(4):
        d = d.parent
        if (d / "idVendor").exists():
            return d
        if d == d.parent:
            break
    return None


def scan(proc: Path = PROC_ASOUND, sys_sound: Path = SYS_SOUND) -> list[Card]:
    """One snapshot of the sound cards (Loopback excluded)."""
    cards = []
    for index, cid, driver, short, long_ in parse_cards(_read(proc / "cards")):
        if driver.lower() == "loopback" or cid.lower().startswith("loopback"):
            continue
        usbid = _read(proc / f"card{index}" / "usbid")
        stream = parse_stream(_read(proc / f"card{index}" / "stream0"))
        pb, cap = stream["playback"], stream["capture"]
        kind = "usb" if usbid or driver == "USB-Audio" else "hdmi" if "hdmi" in driver.lower() or cid.lower().startswith(("vc4hdmi", "hdmi")) else "platform"
        name, ident, vid_pid, port = short, f"alsa:{cid}", None, None
        if kind == "usb":
            usb = _usb_device_dir(sys_sound, index)
            vid, pid = (usbid.split(":") + ["", ""])[:2] if usbid else ("", "")
            if usb is not None:
                vid = _read(usb / "idVendor") or vid
                pid = _read(usb / "idProduct") or pid
                serial = _read(usb / "serial")
                bus = _read(usb / "busnum")
                port = f"usb{bus}/{usb.name}" if bus else usb.name
                name = _read(usb / "product") or short
            else:
                serial = ""
            vid_pid = f"{vid.lower()}:{pid.lower()}" if vid and pid else None
            if vid_pid:
                ident = f"usb:{vid_pid}:{serial}" if serial else f"usb:{vid_pid}@{port or 'unknown'}"
        cards.append(Card(id=ident, card_id=cid, index=index, name=name, kind=kind,
                          channels=pb["channels"] if pb else 0, rates=tuple(pb["rates"]) if pb else (),
                          formats=tuple(pb["formats"]) if pb else (), capture=bool(cap), vid_pid=vid_pid, port=port))
    return cards


Change = Callable[[list[Card], list[Card], list[Card]], Awaitable[None]]


class DeviceWatcher:
    """Keeps `cards` (the current scan) and calls `on_change(cards, added, removed)` when it changes.
    `scan_fn` is injectable for tests; `uevents=False` skips the netlink socket."""

    def __init__(self, on_change: Change, *, proc: Path = PROC_ASOUND, sys_sound: Path = SYS_SOUND,
                 interval_s: float = SCAN_INTERVAL_S, uevents: bool = True):
        self.on_change = on_change
        self.proc, self.sys_sound, self.interval_s, self.uevents = Path(proc), Path(sys_sound), interval_s, uevents
        self.cards: list[Card] = []
        self.scanned = False
        self._kick = asyncio.Event()
        self._sock: socket.socket | None = None

    def scan_now(self) -> list[Card]:
        return scan(self.proc, self.sys_sound)

    async def rescan(self) -> bool:
        try:
            cards = await asyncio.to_thread(self.scan_now)
        except Exception:
            log.exception("device scan failed")
            return False
        first = not self.scanned
        self.scanned = True
        if cards == self.cards and not first:
            return False
        old = {c.id: c for c in self.cards}
        new = {c.id: c for c in cards}
        added = [c for i, c in new.items() if i not in old]
        removed = [c for i, c in old.items() if i not in new]
        self.cards = cards
        await self.on_change(cards, added, removed)
        return True

    # ---- netlink uevents: only a trigger for an early rescan
    def _open_uevents(self) -> None:
        if not self.uevents or not hasattr(socket, "AF_NETLINK"):
            return
        try:
            s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW | socket.SOCK_NONBLOCK, NETLINK_KOBJECT_UEVENT)
            s.bind((0, 1 << (UDEV_GROUP - 1)))
            asyncio.get_running_loop().add_reader(s.fileno(), self._on_uevent)
            self._sock = s
        except OSError as e:
            log.info("no uevent socket (%s); rescanning every %.0f s", e, self.interval_s)

    def _on_uevent(self) -> None:
        relevant = False
        try:
            while True:
                data = self._sock.recv(8192)
                if b"SUBSYSTEM=sound" in data or b"SUBSYSTEM=usb\0" in data or b"SUBSYSTEM=usb\x00" in data:
                    relevant = True
        except (BlockingIOError, OSError):
            pass
        if relevant:
            self._kick.set()

    async def run(self) -> None:
        self._open_uevents()
        try:
            await self.rescan()
            while True:
                try:
                    await asyncio.wait_for(self._kick.wait(), self.interval_s)
                    await asyncio.sleep(UEVENT_SETTLE_S)
                except asyncio.TimeoutError:
                    pass
                self._kick.clear()
                await self.rescan()
        finally:
            if self._sock is not None:
                try:
                    asyncio.get_running_loop().remove_reader(self._sock.fileno())
                except Exception:
                    pass
                self._sock.close()
                self._sock = None
