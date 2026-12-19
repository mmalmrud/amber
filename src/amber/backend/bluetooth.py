"""Bluetooth A2DP sink: pairing window, device list, connection state and AVRCP player over BlueZ D-Bus.

PipeWire (WirePlumber's bluez5 monitor) carries the audio; this module only deals with what BlueZ
owns: the adapter, devices, the pairing agent and the media player/transport objects. BlueZ keeps
the pairings itself (/var/lib/bluetooth): nothing is stored here, and "connected" is always derived
from BlueZ (at start and from its signals).

Layers:
  BluezBus          thin D-Bus interface (managed objects, properties, calls, signals, agent export).
                    DbusFastBus is the real one (dbus-fast, system bus); tests use a fake.
  BluetoothService  the logic. Public API (all quiet when BlueZ is absent):
                      await start() / await stop()
                      snapshot() -> dict          (see below)
                      await pair_start(seconds=None) -> until | None ; await pair_cancel()
                      until (property)            wall-clock epoch seconds the window closes, or None
                      devices() -> list[dict]     paired devices
                      await forget(addr) / connect(addr) / disconnect(addr) -> bool
                      await play() / pause() / next() / prev() -> bool   (AVRCP, active player)
                    on_change() is called (no arguments) whenever the snapshot changed.
  MockBluetooth     the same API without D-Bus, for --mock-hw.

snapshot() = {"available": bool,
              "pairing": {"active": bool, "until": float | None},
              "devices": [{"addr", "name", "paired", "connected", "trusted"}],
              "connected": bool,           # a paired device is connected
              "playing": bool,             # a MediaTransport1 is "active": audio is flowing
              "player": None | {"status", "title", "artist", "album", "duration_s", "position_s",
                                "updated_at"}}
position_s was valid at updated_at (epoch seconds); extrapolate while status == "playing". The service
re-anchors the position (advances it by the elapsed time while playing) on every PropertiesChanged of
the player, so updated_at never moves without position_s following; a new track (title/artist/album/
track number changed, not just a late duration) restarts at 0 unless the same signal carries Position.

Absolute volume (AVRCP): MediaTransport1.Volume (uint16, 0..127) exists only while the phone supports it.
  volume_supported / volume() / await set_volume(v) write it; on_volume(v) (assigned by the controller)
  is called for changes made on the phone, never for echoes of our own writes, for the phone's first
  report right after the transport appeared, or for repeated values.

This module deliberately does not use `from __future__ import annotations`: dbus-fast reads the
D-Bus signatures from the method annotations of the agent class.
"""
import asyncio
import json
import logging
import time
from typing import Any, Callable, Optional

log = logging.getLogger("amber.bluetooth")

BLUEZ = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
PLAYER = "org.bluez.MediaPlayer1"
TRANSPORT = "org.bluez.MediaTransport1"
AGENT_MANAGER = "org.bluez.AgentManager1"
AGENT_PATH = "/amber/agent"
AGENT_CAPABILITY = "DisplayYesNo"               # numeric comparison: the panel shows the passkey, the user confirms it matches the phone
CONFIRM_TIMEOUT_S = 30.0                        # no answer to a passkey prompt in this time: the pairing is refused
REJECTED = "org.bluez.Error.Rejected"

# A2DP source/sink, advanced audio distribution, AVRCP target/controller/remote control
AUDIO_UUIDS = frozenset(f"0000{n}-0000-1000-8000-00805f9b34fb"
                        for n in ("110a", "110b", "110c", "110d", "110e", "110f"))

BACKOFF_START_S = 2.0
BACKOFF_MAX_S = 60.0
CALL_TIMEOUT_S = 30.0
FIRST_ATTEMPT_TIMEOUT_S = 10.0
VOLUME_MAX = 127                                # AVRCP absolute volume range (MediaTransport1.Volume)
VOLUME_ECHO_S = 1.5                             # a Volume change equal to what we just wrote is its echo
VOLUME_SETTLE_S = 1.5                           # the phone's own first volume report after a transport appears is not a user action
STATUS_VERIFY_S = 2.5                           # after our Play/Pause: re-read Status once, in case the phone never signals
WINDOW_DEFAULT_S = 120


class AgentRejected(Exception):
    """Raised by the agent methods; becomes org.bluez.Error.Rejected on the bus."""


def unwrap(v: Any) -> Any:
    """dbus-fast Variants (recursively) to plain Python values."""
    if hasattr(v, "signature") and hasattr(v, "value"):
        return unwrap(v.value)
    if isinstance(v, dict):
        return {k: unwrap(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [unwrap(x) for x in v]
    return v


def addr_of(path: str, props: dict) -> str:
    a = props.get("Address")
    if a:
        return str(a).upper()
    tail = path.rsplit("/", 1)[-1]
    return tail[4:].replace("_", ":").upper() if tail.startswith("dev_") else tail


# ---------------------------------------------------------------- the bus

class BluezBus:
    """What BluetoothService needs from D-Bus. Values are plain Python (no Variants).

    Events passed to the handler registered with subscribe():
      ("added", path, {iface: props})              org.freedesktop.DBus.ObjectManager.InterfacesAdded
      ("removed", path, [iface, ...])              InterfacesRemoved
      ("changed", path, iface, {prop: value})      Properties.PropertiesChanged
      ("owner", new_owner)                         org.bluez changed owner ("" = bluetoothd is gone)
      ("disconnected",)                            the bus connection itself was lost
    """

    async def connect(self) -> None:
        """Connect (a no-op when already connected). Raises when the bus is unavailable."""
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError

    def subscribe(self, handler: Callable[..., None]) -> None:
        raise NotImplementedError

    async def get_managed_objects(self) -> dict:
        """{path: {iface: {prop: value}}} of org.bluez."""
        raise NotImplementedError

    async def get_property(self, path: str, iface: str, prop: str) -> Any:
        raise NotImplementedError

    async def set_property(self, path: str, iface: str, prop: str, value: Any, signature: str) -> None:
        raise NotImplementedError

    async def call(self, path: str, iface: str, method: str, signature: str = "", *args: Any) -> Any:
        """Call a method on org.bluez. Raises on a D-Bus error."""
        raise NotImplementedError

    async def export_agent(self, path: str, handler: Any) -> None:
        """Export org.bluez.Agent1 at path, delegating to handler.agent_* (see BluetoothService)."""
        raise NotImplementedError


class DbusFastBus(BluezBus):
    def __init__(self):
        self._bus = None
        self._handler: Optional[Callable[..., None]] = None
        self._owner: Optional[str] = None
        self._exported = False
        self._watch: Optional[asyncio.Task] = None

    def subscribe(self, handler):
        self._handler = handler

    async def connect(self):
        if self._bus is not None and self._bus.connected:
            return
        from dbus_fast import BusType
        from dbus_fast.aio import MessageBus
        await self.close()
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        self._bus, self._exported, self._owner = bus, False, None
        bus.add_message_handler(self._on_message)
        for rule in ("type='signal',sender='org.bluez'",
                     "type='signal',sender='org.freedesktop.DBus',interface='org.freedesktop.DBus',"
                     "member='NameOwnerChanged',arg0='org.bluez'"):
            await self._dbus_call("AddMatch", "s", rule)
        try:
            (self._owner,) = await self._dbus_call("GetNameOwner", "s", BLUEZ)
        except Exception:
            self._owner = None                      # bluetoothd not running (yet)
        self._watch = asyncio.ensure_future(self._watch_disconnect(bus))

    async def _watch_disconnect(self, bus):
        try:
            await bus.wait_for_disconnect()
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        if bus is self._bus and self._handler:
            self._handler("disconnected")

    async def close(self):
        watch, bus = self._watch, self._bus
        self._watch, self._bus, self._exported = None, None, False
        if watch:
            watch.cancel()
        if bus is not None:
            try:
                bus.disconnect()
            except Exception:
                pass

    async def _call_raw(self, destination, path, iface, member, signature="", body=()):
        from dbus_fast import DBusError, Message, MessageType
        if self._bus is None:
            raise ConnectionError("system bus not connected")
        reply = await asyncio.wait_for(self._bus.call(Message(
            destination=destination, path=path, interface=iface, member=member,
            signature=signature, body=list(body))), CALL_TIMEOUT_S)
        if reply.message_type == MessageType.ERROR:
            raise DBusError._from_message(reply)
        return reply.body

    async def _dbus_call(self, member, signature, *body):
        return await self._call_raw("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                    "org.freedesktop.DBus", member, signature, body)

    def _on_message(self, msg):
        from dbus_fast import MessageType
        if msg.message_type != MessageType.SIGNAL or not self._handler:
            return None
        try:
            if msg.interface == "org.freedesktop.DBus" and msg.member == "NameOwnerChanged":
                if msg.body[0] == BLUEZ:
                    self._owner = msg.body[2] or None
                    self._handler("owner", msg.body[2])
                return None
            if self._owner is None or msg.sender != self._owner:
                return None                                 # only what bluetoothd itself says
            if msg.member == "InterfacesAdded":
                self._handler("added", msg.body[0], unwrap(msg.body[1]))
            elif msg.member == "InterfacesRemoved":
                self._handler("removed", msg.body[0], list(msg.body[1]))
            elif msg.member == "PropertiesChanged" and msg.body[0].startswith("org.bluez."):
                self._handler("changed", msg.path, msg.body[0], unwrap(msg.body[1]))
        except Exception:
            log.exception("bluetooth signal handler failed")
        return None

    async def get_managed_objects(self):
        (objs,) = await self._call_raw(BLUEZ, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")
        return unwrap(objs)

    async def get_property(self, path, iface, prop):
        (v,) = await self._call_raw(BLUEZ, path, "org.freedesktop.DBus.Properties", "Get", "ss", [iface, prop])
        return unwrap(v)

    async def set_property(self, path, iface, prop, value, signature):
        from dbus_fast import Variant
        await self._call_raw(BLUEZ, path, "org.freedesktop.DBus.Properties", "Set", "ssv",
                             [iface, prop, Variant(signature, value)])

    async def call(self, path, iface, method, signature="", *args):
        body = await self._call_raw(BLUEZ, path, iface, method, signature, args)
        return unwrap(body[0]) if body else None

    async def export_agent(self, path, handler):
        if self._exported:
            return
        from dbus_fast import DBusError
        from dbus_fast.service import ServiceInterface, method

        def guard(coro_fn):
            async def run(*a):
                try:
                    return await coro_fn(*a)
                except AgentRejected as e:
                    raise DBusError(REJECTED, str(e) or "Rejected")
            return run

        class Agent(ServiceInterface):
            def __init__(self):
                super().__init__("org.bluez.Agent1")

            @method()
            async def Release(self):
                await handler.agent_release()

            @method()
            async def RequestPinCode(self, device: "o") -> "s":  # noqa: F821
                return await guard(handler.agent_request_pin_code)(device)

            @method()
            async def DisplayPinCode(self, device: "o", pincode: "s"):  # noqa: F821
                await guard(handler.agent_display_pin_code)(device, pincode)

            @method()
            async def RequestPasskey(self, device: "o") -> "u":  # noqa: F821
                return await guard(handler.agent_request_passkey)(device)

            @method()
            async def DisplayPasskey(self, device: "o", passkey: "u", entered: "q"):  # noqa: F821
                await guard(handler.agent_display_passkey)(device, passkey, entered)

            @method()
            async def RequestConfirmation(self, device: "o", passkey: "u"):  # noqa: F821
                await guard(handler.agent_request_confirmation)(device, passkey)

            @method()
            async def RequestAuthorization(self, device: "o"):  # noqa: F821
                await guard(handler.agent_request_authorization)(device)

            @method()
            async def AuthorizeService(self, device: "o", uuid: "s"):  # noqa: F821
                await guard(handler.agent_authorize_service)(device, uuid)

            @method()
            async def Cancel(self):
                await handler.agent_cancel()

        self._bus.export(path, Agent())
        self._exported = True


# ---------------------------------------------------------------- the service

class BluetoothService:
    def __init__(self, bus: BluezBus, cfg, on_change: Optional[Callable[[], None]] = None, *,
                 clock: Callable[[], float] = time.time,
                 backoff_start: float = BACKOFF_START_S, backoff_max: float = BACKOFF_MAX_S):
        """cfg: the settings dict (or a callable returning it); only cfg["bluetooth"] is read, at
        the time it is needed, so pair_window_s changes apply to the next window."""
        self._bus, self._cfg, self._on_change, self._clock = bus, cfg, on_change, clock
        self.backoff_start, self.backoff_max = backoff_start, backoff_max
        self._adapter: Optional[str] = None
        self._dev: dict[str, dict] = {}                 # path -> Device1 properties
        self._players: dict[str, dict] = {}             # path -> player state (see _player_state)
        self._transports: dict[str, str] = {}           # path -> State
        self._tvol: dict[str, int] = {}                 # path -> last known Volume (only transports that have one)
        self._tadded: dict[str, float] = {}             # path -> when the transport appeared (settle window)
        self._vol_written: dict[str, tuple[int, float]] = {}   # path -> (value, time) of our last Volume write
        self._verify: dict[str, asyncio.Task] = {}      # player path -> pending Status re-read after Play/Pause
        self.on_volume: Optional[Callable[[int], None]] = None
        self.verify_s = STATUS_VERIFY_S
        self._available = False
        self._agent_registered = False
        self._until: Optional[float] = None             # wall-clock end of the pairing window
        self._pair_timer: Optional[asyncio.Task] = None
        self._pairing_devs: set[str] = set()            # devices that asked for pairing in the window
        self.confirm_timeout_s = CONFIRM_TIMEOUT_S
        self._confirm: Optional[dict] = None            # the passkey prompt being shown: {device, addr, name, passkey, until, fut}
        self._run_task: Optional[asyncio.Task] = None
        self._first: Optional[asyncio.Future] = None
        self._lost = asyncio.Event()
        self._wake = asyncio.Event()
        self._tasks: set[asyncio.Task] = set()
        self._last_key: Optional[str] = None
        self._warned = False
        bus.subscribe(self._on_event)

    # ---- settings
    def _settings(self) -> dict:
        cfg = self._cfg() if callable(self._cfg) else self._cfg
        return (cfg or {}).get("bluetooth", {})

    # ---- lifecycle
    async def start(self) -> None:
        """Start the background loop and wait (briefly) for the first connection attempt."""
        if self._run_task:
            return
        self._first = asyncio.get_running_loop().create_future()
        self._run_task = asyncio.ensure_future(self._run())
        try:
            await asyncio.wait_for(asyncio.shield(self._first), FIRST_ATTEMPT_TIMEOUT_S)
        except asyncio.TimeoutError:
            pass

    async def stop(self) -> None:
        task, self._run_task = self._run_task, None
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self._available:
            await self._close_window()
            try:
                await self._bus.call("/org/bluez", AGENT_MANAGER, "UnregisterAgent", "o", AGENT_PATH)
            except Exception:
                pass
        self._available = False
        self._agent_registered = False
        self._cancel_verify()
        await self._drain()
        try:
            await self._bus.close()
        except Exception:
            pass

    async def _run(self) -> None:
        delay = self.backoff_start
        while True:
            self._lost.clear()
            self._wake.clear()
            try:
                await self._bus.connect()
                await self._setup()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._go_unavailable(e)
                self._settle_first()
                try:
                    await asyncio.wait_for(self._wake.wait(), delay)
                except asyncio.TimeoutError:
                    pass
                delay = min(delay * 2, self.backoff_max)
                continue
            delay = self.backoff_start
            self._warned = False
            self._settle_first()
            await self._lost.wait()
            self._go_unavailable("bluetoothd went away or the bus was lost")

    def _settle_first(self) -> None:
        if self._first and not self._first.done():
            self._first.set_result(None)

    def _go_unavailable(self, why) -> None:
        was = self._available
        if not self._warned or was:
            (log.info if not was and not self._warned else log.warning)("bluetooth unavailable: %s", why)
            self._warned = True
        else:
            log.debug("bluetooth still unavailable: %s", why)
        self._available = False
        self._agent_registered = False
        self._adapter = None
        self._dev.clear()
        self._players.clear()
        self._clear_transports()
        self._cancel_verify()
        self._cancel_timer()
        self._until = None
        self._pairing_devs.clear()
        self._notify()

    async def _setup(self) -> None:
        objs = await self._bus.get_managed_objects()
        adapter = next((p for p, i in sorted(objs.items()) if ADAPTER in i), None)
        if adapter is None:
            raise RuntimeError("no bluetooth adapter")
        self._dev.clear()
        self._players.clear()
        self._clear_transports()
        for path, ifaces in objs.items():
            self._take(path, ifaces)
        self._adapter = adapter
        name = str(self._settings().get("device_name") or "Amber")
        await self._bus.set_property(adapter, ADAPTER, "Powered", True, "b")
        await self.apply_settings()
        await self._bus.export_agent(AGENT_PATH, self)
        try:
            await self._bus.call("/org/bluez", AGENT_MANAGER, "RegisterAgent", "os", AGENT_PATH, AGENT_CAPABILITY)
        except Exception as e:
            if REJECTED not in str(e) and "AlreadyExists" not in str(e):
                raise
        await self._bus.call("/org/bluez", AGENT_MANAGER, "RequestDefaultAgent", "o", AGENT_PATH)
        # Closed unless a window is open. Last, because on the real BlueZ registering an agent leaves
        # the adapter Pairable (seen on bluez 5.82) and a window may be left over from an earlier run.
        for prop in ("Discoverable", "Pairable"):
            await self._bus.set_property(adapter, ADAPTER, prop, False, "b")
        self._agent_registered = True
        self._available = True
        log.info("bluetooth ready as %r (%d paired device(s))", name, len(self.devices()))
        self._notify()

    async def apply_settings(self) -> None:
        """Set the adapter alias from bluetooth.device_name (also called at start)."""
        if not self._adapter:
            return
        name = str(self._settings().get("device_name") or "Amber")
        try:
            await self._bus.set_property(self._adapter, ADAPTER, "Alias", name, "s")
        except Exception as e:
            log.warning("could not set the bluetooth name: %s", e)

    # ---- bookkeeping of BlueZ objects
    def _clear_transports(self) -> None:
        for d in (self._transports, self._tvol, self._tadded, self._vol_written):
            d.clear()

    def _cancel_verify(self) -> None:
        for t in self._verify.values():
            t.cancel()
        self._verify.clear()

    def _take(self, path: str, ifaces: dict) -> None:
        if DEVICE in ifaces:
            self._dev.setdefault(path, {}).update(ifaces[DEVICE])
        if PLAYER in ifaces:
            self._player_update(path, ifaces[PLAYER], fresh=True)
        if TRANSPORT in ifaces:
            props = ifaces[TRANSPORT]
            self._transports[path] = str(props.get("State", "idle"))
            self._tadded[path] = self._clock()
            self._vol_written.pop(path, None)
            if props.get("Volume") is not None:
                self._tvol[path] = int(props["Volume"])
            else:
                self._tvol.pop(path, None)

    @staticmethod
    def _track_id(t: dict) -> tuple:
        return (t.get("Title") or None, t.get("Artist") or None, t.get("Album") or None, t.get("TrackNumber"))

    def _player_update(self, path: str, props: dict, fresh: bool = False) -> None:
        """Merge MediaPlayer1 properties. Position is an anchor (position_s at updated_at): before anything else it is
        advanced to now while the old status was "playing", so that every re-anchor keeps the same trajectory."""
        now = self._clock()
        st = self._players.get(path)
        if st is None or fresh:
            st = self._players[path] = {"status": "stopped", "title": None, "artist": None, "album": None,
                                        "duration_s": None, "position_s": 0.0, "updated_at": now, "_track": None}
        elif st["status"] == "playing":
            st["position_s"] += max(0.0, now - st["updated_at"])
        if "Status" in props:
            st["status"] = str(props["Status"])
        if "Track" in props:
            t = props["Track"] or {}
            ident = self._track_id(t)
            st["title"], st["artist"], st["album"] = (t.get("Title") or None, t.get("Artist") or None,
                                                      t.get("Album") or None)
            d = t.get("Duration")
            st["duration_s"] = d / 1000.0 if d else None
            if ident != st.get("_track") and "Position" not in props:
                st["position_s"] = 0.0                  # a new track starts at 0; a late duration does not
            st["_track"] = ident
        if "Position" in props:
            st["position_s"] = props["Position"] / 1000.0
        if st["duration_s"]:
            st["position_s"] = min(st["position_s"], st["duration_s"])
        st["updated_at"] = now

    def _on_event(self, kind: str, *a) -> None:
        try:
            self._handle(kind, *a)
        except Exception:
            log.exception("bluetooth event %s failed", kind)

    def _handle(self, kind: str, *a) -> None:
        if kind == "owner":
            self._lost.set()
            self._wake.set()
            return
        if kind == "disconnected":
            self._lost.set()
            self._wake.set()
            return
        if kind == "added":
            path, ifaces = a
            self._take(path, ifaces)
        elif kind == "removed":
            path, ifaces = a
            if DEVICE in ifaces:
                self._dev.pop(path, None)
                self._pairing_devs.discard(path)
            if PLAYER in ifaces:
                self._players.pop(path, None)
                t = self._verify.pop(path, None)
                if t:
                    t.cancel()
            if TRANSPORT in ifaces:
                for d in (self._transports, self._tvol, self._tadded, self._vol_written):
                    d.pop(path, None)
            if ADAPTER in ifaces and path == self._adapter:
                self._lost.set()                        # adapter unplugged: set up again when it is back
        elif kind == "changed":
            path, iface, props = a
            if iface == DEVICE:
                known = path in self._dev
                self._dev.setdefault(path, {}).update(props)
                if props.get("Paired") is True and self._until is not None and known:
                    self._spawn(self._paired(path))
            elif iface == PLAYER:
                self._player_update(path, props)
            elif iface == TRANSPORT:
                if "State" in props:
                    self._transports[path] = str(props["State"])
                if props.get("Volume") is not None:
                    self._transport_volume(path, int(props["Volume"]))
        self._notify()

    def _spawn(self, coro) -> None:
        t = asyncio.ensure_future(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def _drain(self) -> None:
        """Wait for background work started by events (tests; stop())."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    wait_idle = _drain

    # ---- snapshot
    @property
    def until(self) -> Optional[float]:
        return self._until

    def devices(self) -> list[dict]:
        out = []
        for path, p in self._dev.items():
            if not p.get("Paired"):
                continue
            out.append({"addr": addr_of(path, p), "name": str(p.get("Alias") or p.get("Name") or addr_of(path, p)),
                        "paired": True, "connected": bool(p.get("Connected")), "trusted": bool(p.get("Trusted"))})
        return sorted(out, key=lambda d: (d["name"].lower(), d["addr"]))

    def _active_player(self) -> Optional[tuple[str, dict]]:
        """The player to show and control: a playing one, else one of a connected device, else the most recently
        updated (a phone that reconnects gets a new player path)."""
        def rank(item):
            path, st = item
            dev = self._dev.get(path.rsplit("/", 1)[0], {})
            return (st["status"] == "playing", bool(dev.get("Connected")), st["updated_at"], path)
        return max(self._players.items(), key=rank, default=None)

    @staticmethod
    def _public(st: dict) -> dict:
        return {k: v for k, v in st.items() if not k.startswith("_") and k not in ("fut", "device")}

    def snapshot(self) -> dict:
        devs = self.devices()
        ap = self._active_player()
        return {"available": self._available,
                "pairing": {"active": self._until is not None, "until": self._until},
                "confirm": self._public(self._confirm) if self._confirm else None,
                "devices": devs,
                "connected": any(d["connected"] for d in devs),
                "playing": any(s == "active" for s in self._transports.values()),
                "player": self._public(ap[1]) if ap else None}

    def _notify(self) -> None:
        snap = self.snapshot()
        p = snap["player"]
        if p:
            # while playing the anchor moves with the clock: what identifies the trajectory is the start time
            ua = p.pop("updated_at")
            p["position_s"] = round(p["position_s"] - (ua if p["status"] == "playing" else 0.0), 1)
        key = json.dumps([snap, self.volume_transport()], sort_keys=True)
        if key == self._last_key:
            return
        self._last_key = key
        if self._on_change:
            try:
                self._on_change()
            except Exception:
                log.exception("bluetooth on_change failed")

    # ---- absolute volume (MediaTransport1.Volume, 0..127)
    def volume_transport(self) -> Optional[str]:
        """The transport whose Volume we drive: the active one, else any that has a Volume."""
        if not self._available:
            return None
        paths = sorted(self._tvol)
        return next((p for p in paths if self._transports.get(p) == "active"), paths[0] if paths else None)

    @property
    def volume_supported(self) -> bool:
        return self.volume_transport() is not None

    def volume(self) -> Optional[int]:
        p = self.volume_transport()
        return self._tvol.get(p) if p else None

    def _transport_volume(self, path: str, v: int) -> None:
        """PropertiesChanged Volume. Forward only what the phone did: not repeats, not the echo of our own write,
        not the phone's first report right after the transport appeared."""
        now = self._clock()
        old = self._tvol.get(path)
        self._tvol[path] = v
        written = self._vol_written.get(path)
        if v == old or (written and written[0] == v and now - written[1] < VOLUME_ECHO_S):
            return
        if now - self._tadded.get(path, -1e9) < VOLUME_SETTLE_S:
            return
        if self.on_volume and path == self.volume_transport():
            try:
                self.on_volume(v)
            except Exception:
                log.exception("bluetooth on_volume failed")

    async def set_volume(self, v: int) -> bool:
        """Tell the phone its volume (0..127). False when there is no volume-capable transport or BlueZ refuses."""
        path = self.volume_transport()
        if path is None:
            return False
        v = max(0, min(VOLUME_MAX, int(v)))
        if self._tvol.get(path) == v:
            return True
        self._vol_written[path] = (v, self._clock())
        try:
            await self._bus.set_property(path, TRANSPORT, "Volume", v, "q")
        except Exception as e:
            self._vol_written.pop(path, None)
            log.warning("bluetooth volume write failed: %s", e)
            return False
        self._tvol[path] = v
        return True

    # ---- pairing window
    async def pair_start(self, seconds: Optional[float] = None) -> Optional[float]:
        """Open the pairing window (discoverable + pairable) for `seconds` (default
        bluetooth.pair_window_s). Returns `until`, or None when Bluetooth is unavailable."""
        if not self._available or not self._adapter:
            return None
        if seconds is None:
            seconds = self._settings().get("pair_window_s", WINDOW_DEFAULT_S)
        seconds = max(0.01, float(seconds))
        try:
            for prop in ("Pairable", "Discoverable"):
                await self._bus.set_property(self._adapter, ADAPTER, prop, True, "b")
            for prop in ("PairableTimeout", "DiscoverableTimeout"):   # our own timer decides
                await self._bus.set_property(self._adapter, ADAPTER, prop, 0, "u")
        except Exception as e:
            log.warning("could not open the pairing window: %s", e)
            await self._close_window()
            return None
        self._cancel_timer()
        self._until = self._clock() + seconds
        self._pair_timer = asyncio.ensure_future(self._expire(seconds))
        self._notify()
        return self._until

    async def _expire(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
        self._pair_timer = None
        await self._close_window()

    def _cancel_timer(self) -> None:
        t, self._pair_timer = self._pair_timer, None
        if t and t is not asyncio.current_task():
            t.cancel()

    async def pair_cancel(self) -> None:
        await self._close_window()

    async def _close_window(self) -> None:
        self._cancel_timer()
        was = self._until is not None
        self._until = None
        self._pairing_devs.clear()
        self._drop_confirm("window closed")
        if self._adapter:
            for prop in ("Discoverable", "Pairable"):
                try:
                    await self._bus.set_property(self._adapter, ADAPTER, prop, False, "b")
                except Exception as e:
                    log.debug("closing pairing window (%s): %s", prop, e)
        if was:
            self._notify()

    async def _paired(self, path: str) -> None:
        """First successful pairing in the window: trust the device, close the window."""
        log.info("paired %s", addr_of(path, self._dev.get(path, {})))
        try:
            await self._bus.set_property(path, DEVICE, "Trusted", True, "b")
            self._dev.setdefault(path, {})["Trusted"] = True
        except Exception as e:
            log.warning("could not trust the paired device: %s", e)
        await self._close_window()
        self._notify()

    # ---- device actions
    def _path_of(self, addr: str) -> Optional[str]:
        a = str(addr).upper()
        return next((p for p, d in self._dev.items() if addr_of(p, d) == a and d.get("Paired")), None)

    async def _device_call(self, addr: str, method: str) -> bool:
        path = self._path_of(addr)
        if not self._available or path is None:
            return False
        try:
            await self._bus.call(path, DEVICE, method)
            return True
        except Exception as e:
            log.warning("bluetooth %s %s failed: %s", method, addr, e)
            return False

    async def connect(self, addr: str) -> bool:
        return await self._device_call(addr, "Connect")

    async def disconnect(self, addr: str) -> bool:
        return await self._device_call(addr, "Disconnect")

    async def forget(self, addr: str) -> bool:
        path = self._path_of(addr)
        if not self._available or path is None or not self._adapter:
            return False
        try:
            await self._bus.call(self._adapter, ADAPTER, "RemoveDevice", "o", path)
        except Exception as e:
            log.warning("bluetooth forget %s failed: %s", addr, e)
            return False
        self._dev.pop(path, None)
        self._notify()
        return True

    # ---- AVRCP
    async def _player_call(self, method: str) -> bool:
        ap = self._active_player()
        if not self._available or ap is None:
            return False
        path = ap[0]
        try:
            await self._bus.call(path, PLAYER, method)
        except Exception as e:
            log.warning("bluetooth player %s failed: %s", method, e)
            return False
        want = {"Play": "playing", "Pause": "paused"}.get(method)
        if want:
            if path in self._players and self._players[path]["status"] != want:
                self._player_update(path, {"Status": want})        # the phone accepted: show it now, BlueZ confirms
                self._notify()
            old = self._verify.pop(path, None)
            if old:
                old.cancel()
            self._verify[path] = asyncio.ensure_future(self._verify_status(path, want))
        return True

    async def _verify_status(self, path: str, want: str) -> None:
        """A phone may accept Play/Pause and never signal: look at the real Status once, a little later."""
        try:
            await asyncio.sleep(self.verify_s)
            real = await self._bus.get_property(path, PLAYER, "Status")
        except asyncio.CancelledError:
            raise
        except Exception:
            return
        finally:
            if self._verify.get(path) is asyncio.current_task():
                self._verify.pop(path, None)
        st = self._players.get(path)
        if real and st is not None and str(real) != st["status"]:
            self._player_update(path, {"Status": str(real)})
            self._notify()

    async def play(self) -> bool:
        return await self._player_call("Play")

    async def pause(self) -> bool:
        return await self._player_call("Pause")

    async def next(self) -> bool:
        return await self._player_call("Next")

    async def prev(self) -> bool:
        return await self._player_call("Previous")

    # ---- Agent1 (called by bluetoothd through the exported object)
    async def agent_release(self) -> None:
        self._agent_registered = False
        log.info("bluetooth agent released by bluetoothd")

    async def agent_cancel(self) -> None:
        log.debug("bluetooth pairing cancelled by the remote or bluetoothd")
        self._drop_confirm("cancelled by the phone")

    def _window_open(self) -> bool:
        return self._until is not None

    async def agent_request_confirmation(self, device: str, passkey: int) -> None:
        """Numeric comparison: show the 6-digit passkey on the panel and wait for CONFIRM / REJECT (bt.pair_confirm).
        Reject, timeout, the window closing or a new request for another device refuse the pairing."""
        if not self._window_open():
            raise AgentRejected("pairing window closed")
        self._pairing_devs.add(device)
        self._drop_confirm("replaced")
        props = self._dev.get(device, {})
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._confirm = {"device": device, "addr": addr_of(device, props),
                         "name": str(props.get("Alias") or props.get("Name") or addr_of(device, props)),
                         "passkey": f"{int(passkey):06d}", "until": self._clock() + self.confirm_timeout_s, "fut": fut}
        log.info("pairing passkey requested by %s", self._confirm["addr"])
        self._notify()
        try:
            ok = await asyncio.wait_for(asyncio.shield(fut), self.confirm_timeout_s)
        except asyncio.TimeoutError:
            ok = False
            log.info("pairing passkey not answered: refused")
        except asyncio.CancelledError:
            ok = False
            raise
        finally:
            if self._confirm is not None and self._confirm["fut"] is fut:
                self._confirm = None
            if not fut.done():
                fut.cancel()
            self._notify()
        if not ok:
            self._pairing_devs.discard(device)
            raise AgentRejected("passkey not confirmed")

    def _drop_confirm(self, why: str) -> None:
        """Resolve the pending prompt as refused (its agent call raises Rejected)."""
        c = self._confirm
        if c and not c["fut"].done():
            log.info("pairing passkey prompt dropped: %s", why)
            c["fut"].set_result(False)

    def pair_confirm(self, accept: bool) -> bool:
        """The user's answer to the passkey prompt. False when there is none (already timed out or cancelled)."""
        c = self._confirm
        if not c or c["fut"].done():
            return False
        c["fut"].set_result(bool(accept))
        return True

    async def agent_request_authorization(self, device: str) -> None:
        if not self._window_open():
            raise AgentRejected("pairing window closed")
        self._pairing_devs.add(device)

    async def agent_authorize_service(self, device: str, uuid: str) -> None:
        if str(uuid).lower() not in AUDIO_UUIDS:
            raise AgentRejected("service not allowed")
        trusted = bool(self._dev.get(device, {}).get("Trusted"))
        if not trusted and device not in self._pairing_devs:
            try:
                trusted = bool(await self._bus.get_property(device, DEVICE, "Trusted"))
            except Exception:
                trusted = False
        if not (trusted or device in self._pairing_devs):
            raise AgentRejected("device not trusted")

    async def agent_request_pin_code(self, device: str) -> str:
        raise AgentRejected("PIN pairing not supported")

    async def agent_display_pin_code(self, device: str, pincode: str) -> None:
        raise AgentRejected("PIN pairing not supported")

    async def agent_request_passkey(self, device: str) -> int:
        raise AgentRejected("passkey pairing not supported")

    async def agent_display_passkey(self, device: str, passkey: int, entered: int) -> None:
        raise AgentRejected("passkey pairing not supported")


# ---------------------------------------------------------------- mock (--mock-hw)

class MockBluetooth:
    """BluetoothService's public API without D-Bus: one fake paired phone that can be played with
    through simulate_*(). Windows close by themselves like the real thing."""

    def __init__(self, on_change: Optional[Callable[[], None]] = None, cfg=None, clock=time.time):
        self._on_change, self._cfg, self._clock = on_change, cfg, clock
        self._until: Optional[float] = None
        self._timer: Optional[asyncio.Task] = None
        self._devs = {"AA:BB:CC:00:11:22": {"name": "Mock Phone", "connected": False, "trusted": True}}
        self._confirm: Optional[dict] = None            # the passkey prompt of simulate_pair(confirm=True)
        self._playing = False
        self._status = "stopped"
        self._pos, self._t0 = 0.0, clock()
        self.on_volume: Optional[Callable[[int], None]] = None
        self._vol = 64                                  # the fake phone's volume (0..127)
        self.volume_writes: list[int] = []

    until = property(lambda self: self._until)

    @property
    def volume_supported(self) -> bool:
        return any(d["connected"] for d in self._devs.values())

    def volume(self):
        return self._vol if self.volume_supported else None

    def volume_transport(self):
        return "/mock/fd0" if self.volume_supported else None

    async def set_volume(self, v):
        if not self.volume_supported:
            return False
        self._vol = max(0, min(VOLUME_MAX, int(v)))
        self.volume_writes.append(self._vol)
        return True

    def simulate_phone_volume(self, v):
        """The user moves the slider on the phone."""
        self._vol = int(v)
        if self.on_volume:
            self.on_volume(self._vol)

    def _fire(self):
        if self._on_change:
            self._on_change()

    async def start(self):
        pass

    async def stop(self):
        await self.pair_cancel()

    def devices(self):
        return [{"addr": a, "name": d["name"], "paired": True, "connected": d["connected"],
                 "trusted": d["trusted"]} for a, d in sorted(self._devs.items())]

    def snapshot(self):
        devs = self.devices()
        connected = any(d["connected"] for d in devs)
        player = None
        if connected:
            pos = self._pos + (self._clock() - self._t0 if self._status == "playing" else 0.0)
            player = {"status": self._status, "title": "Mock Stream", "artist": "Mock Phone",
                      "album": "Bluetooth", "duration_s": 240.0, "position_s": pos, "updated_at": self._clock()}
        return {"available": True, "pairing": {"active": self._until is not None, "until": self._until},
                "confirm": dict(self._confirm) if self._confirm else None,
                "devices": devs, "connected": connected, "playing": connected and self._playing,
                "player": player}

    async def pair_start(self, seconds=None):
        if seconds is None:
            cfg = (self._cfg() if callable(self._cfg) else self._cfg) or {}
            seconds = cfg.get("bluetooth", {}).get("pair_window_s", WINDOW_DEFAULT_S)
        await self.pair_cancel()
        self._until = self._clock() + seconds
        self._timer = asyncio.ensure_future(self._expire(seconds))
        self._fire()
        return self._until

    async def _expire(self, seconds):
        await asyncio.sleep(seconds)
        self._timer = None
        await self.pair_cancel()

    def pair_confirm(self, accept):
        c, self._confirm = self._confirm, None
        if not c:
            return False
        if accept:
            self._devs[c["addr"]] = {"name": c["name"], "connected": True, "trusted": True}
            self._until = None
        self._fire()
        return True

    async def pair_cancel(self):
        t, self._timer = self._timer, None
        if t and t is not asyncio.current_task():
            t.cancel()
        self._confirm = None
        if self._until is not None:
            self._until = None
            self._fire()

    async def forget(self, addr):
        ok = self._devs.pop(str(addr).upper(), None) is not None
        if ok:
            self._fire()
        return ok

    async def connect(self, addr):
        d = self._devs.get(str(addr).upper())
        if d:
            d["connected"] = True
            self._fire()
        return d is not None

    async def disconnect(self, addr):
        d = self._devs.get(str(addr).upper())
        if d:
            d["connected"] = False
            self._playing, self._status = False, "stopped"
            self._fire()
        return d is not None

    def _set_status(self, status):
        self._pos = self.snapshot()["player"]["position_s"] if self._status == "playing" else self._pos
        self._t0, self._status, self._playing = self._clock(), status, status == "playing"
        self._fire()

    async def play(self):
        if not self.snapshot()["connected"]:
            return False
        self._set_status("playing")
        return True

    async def pause(self):
        if not self.snapshot()["connected"]:
            return False
        self._set_status("paused")
        return True

    async def next(self):
        self._pos, self._t0 = 0.0, self._clock()
        self._fire()
        return self.snapshot()["connected"]

    prev = next

    # dev helpers
    def simulate_pair(self, addr="DD:EE:FF:33:44:55", name="Mock Visitor", confirm=False):
        if self._until is not None and confirm:         # numeric comparison: the passkey waits for pair_confirm()
            self._confirm = {"addr": addr, "name": name, "passkey": "123456", "until": self._clock() + CONFIRM_TIMEOUT_S}
            self._fire()
        elif self._until is not None:
            self._devs[addr] = {"name": name, "connected": True, "trusted": True}
            self._until = None
            t, self._timer = self._timer, None
            if t:
                t.cancel()
            self._fire()
