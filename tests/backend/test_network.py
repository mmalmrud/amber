"""NmcliBackend against a fake nmcli, NetworkService, and the net.* commands of the controller (no real network is touched)."""
import asyncio

import pytest
import pytest_asyncio

from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd
from amber.backend.network import MockNetworkBackend, NetworkError, NetworkService, NmcliBackend, explain, split_terse

pytestmark = pytest.mark.asyncio


class FakeNmcli:
    """_run(*args, timeout=) -> (rc, out). `replies` maps a key (the args joined by a space, prefix match) to (rc, out)."""

    def __init__(self, replies):
        self.replies = replies
        self.calls = []

    async def __call__(self, *args, timeout=10.0):
        self.calls.append(args)
        line = " ".join(args)
        for key, val in self.replies.items():
            if line.startswith(key):
                return val(args) if callable(val) else val
        return 1, "Error: unexpected " + line


SCAN = "\n".join([
    " :Mock Home:60:WPA2",
    "*:Mock Home:82:WPA2",
    " :Cafe\\: Guest:30:",
    " ::55:WPA2",                      # hidden SSID: dropped
    " :Neighbour:45:WPA1 WPA2",
    " :Cafe\\: Guest:20:--",
])
REPLIES = {
    "-t -f RUNNING general": (0, "running\n"),
    "-t -f DEVICE,TYPE,STATE,CONNECTION device": (0, "wlan0:wifi:connected:Mock Home\neth0:ethernet:connected:Wired connection 1\nlo:loopback:unmanaged:\n"),
    "radio wifi": (0, "enabled\n"),
    "-t -f GENERAL.HWADDR,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show wlan0": (0, "GENERAL.HWADDR:AA:BB:CC:00:11:22\nGENERAL.CONNECTION:Mock Home\nIP4.ADDRESS[1]:192.168.1.50/24\nIP4.GATEWAY:192.168.1.1\nIP4.DNS[1]:192.168.1.1\nIP4.DNS[2]:9.9.9.9\n"),
    "-t -f GENERAL.HWADDR,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show eth0": (0, "GENERAL.HWADDR:DE\\:AD\\:BE\\:EF\\:00\\:01\nGENERAL.CONNECTION:Wired connection 1\nIP4.ADDRESS[1]:10.0.0.7/8\nIP4.GATEWAY:--\n"),
    "-t -f ipv4.method connection show id Mock Home": (0, "ipv4.method:auto\n"),
    "-t -f ipv4.method connection show id Wired connection 1": (0, "ipv4.method:manual\n"),
    "-t -f NAME,UUID,TYPE connection show": (0, "Mock Home:u-home:802-11-wireless\nWired connection 1:u-eth:802-3-ethernet\nCafe\\: Guest:u-cafe:802-11-wireless\n"),
    "-t -f IN-USE,SSID,SIGNAL,SECURITY device wifi list": (0, SCAN + "\n"),
}


def backend(**over):
    run = FakeNmcli({**REPLIES, **over})
    return NmcliBackend(run), run


async def test_split_terse_handles_escaped_colons_and_backslashes():
    assert split_terse("a:b:c") == ["a", "b", "c"]
    assert split_terse(r"*:My\:Net:80:WPA2") == ["*", "My:Net", "80", "WPA2"]
    assert split_terse(r"a\\:b") == ["a\\", "b"]
    assert split_terse("::") == ["", "", ""]


async def test_scan_dedupes_hides_empty_sorts_and_marks_known_and_active():
    b, _ = backend()
    nets = await b.scan(True)
    assert [n["ssid"] for n in nets] == ["Mock Home", "Neighbour", "Cafe: Guest"]
    home, nb, cafe = nets
    assert home == {"ssid": "Mock Home", "signal": 82, "security": "WPA2", "known": True, "active": True}
    assert nb["security"] == "WPA1 WPA2" and nb["known"] is False and nb["active"] is False
    assert cafe["security"] == "" and cafe["signal"] == 30 and cafe["known"] is True


async def test_scan_falls_back_to_cached_list_when_rescan_fails():
    seen = []

    def lst(args):
        seen.append(args)
        return (124, "timed out") if "yes" in args else (0, SCAN + "\n")
    b, _ = backend(**{"-t -f IN-USE,SSID,SIGNAL,SECURITY device wifi list": lst})
    assert len(await b.scan(True)) == 3
    assert "yes" in seen[0] and "no" in seen[1]


async def test_status_wifi_ethernet_known():
    b, _ = backend()
    st = await b.status()
    assert st["available"] is True
    assert st["wifi"] == {"present": True, "enabled": True, "state": "connected", "connection": "Mock Home", "ssid": "Mock Home", "signal": 82,
                          "method": "dhcp", "ip": "192.168.1.50", "prefix": 24, "gateway": "192.168.1.1", "dns": ["192.168.1.1", "9.9.9.9"],
                          "mac": "AA:BB:CC:00:11:22"}
    assert st["ethernet"] == {"present": True, "connected": True, "state": "connected", "connection": "Wired connection 1", "method": "static",
                              "ip": "10.0.0.7", "prefix": 8, "gateway": None, "dns": [], "mac": "DE:AD:BE:EF:00:01"}
    assert st["known"] == ["Mock Home", "Cafe: Guest"]


async def test_status_disconnected_wifi_off():
    b, _ = backend(**{"-t -f DEVICE,TYPE,STATE,CONNECTION device": (0, "wlan0:wifi:disconnected:\neth0:ethernet:unavailable:\n"),
                      "radio wifi": (0, "disabled\n"),
                      "-t -f GENERAL.HWADDR,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show wlan0": (0, "GENERAL.HWADDR:AA\\:BB\\:CC\\:00\\:11\\:22\nGENERAL.CONNECTION:--\n"),
                      "-t -f GENERAL.HWADDR,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show eth0": (0, "GENERAL.HWADDR:AA\\:BB\\:CC\\:00\\:11\\:22\nGENERAL.CONNECTION:--\n")})
    st = await b.status()
    assert st["wifi"]["enabled"] is False and st["wifi"]["ssid"] is None and st["wifi"]["ip"] is None and st["wifi"]["state"] == "disconnected"
    assert st["ethernet"]["connected"] is False and st["ethernet"]["state"] == "unavailable" and st["ethernet"]["method"] is None


async def test_nmcli_missing_or_not_running_is_unavailable():
    b, _ = backend(**{"-t -f RUNNING general": (127, "nmcli not found")})
    assert await b.available() is False
    b, _ = backend(**{"-t -f RUNNING general": (0, "not running\n")})
    assert await b.available() is False
    svc = NetworkService(b)
    await svc.poll()
    assert svc.snapshot()["available"] is False and svc.snapshot()["known"] == []


async def test_real_exec_without_nmcli_is_127(monkeypatch):
    async def missing(*a, **k):
        raise FileNotFoundError("nmcli")
    monkeypatch.setattr("asyncio.create_subprocess_exec", missing)
    rc, _ = await NmcliBackend._exec("-t", "general")
    assert rc == 127


async def test_connect_known_activates_profile():
    b, run = backend(**{"-w 30 connection up uuid u-home": (0, "Connection successfully activated\n")})
    await b.connect("Mock Home")
    assert ("-w", "30", "connection", "up", "uuid", "u-home") in run.calls
    assert not any(c[:2] == ("device", "wifi") for c in run.calls)


async def test_connect_known_with_new_password_modifies_profile_first():
    b, run = backend(**{"connection modify": (0, ""), "-w 30 connection up": (0, "")})
    await b.connect("Mock Home", "newpassword")
    assert run.calls.index(("connection", "modify", "uuid", "u-home", "wifi-sec.psk", "newpassword")) < \
        run.calls.index(("-w", "30", "connection", "up", "uuid", "u-home"))


async def test_connect_new_secured_and_open():
    b, run = backend(**{"-w 30 device wifi connect": (0, "")})
    await b.connect("Neighbour", "hunter2hunter2")
    await b.connect("Open Net")
    assert ("-w", "30", "device", "wifi", "connect", "Neighbour", "password", "hunter2hunter2") in run.calls
    assert ("-w", "30", "device", "wifi", "connect", "Open Net") in run.calls


async def test_connect_wrong_password_message_and_profile_cleanup():
    listing = []

    def profiles(args):                         # the failed attempt left a new profile behind
        listing.append(args)
        extra = "Neighbour:u-new:802-11-wireless\n" if len(listing) > 1 else ""
        return 0, REPLIES["-t -f NAME,UUID,TYPE connection show"][1] + extra
    b, run = backend(**{"-w 30 device wifi connect": (4, "Error: Connection activation failed: (7) Secrets were required, but not provided.\n"),
                        "connection delete": (0, ""), "-t -f NAME,UUID,TYPE connection show": profiles})
    with pytest.raises(NetworkError, match="WRONG PASSWORD"):
        await b.connect("Neighbour", "wrongpassword")
    deletes = [c for c in run.calls if c[:2] == ("connection", "delete")]
    assert deletes == [("connection", "delete", "uuid", "u-new")]


async def test_only_wifi_profiles_are_touched():
    # an Ethernet profile that carries the same name as the SSID is neither activated, forgotten nor deleted by the cleanup
    b, run = backend(**{"connection delete": (0, ""), "-w 30 device wifi connect": (4, "Error: nope\n"),
                        "-t -f NAME,UUID,TYPE connection show": (0, "Wired connection 1:u-eth:802-3-ethernet\nVPN:u-vpn:vpn\n")})
    with pytest.raises(NetworkError, match="NOT A SAVED NETWORK"):
        await b.forget("Wired connection 1")
    with pytest.raises(NetworkError):
        await b.connect("Wired connection 1", "password123")
    assert not [c for c in run.calls if c[:2] == ("connection", "delete") or c[:3] == ("-w", "30", "connection")]
    assert ("-w", "30", "device", "wifi", "connect", "Wired connection 1", "password", "password123") in run.calls


async def test_connect_failures_are_explained():
    assert explain("Error: No network with SSID 'x' found.") == "NETWORK NOT FOUND"
    assert explain("Error: Timeout expired (30 seconds)") == "TIMED OUT"
    assert explain("Error: Connection activation failed: Something odd.\n") == "CONNECTION ACTIVATION FAILED: SOMETHING ODD."
    b, _ = backend(**{"-w 30 connection up": (4, "Error: Timeout expired (30 seconds)\n")})
    with pytest.raises(NetworkError, match="TIMED OUT"):
        await b.connect("Mock Home")


async def test_forget_disconnect_wifi_toggle():
    b, run = backend(**{"connection delete": (0, ""), "device disconnect": (0, ""), "-t -f DEVICE,TYPE device": (0, "eth0:ethernet\nwlan0:wifi\n"),
                        "radio wifi off": (0, ""), "radio wifi on": (0, "")})
    await b.forget("Mock Home")
    await b.disconnect()
    await b.disconnect("ethernet")
    await b.set_wifi(False)
    await b.set_wifi(True)
    assert ("connection", "delete", "uuid", "u-home") in run.calls and ("device", "disconnect", "wlan0") in run.calls and ("device", "disconnect", "eth0") in run.calls
    assert ("radio", "wifi", "off") in run.calls and ("radio", "wifi", "on") in run.calls


async def test_forget_error():
    b, _ = backend(**{"connection delete": (10, "Error: unknown connection 'x'.\n")})
    with pytest.raises(NetworkError, match="NOT A SAVED NETWORK"):
        await b.forget("x")
    with pytest.raises(NetworkError):
        await b.forget("Mock Home")                       # known, but nmcli refuses


async def test_connected_externally_counts_as_connected():
    b, _ = backend(**{"-t -f DEVICE,TYPE,STATE,CONNECTION device": (0, "wlan0:wifi:connected (externally):Mock Home\neth0:ethernet:connected (site only):Wired connection 1\n")})
    st = await b.status()
    assert st["wifi"]["state"] == "connected" and st["wifi"]["ssid"] == "Mock Home" and st["ethernet"]["connected"] is True


async def test_timeout_kills_and_reaps_the_process(monkeypatch):
    waited = []

    class Proc:
        returncode = None

        async def communicate(self):
            await asyncio.sleep(10)

        def kill(self):
            waited.append("kill")

        async def wait(self):
            waited.append("wait")

    async def fake(*a, **k):
        return Proc()
    monkeypatch.setattr("asyncio.create_subprocess_exec", fake)
    assert await NmcliBackend._exec("-t", "general", timeout=0.05) == (124, "timed out")
    assert waited == ["kill", "wait"]


# ---- the controller
@pytest.fixture
def mock_net():
    return MockNetworkBackend()


@pytest_asyncio.fixture
async def ctrl(env, mock_net):
    c = Controller(MockCamilla(), MockMpd(), clock=lambda: 1000.0, ramp_s=0, throttle_s=0, dsp_min_interval_s=0, state_delay_s=0.01, version="test")
    c.network = NetworkService(mock_net, c.changed)
    await c.network.poll()
    c.mock_net = mock_net
    yield c
    await c.writer.flush()


async def test_snapshot_network_section(ctrl):
    n = ctrl.snapshot()["network"]
    assert n["available"] is True and n["known"] == ["Mock Home"]
    assert (n["wifi"]["enabled"], n["wifi"]["ssid"], n["wifi"]["signal"], n["wifi"]["ip"], n["wifi"]["method"]) == (True, "Mock Home", 82, "192.168.1.50", "dhcp")
    assert n["ethernet"]["connected"] is False and n["ethernet"]["ip"] is None and n["ethernet"]["mac"]


async def test_snapshot_without_network_service(env):
    c = Controller(MockCamilla(), MockMpd(), clock=lambda: 1000.0)
    assert c.snapshot()["network"]["available"] is False
    with pytest.raises(CommandError, match="NOT AVAILABLE"):
        await c.handle_cmd(None, "net.scan", {})


async def test_unavailable_network_manager_refuses_commands(ctrl):
    ctrl.mock_net.is_available = False
    await ctrl.network.poll()
    assert ctrl.snapshot()["network"]["available"] is False
    with pytest.raises(CommandError, match="NETWORK MANAGER NOT AVAILABLE"):
        await ctrl.handle_cmd(None, "net.connect", {"ssid": "Mock Home"})


async def test_scan_command(ctrl):
    nets = await ctrl.handle_cmd(None, "net.scan", {})
    assert [n["ssid"] for n in nets] == ["Mock Home", "Neighbour", "Cafe Guest", "Far Away"]
    await ctrl.handle_cmd(None, "net.scan", {"rescan": False})
    assert ctrl.mock_net.calls[-2:] == [("scan", True), ("scan", False)]


async def test_connect_new_secured_network_refreshes_state(ctrl):
    await ctrl.handle_cmd(None, "net.connect", {"ssid": "Neighbour", "psk": "neighbourpw"})
    n = ctrl.snapshot()["network"]
    assert n["wifi"]["ssid"] == "Neighbour" and "Neighbour" in n["known"]


async def test_connect_wrong_password_and_validation(ctrl):
    with pytest.raises(CommandError, match="WRONG PASSWORD"):
        await ctrl.handle_cmd(None, "net.connect", {"ssid": "Neighbour", "psk": "not-the-password"})
    assert ctrl.snapshot()["network"]["wifi"]["ssid"] == "Mock Home"
    for bad in ({}, {"ssid": ""}, {"ssid": 5}, {"ssid": "x" * 33}):
        with pytest.raises(CommandError):
            await ctrl.handle_cmd(None, "net.connect", bad)
    with pytest.raises(CommandError, match="PASSWORD"):
        await ctrl.handle_cmd(None, "net.connect", {"ssid": "Neighbour", "psk": "short"})
    with pytest.raises(CommandError, match="8-63"):
        await ctrl.handle_cmd(None, "net.connect", {"ssid": "Neighbour", "psk": "x" * 64})


async def test_connect_open_network_without_psk(ctrl):
    await ctrl.handle_cmd(None, "net.connect", {"ssid": "Cafe Guest", "psk": ""})
    assert ctrl.snapshot()["network"]["wifi"]["ssid"] == "Cafe Guest" and ctrl.mock_net.calls[-1] == ("connect", "Cafe Guest", None)


async def test_forget_disconnect_and_wifi_toggle(ctrl):
    await ctrl.handle_cmd(None, "net.disconnect", {})
    assert ctrl.snapshot()["network"]["wifi"]["ssid"] is None
    await ctrl.handle_cmd(None, "net.forget", {"ssid": "Mock Home"})
    assert ctrl.snapshot()["network"]["known"] == []
    with pytest.raises(CommandError, match="NOT A SAVED"):
        await ctrl.handle_cmd(None, "net.forget", {"ssid": "Mock Home"})
    await ctrl.handle_cmd(None, "net.wifi_enabled", {"on": False})
    assert ctrl.snapshot()["network"]["wifi"]["enabled"] is False
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "net.wifi_enabled", {"on": "yes"})


async def test_backend_error_message_reaches_the_client(ctrl):
    ctrl.mock_net.fail = "TIMED OUT"
    with pytest.raises(CommandError, match="TIMED OUT"):
        await ctrl.handle_cmd(None, "net.connect", {"ssid": "Mock Home"})


async def test_poll_reports_changes_to_the_controller(ctrl):
    ctrl.mock_net.eth = True
    await ctrl.network.poll()
    e = ctrl.snapshot()["network"]["ethernet"]
    assert e["connected"] is True and e["ip"] == "192.168.1.60"


# ---- ethernet connect / disconnect and IP configuration
async def test_connect_ethernet_device_does_not_wait_for_dhcp():
    b, run = backend(**{"-t -f DEVICE,TYPE device": (0, "eth0:ethernet\nwlan0:wifi\n"), "-w 0 device connect eth0": (0, "")})
    await b.connect_device("ethernet")
    assert ("-w", "0", "device", "connect", "eth0") in run.calls
    b, _ = backend(**{"-t -f DEVICE,TYPE device": (0, "wlan0:wifi\n")})
    with pytest.raises(NetworkError, match="NO ETHERNET PORT"):
        await b.connect_device("ethernet")


async def test_connect_ethernet_that_is_getting_an_address_is_not_a_failure():
    b, run = backend(**{"-t -f DEVICE,TYPE device": (0, "eth0:ethernet\n"),
                        "-w 0 device connect eth0": (4, "Error: Connection activation failed: Carrier/link changed\n"),
                        "-t -f DEVICE,STATE device": (0, "eth0:connecting (getting IP configuration)\nlo:connected (externally)\n")})
    await b.connect_device("ethernet")                      # ok: the state shows the progress
    b, _ = backend(**{"-t -f DEVICE,TYPE device": (0, "eth0:ethernet\n"),
                      "-w 0 device connect eth0": (4, "Error: Connection activation failed: Carrier/link changed\n"),
                      "-t -f DEVICE,STATE device": (0, "eth0:disconnected\n")})
    with pytest.raises(NetworkError, match="CARRIER"):
        await b.connect_device("ethernet")


UUID_ETH = "cdf87fa8-5306-36c5-b61c-4252684e584f"
UUID_WIFI = "64041600-b98c-4af2-b0f6-416de0d0cf99"
CARRIER = "-t -f WIRED-PROPERTIES.CARRIER device show eth0"


def ip_backend(eth_state="connecting (getting IP configuration)", eth_uuid=UUID_ETH, carrier="on", iface_name="", wifi_state="connected"):
    """The states of the Pi: eth0 with a cable to a PC without DHCP server, wlan0 connected to Micci."""
    return backend(**{
        "-t -f DEVICE,TYPE device": (0, "eth0:ethernet\nwlan0:wifi\n"),
        "-t -f DEVICE,STATE,CON-UUID device": (0, f"eth0:{eth_state}:{eth_uuid}\nlo:connected (externally):d2babec7-0ea3-41e0-9190-b08e13794ebf\n"
                                                 f"wlan0:{wifi_state}:{UUID_WIFI if wifi_state == 'connected' else ''}\n"),
        "-t -f NAME,UUID,TYPE connection show": (0, f"Wired connection 1:{UUID_ETH}:802-3-ethernet\nMicci:{UUID_WIFI}:802-11-wireless\n"),
        f"-t -f connection.interface-name connection show uuid {UUID_ETH}": (0, f"connection.interface-name:{iface_name}\n"),
        CARRIER: (0, f"WIRED-PROPERTIES.CARRIER:{carrier}\n"),
        "connection modify": (0, ""), "-w 0 connection up": (0, ""), "-w 30 connection up": (0, "")})


async def test_ipconfig_static_on_an_activating_ethernet_profile():
    # eth0 "connecting (getting IP configuration)": no DHCP server, exactly when a static address is needed
    b, run = ip_backend()
    await b.ipconfig("ethernet", "static", "192.168.77.2", 24)
    mod = [c for c in run.calls if c[:2] == ("connection", "modify")][0]
    assert mod == ("connection", "modify", "uuid", UUID_ETH, "ipv4.method", "manual", "ipv4.addresses", "192.168.77.2/24",
                   "ipv4.gateway", "", "ipv4.dns", "")
    up = ("-w", "0", "connection", "up", "uuid", UUID_ETH)
    assert up in run.calls and run.calls.index(mod) < run.calls.index(up)


async def test_ipconfig_static_with_gateway_and_dns():
    b, run = ip_backend(eth_state="connected")
    await b.ipconfig("ethernet", "static", "10.0.0.7", 24, "10.0.0.1", ["10.0.0.1", "9.9.9.9"])
    assert ("connection", "modify", "uuid", UUID_ETH, "ipv4.method", "manual", "ipv4.addresses", "10.0.0.7/24",
            "ipv4.gateway", "10.0.0.1", "ipv4.dns", "10.0.0.1,9.9.9.9") in run.calls


async def test_ipconfig_dhcp_on_the_activating_profile():
    b, run = ip_backend()
    await b.ipconfig("ethernet", "dhcp")
    assert ("connection", "modify", "uuid", UUID_ETH, "ipv4.method", "auto", "ipv4.addresses", "", "ipv4.gateway", "", "ipv4.dns", "") in run.calls


async def test_ipconfig_wifi_uses_the_active_uuid_and_waits():
    b, run = ip_backend()
    await b.ipconfig("wifi", "dhcp")
    assert ("connection", "modify", "uuid", UUID_WIFI, "ipv4.method", "auto", "ipv4.addresses", "", "ipv4.gateway", "", "ipv4.dns", "") in run.calls
    assert ("-w", "30", "connection", "up", "uuid", UUID_WIFI) in run.calls


async def test_ipconfig_saved_ethernet_profile_when_nothing_is_active():
    b, run = ip_backend(eth_state="disconnected", eth_uuid="")
    await b.ipconfig("ethernet", "static", "192.168.77.2", 24)
    assert ("connection", "modify", "uuid", UUID_ETH, "ipv4.method", "manual", "ipv4.addresses", "192.168.77.2/24", "ipv4.gateway", "", "ipv4.dns", "") in run.calls
    assert ("-w", "0", "connection", "up", "uuid", UUID_ETH) in run.calls
    # a profile bound to another interface is not ours
    b, run = ip_backend(eth_state="disconnected", eth_uuid="", iface_name="eth1")
    with pytest.raises(NetworkError, match="NO ETHERNET PROFILE"):
        await b.ipconfig("ethernet", "dhcp")
    # one bound to this device is
    b, run = ip_backend(eth_state="disconnected", eth_uuid="", iface_name="eth0")
    await b.ipconfig("ethernet", "dhcp")
    assert any(c[:2] == ("connection", "modify") for c in run.calls)


async def test_ipconfig_without_carrier_only_saves_the_profile():
    b, run = ip_backend(eth_state="unavailable", eth_uuid="", carrier="off")
    await b.ipconfig("ethernet", "static", "192.168.77.2", 24)
    assert any(c[:2] == ("connection", "modify") for c in run.calls)
    assert not [c for c in run.calls if "up" in c]


async def test_ipconfig_wifi_needs_a_connection():
    b, _ = ip_backend(wifi_state="disconnected")
    with pytest.raises(NetworkError, match="CONNECT TO A WI-FI NETWORK FIRST"):
        await b.ipconfig("wifi", "dhcp")


@pytest.mark.parametrize("args,msg", [
    (("static", "10.0.0", 24, None, []), "BAD ADDRESS"),
    (("static", "10.0.0.300", 24, None, []), "BAD ADDRESS"),
    (("static", "0.0.0.0", 24, None, []), "BAD ADDRESS"),
    (("static", "127.0.0.1", 8, None, []), "BAD ADDRESS"),
    (("static", "10.0.0.7", 0, None, []), "PREFIX"),
    (("static", "10.0.0.7", 31, None, []), "PREFIX"),
    (("static", "10.0.0.7", "24", None, []), "PREFIX"),
    (("static", "10.0.0.0", 24, None, []), "PREFIX"),
    (("static", "10.0.0.7", 24, "10.0.1.1", []), "GATEWAY NOT IN THE SUBNET"),
    (("static", "10.0.0.7", 24, "10.0.0.7", []), "GATEWAY NOT IN THE SUBNET"),
    (("static", "10.0.0.7", 24, "x", []), "BAD GATEWAY"),
    (("static", "10.0.0.7", 24, None, ["1.2.3.4", "1.1.1.1", "8.8.8.8", "9.9.9.9"]), "AT MOST 3"),
    (("static", "10.0.0.7", 24, None, ["nope"]), "BAD DNS"),
    (("auto", None, None, None, []), "DHCP OR STATIC"),
])
async def test_ipconfig_validation(args, msg):
    b, run = ip_backend()
    with pytest.raises(NetworkError, match=msg):
        await b.ipconfig("ethernet", *args)
    assert not [c for c in run.calls if c[:2] == ("connection", "modify")]


async def test_controller_ethernet_connect_disconnect_and_ipconfig(ctrl):
    await ctrl.handle_cmd(None, "net.connect", {"iface": "ethernet"})
    assert ctrl.snapshot()["network"]["ethernet"]["connected"] is True
    await ctrl.handle_cmd(None, "net.ipconfig", {"iface": "ethernet", "method": "static", "address": "192.168.1.77", "prefix": 24,
                                                  "gateway": "192.168.1.1", "dns": "192.168.1.1, 9.9.9.9"})
    e = ctrl.snapshot()["network"]["ethernet"]
    assert (e["method"], e["ip"], e["prefix"], e["dns"]) == ("static", "192.168.1.77", 24, ["192.168.1.1", "9.9.9.9"])
    await ctrl.handle_cmd(None, "net.ipconfig", {"iface": "ethernet", "method": "dhcp"})
    assert ctrl.snapshot()["network"]["ethernet"]["method"] == "dhcp"
    await ctrl.handle_cmd(None, "net.disconnect", {"iface": "ethernet"})
    assert ctrl.snapshot()["network"]["ethernet"]["connected"] is False
    assert ctrl.snapshot()["network"]["wifi"]["ssid"] == "Mock Home"


async def test_controller_ipconfig_errors(ctrl):
    with pytest.raises(CommandError, match="BAD ADDRESS"):
        await ctrl.handle_cmd(None, "net.ipconfig", {"iface": "wifi", "method": "static", "address": "nope", "prefix": 24})
    await ctrl.handle_cmd(None, "net.disconnect", {"iface": "wifi"})
    with pytest.raises(CommandError, match="CONNECT TO A WI-FI NETWORK FIRST"):
        await ctrl.handle_cmd(None, "net.ipconfig", {"iface": "wifi", "method": "dhcp"})
    for cmd in ("net.connect", "net.disconnect", "net.ipconfig"):
        with pytest.raises(CommandError, match="iface"):
            await ctrl.handle_cmd(None, cmd, {"iface": "tun0"})


# ---- output captured from a real Pi (trixie, NetworkManager), read-only probe
async def test_real_pi_output():
    dev = "-t -f GENERAL.HWADDR,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show "
    b, _ = backend(**{
        "-t -f DEVICE,TYPE,STATE,CONNECTION device": (0, "eth0:ethernet:connecting (getting IP configuration):Wired connection 1\nlo:loopback:connected (externally):lo\n"
                                                      "wlan0:wifi:disconnected:\np2p-dev-wlan0:wifi-p2p:disconnected:\n"),
        dev + "eth0": (0, "GENERAL.HWADDR:98:FE:54:88:40:6E\nGENERAL.CONNECTION:Wired connection 1\nIP4.GATEWAY:\n"),
        dev + "wlan0": (0, "GENERAL.HWADDR:98:FE:54:88:40:70\nGENERAL.CONNECTION:--\nIP4.GATEWAY:\n"),
        "-t -f NAME,UUID,TYPE connection show": (0, "Wired connection 1:cdf87fa8-5306-36c5-b61c-4252684e584f:802-3-ethernet\nlo:d2babec7-0ea3-41e0-9190-b08e13794ebf:loopback\n"
                                                    "Micci:64041600-b98c-4af2-b0f6-416de0d0cf99:802-11-wireless\n"),
        "-t -f ipv4.method connection show id Wired connection 1": (0, "ipv4.method:auto\n")})
    st = await b.status()
    assert st["ethernet"]["state"] == "connecting" and st["ethernet"]["connected"] is False and st["ethernet"]["mac"] == "98:FE:54:88:40:6E"
    assert st["ethernet"]["gateway"] is None and st["ethernet"]["method"] == "dhcp"
    assert st["wifi"]["state"] == "disconnected" and st["known"] == ["Micci"]


async def test_ipconfig_wifi_on_an_activating_profile():
    b, run = ip_backend(wifi_state="connecting (configuring)")
    b._run.replies["-t -f DEVICE,STATE,CON-UUID device"] = (0, f"wlan0:connecting (getting IP configuration):{UUID_WIFI}\neth0:disconnected:\n")
    await b.ipconfig("wifi", "static", "192.168.1.60", 24, "192.168.1.1")
    assert ("connection", "modify", "uuid", UUID_WIFI, "ipv4.method", "manual", "ipv4.addresses", "192.168.1.60/24", "ipv4.gateway", "192.168.1.1", "ipv4.dns", "") in run.calls


async def test_connecting_flag_and_failure_reason():
    from amber.backend.network import NetworkService, NetworkError, MockNetworkBackend
    gate = asyncio.Event()
    seen = []

    class Slow(MockNetworkBackend):
        async def connect(self, ssid, psk=None):
            seen.append(svc.snapshot()["wifi"]["connecting"])         # published before the command runs
            await gate.wait()
            raise NetworkError("WRONG PASSWORD")

    svc = NetworkService(Slow())
    await svc.poll()
    assert svc.snapshot()["wifi"]["connecting"] is False and svc.snapshot()["wifi"]["error"] is None
    task = asyncio.ensure_future(svc.connect("Neighbour", "neighbourpw"))
    await asyncio.sleep(0.05)
    assert svc.snapshot()["wifi"]["connecting"] is True and seen == [True]
    gate.set()
    with pytest.raises(NetworkError):
        await task
    w = svc.snapshot()["wifi"]
    assert w["connecting"] is False and w["error"] == {"ssid": "Neighbour", "reason": "WRONG PASSWORD"}


async def test_nm_connecting_state_counts_as_connecting():
    from amber.backend.network import NetworkService, MockNetworkBackend

    class Busy(MockNetworkBackend):
        async def status(self):
            st = await super().status()
            st["wifi"]["state"] = "connecting"
            return st

    svc = NetworkService(Busy())
    await svc.poll()
    assert svc.snapshot()["wifi"]["connecting"] is True


async def test_connect_retries_once_when_the_first_wait_runs_out():
    # 2026-12-31: association worked but DHCP stalled for the whole -w 30; the second activation got its lease at once
    n = []

    def up(args):
        n.append(args)
        return (4, "Error: Timeout expired (30 seconds)\n") if len(n) == 1 else (0, "Connection successfully activated\n")
    b, run = backend(**{"-w 30 connection up": up})
    await b.connect("Mock Home")
    assert len(n) == 2


async def test_connect_wrong_password_is_not_retried():
    b, run = backend(**{"-w 30 connection up": (4, "Error: Connection activation failed: (7) Secrets were required\n")})
    with pytest.raises(NetworkError, match="WRONG PASSWORD"):
        await b.connect("Mock Home")
    assert len([c for c in run.calls if c[:3] == ("-w", "30", "connection")]) == 1


async def test_connect_gives_up_after_two_timeouts():
    b, run = backend(**{"-w 30 connection up": (4, "Error: Timeout expired (30 seconds)\n")})
    with pytest.raises(NetworkError, match="TIMED OUT"):
        await b.connect("Mock Home")
    assert len([c for c in run.calls if c[:3] == ("-w", "30", "connection")]) == 2
