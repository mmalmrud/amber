"""Wi-Fi and Ethernet through NetworkManager's `nmcli` (docs/ARCHITECTURE.md, "Network").

Layers:
  NmcliBackend     the real thing: terse `nmcli -t` output through an injectable `_run(*args, timeout=)` -> (rc, output).
  MockNetworkBackend  the same interface in memory (tests, --mock-hw).
  NetworkService   caches the state snapshot, serialises the commands, refreshes after each of them and on a poll.

Backend interface (all async, errors are NetworkError with a short UPPERCASE message for the display):
  available() -> bool      NetworkManager is running (nmcli exists and answers)
  status() -> dict         {"available", "wifi": {...iface fields, "enabled", "ssid", "signal"}, "ethernet": {...iface fields, "connected"},
                            "known": [ssid, ...]}; iface fields = present, state, connection, method (dhcp|static|None), ip, prefix,
                            gateway, dns [..], mac
  scan(rescan) -> list     [{"ssid", "signal", "security", "known", "active"}], strongest first, one entry per SSID
  connect(ssid, psk=None) / connect_device(iface) / forget(ssid) / disconnect(iface) / set_wifi(on)
  ipconfig(iface, method, address, prefix, gateway, dns)   DHCP or static IPv4 on the active connection of the interface

A saved Wi-Fi profile is matched to a network by its connection NAME (nmcli names the profiles it creates after the SSID); only
profiles of the Wi-Fi type are ever looked up, activated, modified or deleted (by UUID), never an Ethernet or VPN profile of the same name.
A Wi-Fi password goes to nmcli as an argument (`device wifi connect ... password`, `connection modify ... wifi-sec.psk`), visible in `ps`
for the seconds the command runs: single-user appliance.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
from typing import Any, Awaitable, Callable, Optional

log = logging.getLogger("amber.network")

POLL_S = 12.0
RUN_TIMEOUT_S = 10.0
SCAN_TIMEOUT_S = 6.0          # a rescan that takes longer falls back to the list NetworkManager already has
CONNECT_WAIT_S = 30           # nmcli -w (per attempt)
CONNECT_TRIES = 2             # attempts when the wait runs out; the shell waits CONNECT_TRIES * (CONNECT_WAIT_S + 10) s
WIFI_TYPES = ("802-11-wireless", "wifi")


class NetworkError(Exception):
    """A command failed; str(e) is shown on the display."""


def split_terse(line: str) -> list[str]:
    """Split one `nmcli -t` line on unescaped colons; `\\:` and `\\\\` are unescaped."""
    out, cur, i = [], [], 0
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur.append(line[i + 1])
            i += 2
            continue
        if c == ":":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


def explain(out: str) -> str:
    """nmcli's failure text as a short display message."""
    low = out.lower()
    if "secrets were required" in low or "password" in low or "802.1x" in low or "(7)" in low:
        return "WRONG PASSWORD"
    if "no network with ssid" in low or "not found" in low:
        return "NETWORK NOT FOUND"
    if "timeout" in low or "timed out" in low:
        return "TIMED OUT"
    if "not authorized" in low or "not authorised" in low:
        return "NOT ALLOWED"
    line = next((ln.strip() for ln in out.splitlines() if ln.strip()), "FAILED")
    return (line[7:] if line.startswith("Error: ") else line).upper()[:50]


def iface_state() -> dict:
    return {"present": False, "state": "unavailable", "connection": None, "method": None, "ip": None, "prefix": None,
            "gateway": None, "dns": [], "mac": None}


def empty_state(available: bool = False) -> dict:
    return {"available": available, "wifi": {**iface_state(), "enabled": False, "ssid": None, "signal": None},
            "ethernet": {**iface_state(), "connected": False}, "known": []}


def _ip4(v: Any, what: str) -> ipaddress.IPv4Address:
    try:
        if isinstance(v, str) and v.count(".") == 3:
            return ipaddress.IPv4Address(v)
    except ValueError:
        pass
    raise NetworkError(f"BAD {what}")


def validate_ipconfig(method: Any, address: Any = None, prefix: Any = None, gateway: Any = None, dns: Any = None) -> dict:
    """Check the arguments of net.ipconfig; returns {method, address, prefix, gateway, dns} (static) or {method} (dhcp)."""
    if method == "dhcp":
        return {"method": "dhcp"}
    if method != "static":
        raise NetworkError("METHOD MUST BE DHCP OR STATIC")
    addr = _ip4(address, "ADDRESS")
    if addr.is_unspecified or addr.is_loopback or addr.is_multicast or addr.is_link_local or addr == ipaddress.IPv4Address("255.255.255.255"):
        raise NetworkError("BAD ADDRESS")
    if isinstance(prefix, bool) or not isinstance(prefix, int) or not 1 <= prefix <= 30:
        raise NetworkError("PREFIX MUST BE 1-30")
    net = ipaddress.ip_interface(f"{addr}/{prefix}").network
    if addr in (net.network_address, net.broadcast_address):
        raise NetworkError("BAD ADDRESS FOR THIS PREFIX")
    gw = None
    if gateway not in (None, ""):
        g = _ip4(gateway, "GATEWAY")
        if g not in net or g == addr or g in (net.network_address, net.broadcast_address):
            raise NetworkError("GATEWAY NOT IN THE SUBNET")
        gw = str(g)
    if dns in (None, ""):
        dns = []
    if not isinstance(dns, list) or len(dns) > 3:
        raise NetworkError("AT MOST 3 DNS SERVERS")
    return {"method": "static", "address": str(addr), "prefix": prefix, "gateway": gw, "dns": [str(_ip4(d, "DNS")) for d in dns]}


class NmcliBackend:
    def __init__(self, run: Optional[Callable[..., Awaitable[tuple[int, str]]]] = None) -> None:
        self._run = run or self._exec

    @staticmethod
    async def _exec(*args: str, timeout: float = RUN_TIMEOUT_S) -> tuple[int, str]:
        try:
            proc = await asyncio.create_subprocess_exec("nmcli", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                                                        env={"LC_ALL": "C", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
        except (FileNotFoundError, PermissionError):
            return 127, "nmcli not found"
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return 124, "timed out"
        return proc.returncode or 0, out.decode(errors="replace")

    async def available(self) -> bool:
        rc, out = await self._run("-t", "-f", "RUNNING", "general")
        return rc == 0 and out.strip() == "running"

    async def _rows(self, *args: str) -> list[list[str]]:
        rc, out = await self._run("-t", *args)
        if rc:
            raise NetworkError(explain(out))
        return [split_terse(ln) for ln in out.splitlines() if ln.strip()]

    async def _devinfo(self, dev: str, state: str, conn: Optional[str]) -> dict:
        """The interface fields of one device (nmcli device show + the ipv4.method of its connection)."""
        info = {**iface_state(), "present": True, "state": state, "connection": conn or None}
        rc, out = await self._run("-t", "-f", "GENERAL.HWADDR,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS", "device", "show", dev)
        if rc:
            return info
        for ln in out.splitlines():
            key, _, val = ln.partition(":")           # `device show` leaves the colons of a MAC unescaped (seen on trixie): split on the first one
            val = val.replace("\\:", ":").strip()
            if not val:
                continue
            if key == "GENERAL.HWADDR":
                info["mac"] = val
            elif key == "GENERAL.CONNECTION" and val != "--":
                info["connection"] = val
            elif key.startswith("IP4.ADDRESS") and info["ip"] is None:
                ip, _, pre = val.partition("/")
                info["ip"], info["prefix"] = ip, int(pre) if pre.isdigit() else None
            elif key == "IP4.GATEWAY" and val != "--":
                info["gateway"] = val
            elif key.startswith("IP4.DNS"):
                info["dns"].append(val)
        if info["connection"]:
            rc, out = await self._run("-t", "-f", "ipv4.method", "connection", "show", "id", info["connection"])
            m = out.strip().partition(":")[2] if rc == 0 else ""
            info["method"] = "dhcp" if m == "auto" else "static" if m == "manual" else (m.upper() or None)
        return info

    async def profiles(self) -> list[tuple[str, str]]:
        """The saved Wi-Fi profiles as (name, uuid); other connection types are left out."""
        rows = await self._rows("-f", "NAME,UUID,TYPE", "connection", "show")
        return [(r[0], r[1]) for r in rows if len(r) >= 3 and r[2] in WIFI_TYPES and r[0]]

    async def known(self) -> list[str]:
        return [n for n, _ in await self.profiles()]

    async def status(self) -> dict:
        st = empty_state(True)
        devs = await self._rows("-f", "DEVICE,TYPE,STATE,CONNECTION", "device")
        wifi = next((d for d in devs if len(d) >= 3 and d[1] == "wifi"), None)
        eth = next((d for d in devs if len(d) >= 3 and d[1] == "ethernet"), None)
        rc, out = await self._run("radio", "wifi")
        st["wifi"]["enabled"] = rc == 0 and out.strip() == "enabled"
        if wifi:
            conn = wifi[3] if len(wifi) > 3 and wifi[3] else None
            wstate = wifi[2].split(" ")[0]                  # "connected (externally)" -> "connected"
            st["wifi"].update(await self._devinfo(wifi[0], wstate, conn if wstate == "connected" else None))
            if wstate == "connected":
                st["wifi"]["ssid"] = conn
                try:
                    act = next((n for n in await self.scan(False) if n["active"]), None)
                except NetworkError:
                    act = None
                if act:
                    st["wifi"]["ssid"], st["wifi"]["signal"] = act["ssid"], act["signal"]
        if eth:
            conn = eth[3] if len(eth) > 3 and eth[3] else None
            estate = eth[2].split(" ")[0]
            st["ethernet"].update(await self._devinfo(eth[0], estate, conn if estate == "connected" else None))
            st["ethernet"]["connected"] = estate == "connected"
        st["known"] = await self.known()
        return st

    async def scan(self, rescan: bool = True) -> list[dict]:
        fields = ("-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list")
        try:
            known = set(await self.known())
        except NetworkError:
            known = set()
        rc, out = 1, ""
        if rescan:
            rc, out = await self._run("-t", *fields, "--rescan", "yes", timeout=SCAN_TIMEOUT_S)
        if rc:
            rc, out = await self._run("-t", *fields, "--rescan", "no")
        if rc:
            raise NetworkError(explain(out))
        best: dict[str, dict] = {}
        for ln in out.splitlines():
            f = split_terse(ln)
            if len(f) < 4 or not f[1].strip():
                continue
            ssid, in_use = f[1], f[0].strip() == "*"
            try:
                signal = max(0, min(100, int(f[2])))
            except ValueError:
                signal = 0
            sec = "" if f[3].strip() in ("", "--") else f[3].strip()
            cur = best.get(ssid)
            if cur is None:
                best[ssid] = {"ssid": ssid, "signal": signal, "security": sec, "known": ssid in known, "active": in_use}
            else:
                cur["signal"] = max(cur["signal"], signal)
                cur["active"] = cur["active"] or in_use
        return sorted(best.values(), key=lambda n: (-n["signal"], n["ssid"]))

    async def _dev(self, iface: str) -> str:
        want = {"wifi": "wifi", "ethernet": "ethernet"}.get(iface)
        if want is None:
            raise NetworkError("UNKNOWN INTERFACE")
        devs = await self._rows("-f", "DEVICE,TYPE", "device")
        d = next((d[0] for d in devs if len(d) >= 2 and d[1] == want), None)
        if d is None:
            raise NetworkError("NO WI-FI ADAPTER" if want == "wifi" else "NO ETHERNET PORT")
        return d

    async def connect(self, ssid: str, psk: Optional[str] = None) -> None:
        """Wi-Fi connect. A wait that runs out is tried once more: on a weak link the first activation can associate and then sit in
        "getting IP configuration" for the whole wait (the link flapped while DHCP was asking; seen 2026-12-31), and a fresh activation
        gets its lease at once. A wrong password or a missing network is not retried."""
        for attempt in range(CONNECT_TRIES):
            try:
                await self._connect_once(ssid, psk)
                return
            except NetworkError as e:
                if str(e) != "TIMED OUT" or attempt == CONNECT_TRIES - 1:
                    raise

    async def _connect_once(self, ssid: str, psk: Optional[str] = None) -> None:
        before = await self.profiles()
        uuid = next((u for n, u in before if n == ssid), None)
        t = CONNECT_WAIT_S + 10
        if uuid:
            if psk:
                rc, out = await self._run("connection", "modify", "uuid", uuid, "wifi-sec.psk", psk)
                if rc:
                    raise NetworkError(explain(out))
            rc, out = await self._run("-w", str(CONNECT_WAIT_S), "connection", "up", "uuid", uuid, timeout=t)
        else:
            args = ["-w", str(CONNECT_WAIT_S), "device", "wifi", "connect", ssid]
            if psk:
                args += ["password", psk]
            rc, out = await self._run(*args, timeout=t)
            if rc:                                           # do not leave a half-made profile behind (it would show up as SAVED)
                try:
                    old = {u for _, u in before}
                    for _, u in await self.profiles():
                        if u not in old:
                            await self._run("connection", "delete", "uuid", u)
                except NetworkError:
                    pass
        if rc:
            raise NetworkError(explain(out))

    async def forget(self, ssid: str) -> None:
        uuids = [u for n, u in await self.profiles() if n == ssid]
        if not uuids:
            raise NetworkError("NOT A SAVED NETWORK")
        for u in uuids:
            rc, out = await self._run("connection", "delete", "uuid", u)
            if rc:
                raise NetworkError(explain(out))

    async def connect_device(self, iface: str) -> None:
        """Ethernet: start the activation and return (`-w 0`): a cable without a DHCP server keeps the device in "connecting" for a
        long time and that is not a failure; the polled state shows the progress."""
        wait = "0" if iface == "ethernet" else str(CONNECT_WAIT_S)
        dev = await self._dev(iface)
        rc, out = await self._run("-w", wait, "device", "connect", dev, timeout=CONNECT_WAIT_S + 10)
        if rc and iface == "ethernet":                      # e.g. "Carrier/link changed" while it is in fact busy getting an address
            rows = await self._rows("-f", "DEVICE,STATE", "device")
            if any(r[0] == dev and r[1].split(" ")[0] in ("connecting", "connected") for r in rows if len(r) >= 2):
                return
        if rc:
            raise NetworkError(explain(out))

    async def disconnect(self, iface: str = "wifi") -> None:
        rc, out = await self._run("device", "disconnect", await self._dev(iface))
        if rc:
            raise NetworkError(explain(out))

    async def _profile_uuid(self, dev: str, iface: str) -> Optional[str]:
        """The connection to configure for a device: the one active on it, else the one activating on it (CON-UUID of `nmcli device`),
        else (Ethernet only) a saved Ethernet profile bound to the device or to no interface at all."""
        rows = await self._rows("-f", "DEVICE,STATE,CON-UUID", "device")
        u = next((r[2] for r in rows if len(r) >= 3 and r[0] == dev and r[2] and r[2] != "--"), None)
        if u or iface != "ethernet":
            return u        # Wi-Fi: with several saved networks a disconnected radio has no "its" profile; the shell offers IP CONFIG only when connected
        for r in await self._rows("-f", "NAME,UUID,TYPE", "connection", "show"):
            if len(r) >= 3 and r[2] == "802-3-ethernet":
                rc, out = await self._run("-t", "-f", "connection.interface-name", "connection", "show", "uuid", r[1])
                bound = out.strip().partition(":")[2].strip() if rc == 0 else None
                if rc == 0 and bound in ("", "--", dev):
                    return r[1]
        return None

    async def _carrier(self, dev: str) -> bool:
        rc, out = await self._run("-t", "-f", "WIRED-PROPERTIES.CARRIER", "device", "show", dev)
        return rc == 0 and out.strip().partition(":")[2].strip() == "on"

    async def ipconfig(self, iface: str, method: str, address: Optional[str] = None, prefix: Optional[int] = None,
                       gateway: Optional[str] = None, dns: Optional[list] = None) -> None:
        """DHCP or a static IPv4 address on the profile of the interface (active, activating or saved; by UUID), then activate it
        when the link is usable (Wi-Fi connected, Ethernet with carrier). A wired activation is not waited for (`-w 0`)."""
        cfg = validate_ipconfig(method, address, prefix, gateway, dns)
        dev = await self._dev(iface)
        uuid = await self._profile_uuid(dev, iface)
        if not uuid:
            raise NetworkError("CONNECT TO A WI-FI NETWORK FIRST" if iface == "wifi" else "NO ETHERNET PROFILE")
        if cfg["method"] == "dhcp":
            args = ["ipv4.method", "auto", "ipv4.addresses", "", "ipv4.gateway", "", "ipv4.dns", ""]
        else:
            args = ["ipv4.method", "manual", "ipv4.addresses", f"{cfg['address']}/{cfg['prefix']}", "ipv4.gateway", cfg["gateway"] or "",
                    "ipv4.dns", ",".join(cfg["dns"])]
        rc, out = await self._run("connection", "modify", "uuid", uuid, *args)
        if rc:
            raise NetworkError(explain(out))
        if iface == "ethernet" and not await self._carrier(dev):
            return                                              # saved; it applies when the cable is plugged in
        rc, out = await self._run("-w", "0" if iface == "ethernet" else str(CONNECT_WAIT_S), "connection", "up", "uuid", uuid, timeout=CONNECT_WAIT_S + 10)
        if rc:
            raise NetworkError(explain(out))

    async def set_wifi(self, on: bool) -> None:
        rc, out = await self._run("radio", "wifi", "on" if on else "off")
        if rc:
            raise NetworkError(explain(out))


class MockNetworkBackend:
    """In-memory network for tests and --mock-hw. `fail` = message raised by the next command."""

    def __init__(self) -> None:
        self.nets = {"Mock Home": (82, "WPA2"), "Neighbour": (45, "WPA2"), "Cafe Guest": (30, ""), "Far Away": (12, "WPA1 WPA2")}
        self.passwords = {"Mock Home": "mockpassword", "Neighbour": "neighbourpw"}
        self.saved = ["Mock Home"]
        self.wifi_on, self.active, self.eth = True, "Mock Home", False
        self.ip = {"wifi": {"method": "dhcp", "ip": "192.168.1.50", "prefix": 24, "gateway": "192.168.1.1", "dns": ["192.168.1.1"]},
                   "ethernet": {"method": "dhcp", "ip": "192.168.1.60", "prefix": 24, "gateway": "192.168.1.1", "dns": ["192.168.1.1"]}}
        self.calls: list[tuple] = []
        self.fail: Optional[str] = None
        self.is_available = True

    def _check(self, *call: Any) -> None:
        self.calls.append(call)
        if self.fail:
            msg, self.fail = self.fail, None
            raise NetworkError(msg)

    async def available(self) -> bool:
        return self.is_available

    async def status(self) -> dict:
        st = empty_state(True)
        on = self.wifi_on and self.active in self.nets
        w = st["wifi"]
        w.update(present=True, enabled=self.wifi_on, mac="AA:BB:CC:DD:EE:01", state="connected" if on else "disconnected" if self.wifi_on else "unavailable")
        if on:
            w.update(self.ip["wifi"], connection=self.active, ssid=self.active, signal=self.nets[self.active][0])
        e = st["ethernet"]
        e.update(present=True, connected=self.eth, mac="AA:BB:CC:DD:EE:02", state="connected" if self.eth else "disconnected")
        if self.eth:
            e.update(self.ip["ethernet"], connection="Wired connection 1")
        st["known"] = list(self.saved)
        return st

    async def scan(self, rescan: bool = True) -> list[dict]:
        self._check("scan", rescan)
        if not self.wifi_on:
            raise NetworkError("WI-FI IS OFF")
        return sorted(({"ssid": s, "signal": v[0], "security": v[1], "known": s in self.saved, "active": s == self.active}
                       for s, v in self.nets.items()), key=lambda n: -n["signal"])

    async def connect(self, ssid: str, psk: Optional[str] = None) -> None:
        self._check("connect", ssid, psk)
        if ssid not in self.nets:
            raise NetworkError("NETWORK NOT FOUND")
        if ssid not in self.saved:
            if self.nets[ssid][1] and psk != self.passwords.get(ssid, "correcthorse"):
                raise NetworkError("WRONG PASSWORD")
            self.saved.append(ssid)
        elif psk:
            self.passwords[ssid] = psk
        self.active = ssid

    async def connect_device(self, iface: str) -> None:
        self._check("connect_device", iface)
        if iface != "ethernet":
            raise NetworkError("CHOOSE A NETWORK")
        self.eth = True

    async def forget(self, ssid: str) -> None:
        self._check("forget", ssid)
        if ssid not in self.saved:
            raise NetworkError("NOT A SAVED NETWORK")
        self.saved.remove(ssid)
        if self.active == ssid:
            self.active = ""

    async def disconnect(self, iface: str = "wifi") -> None:
        self._check("disconnect", iface)
        if iface == "ethernet":
            self.eth = False
        else:
            self.active = ""

    async def ipconfig(self, iface: str, method: str, address: Optional[str] = None, prefix: Optional[int] = None,
                       gateway: Optional[str] = None, dns: Optional[list] = None) -> None:
        self._check("ipconfig", iface, method, address, prefix, gateway, dns)
        cfg = validate_ipconfig(method, address, prefix, gateway, dns)
        if iface not in self.ip:
            raise NetworkError("UNKNOWN INTERFACE")
        if iface == "wifi" and not self.active:
            raise NetworkError("CONNECT TO A WI-FI NETWORK FIRST")
        if cfg["method"] == "dhcp":
            self.ip[iface] = {"method": "dhcp", "ip": "192.168.1.50" if iface == "wifi" else "192.168.1.60", "prefix": 24,
                              "gateway": "192.168.1.1", "dns": ["192.168.1.1"]}
        else:
            self.ip[iface] = {"method": "static", "ip": cfg["address"], "prefix": cfg["prefix"], "gateway": cfg["gateway"], "dns": cfg["dns"]}

    async def set_wifi(self, on: bool) -> None:
        self._check("set_wifi", on)
        self.wifi_on = on


class NetworkService:
    """State + commands for the controller. on_change() (no arguments) is called when the snapshot changed."""

    def __init__(self, backend: Any, on_change: Optional[Callable[[], None]] = None) -> None:
        self.backend = backend
        self.on_change = on_change
        self._state = empty_state(False)
        self._lock = asyncio.Lock()
        self._pending: Optional[str] = None                   # ssid of a Wi-Fi connect in progress (before NetworkManager reports it)
        self._error: Optional[dict] = None                    # {"ssid", "reason"} of the last failed Wi-Fi connect, until the next attempt or success

    def snapshot(self) -> dict:
        return self._state

    @property
    def available(self) -> bool:
        return bool(self._state["available"])

    async def poll(self) -> None:
        try:
            st = await self.backend.status() if await self.backend.available() else empty_state(False)
        except NetworkError as e:
            log.warning("network status: %s", e)
            return
        w = st["wifi"]                                        # connecting: NetworkManager says so, or a connect command is running
        w["connecting"] = bool(self._pending) or str(w.get("state")).startswith("connecting")
        if w["connecting"] or (self._error and w["state"] == "connected" and w.get("ssid") == self._error["ssid"]):
            self._error = None
        w["error"] = self._error
        if st != self._state:
            self._state = st
            if self.on_change:
                self.on_change()

    async def _cmd(self, fn: Callable[[], Awaitable[Any]]) -> Any:
        async with self._lock:
            try:
                return await fn()
            finally:
                await self.poll()

    async def scan(self, rescan: bool = True) -> list[dict]:
        async with self._lock:
            return await self.backend.scan(rescan)

    async def connect(self, ssid: str, psk: Optional[str] = None) -> None:
        """Wi-Fi connect. The snapshot shows wifi.connecting while it runs; a failure stays in wifi.error {ssid, reason}."""
        self._pending, self._error = ssid, None
        await self.poll()                                     # publish "connecting" now, before the (blocking) command
        try:
            await self._cmd(lambda: self.backend.connect(ssid, psk))
        except NetworkError as e:
            self._error = {"ssid": ssid, "reason": str(e)}
            raise
        finally:
            self._pending = None
            await self.poll()

    async def forget(self, ssid: str) -> None:
        await self._cmd(lambda: self.backend.forget(ssid))

    async def connect_device(self, iface: str) -> None:
        await self._cmd(lambda: self.backend.connect_device(iface))

    async def disconnect(self, iface: str = "wifi") -> None:
        await self._cmd(lambda: self.backend.disconnect(iface))

    async def ipconfig(self, iface: str, method: str, address=None, prefix=None, gateway=None, dns=None) -> None:
        await self._cmd(lambda: self.backend.ipconfig(iface, method, address, prefix, gateway, dns))

    async def set_wifi(self, on: bool) -> None:
        await self._cmd(lambda: self.backend.set_wifi(on))
