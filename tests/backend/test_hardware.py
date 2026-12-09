"""DeviceWatcher against a fake /proc/asound + /sys/class/sound tree, and the controller's device registry / state."""
import asyncio
import json

import pytest
import pytest_asyncio

from amber import paths, settings
from amber.backend import hardware
from amber.backend.camilla import MockCamilla
from amber.backend.controller import Client, Controller
from amber.backend.mpd import MockMpd

CARDS_HEAD = """ 0 [vc4hdmi0       ]: vc4-hdmi - vc4-hdmi-0
                      vc4-hdmi-0
10 [Loopback       ]: Loopback - Loopback
                      Loopback 1
"""
STREAM0 = """USB Audio CODEC at usb-xhci-hcd.0-2, full speed : USB Audio

Playback:
  Status: Stop
  Interface 1
    Altset 1
    Format: S16_LE
    Channels: 2
    Endpoint: 0x01 (1 OUT) (ADAPTIVE)
    Rates: 48000, 44100, 32000, 22050, 16000, 11025, 8000
    Bits: 16
  Interface 1
    Altset 2
    Format: S16_LE
    Channels: 1
    Endpoint: 0x01 (1 OUT) (ADAPTIVE)
    Rates: 48000, 44100

Capture:
  Status: Stop
  Interface 2
    Altset 1
    Format: S16_LE
    Channels: 2
    Endpoint: 0x82 (2 IN) (ASYNC)
    Rates: 48000, 44100
"""


class Tree:
    """A fake /proc/asound and /sys/class/sound under tmp_path."""

    def __init__(self, root):
        self.proc, self.sys = root / "proc" / "asound", root / "sys" / "class" / "sound"
        self.devs = root / "sys" / "devices" / "platform" / "xhci" / "usb1"
        self.proc.mkdir(parents=True)
        self.sys.mkdir(parents=True)
        self.cards = {}                     # index -> (id, driver, short, long)

    def usb(self, index, cid, *, vid="08bb", pid="2902", serial="", port="1-2", product="USB Audio CODEC", stream=STREAM0, bus="1"):
        d = self.devs / port
        d.mkdir(parents=True, exist_ok=True)
        for name, val in (("idVendor", vid), ("idProduct", pid), ("product", product), ("busnum", bus)):
            (d / name).write_text(val + "\n")
        if serial:
            (d / "serial").write_text(serial + "\n")
        iface = d / f"{port}:1.0"
        iface.mkdir(exist_ok=True)
        c = self.sys / f"card{index}"
        c.mkdir(exist_ok=True)
        link = c / "device"
        if link.is_symlink():
            link.unlink()
        link.symlink_to(iface)
        p = self.proc / f"card{index}"
        p.mkdir(exist_ok=True)
        (p / "usbid").write_text(f"{vid}:{pid}\n")
        (p / "stream0").write_text(stream)
        self.cards[index] = (cid, "USB-Audio", product, f"{product} at usb-xhci-hcd.0-{port}")
        self.write_cards()

    def unplug(self, index):
        import shutil
        shutil.rmtree(self.proc / f"card{index}")
        shutil.rmtree(self.sys / f"card{index}")
        del self.cards[index]
        self.write_cards()

    def write_cards(self):
        text = CARDS_HEAD
        for i, (cid, drv, short, long_) in sorted(self.cards.items()):
            text += f"{i:2d} [{cid:<15}]: {drv} - {short}\n                      {long_}\n"
        (self.proc / "cards").write_text(text)


@pytest.fixture
def tree(tmp_path):
    t = Tree(tmp_path)
    t.write_cards()
    return t


def codec(tree, **kw):
    tree.usb(2, "CODEC", **kw)


def scan_of(tree):
    return hardware.scan(tree.proc, tree.sys)


# ------------------------------------------------------------------ scanning

def test_scan_lists_hdmi_and_the_behringer_but_not_the_loopback(tree):
    codec(tree)
    cards = {c.card_id: c for c in scan_of(tree)}
    assert set(cards) == {"vc4hdmi0", "CODEC"}
    h, c = cards["vc4hdmi0"], cards["CODEC"]
    assert (h.id, h.kind, h.channels) == ("alsa:vc4hdmi0", "hdmi", 0)
    assert c.id == "usb:08bb:2902@usb1/1-2" and c.kind == "usb" and c.index == 2
    assert (c.name, c.channels, c.vid_pid, c.port) == ("USB Audio CODEC", 2, "08bb:2902", "usb1/1-2")
    assert c.rates == (8000, 11025, 16000, 22050, 32000, 44100, 48000) and c.formats == ("S16_LE",) and c.capture is True


def test_serial_makes_the_id_independent_of_the_port(tree):
    codec(tree, serial="SN0042", port="1-2")
    a = [c for c in scan_of(tree) if c.card_id == "CODEC"][0]
    tree.unplug(2)
    tree.usb(3, "CODEC", serial="SN0042", port="1-4.1")        # other port, other card index
    b = [c for c in scan_of(tree) if c.card_id == "CODEC"][0]
    assert a.id == b.id == "usb:08bb:2902:SN0042" and b.index == 3 and b.port == "usb1/1-4.1"


def test_two_identical_serialless_cards_differ_by_port(tree):
    codec(tree, port="1-2")
    tree.usb(3, "CODEC_1", port="1-3")
    ids = sorted(c.id for c in scan_of(tree) if c.kind == "usb")
    assert ids == ["usb:08bb:2902@usb1/1-2", "usb:08bb:2902@usb1/1-3"]


def test_no_stream0_and_odd_rates(tree):
    codec(tree, stream="")
    c = [c for c in scan_of(tree) if c.card_id == "CODEC"][0]
    assert (c.channels, c.rates, c.formats, c.capture) == (0, (), (), False)
    assert hardware.parse_stream("Playback:\n  Format: S24_3LE S32_LE\n  Channels: 8\n  Rates: 44100 - 96000 (continuous)\n")["playback"] == {
        "channels": 8, "rates": [44100, 48000, 88200, 96000], "formats": ["S24_3LE", "S32_LE"]}


def test_missing_trees_give_an_empty_list(tmp_path):
    assert hardware.scan(tmp_path / "nope", tmp_path / "nada") == []


@pytest.mark.asyncio
async def test_watcher_reports_plug_and_unplug(tree):
    seen = []

    async def on_change(cards, added, removed):
        seen.append(([c.card_id for c in cards], [c.card_id for c in added], [c.card_id for c in removed]))

    w = hardware.DeviceWatcher(on_change, proc=tree.proc, sys_sound=tree.sys, interval_s=0.02, uevents=False)
    task = asyncio.create_task(w.run())
    await asyncio.sleep(0.1)
    assert seen == [(["vc4hdmi0"], ["vc4hdmi0"], [])]            # the first scan reports everything as added
    codec(tree)
    await asyncio.sleep(0.15)
    assert seen[-1] == (["vc4hdmi0", "CODEC"], ["CODEC"], []) and len(seen) == 2
    await asyncio.sleep(0.1)
    assert len(seen) == 2                                         # no change, no callback
    tree.unplug(2)
    await asyncio.sleep(0.15)
    assert seen[-1] == (["vc4hdmi0"], [], ["CODEC"])
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


# ------------------------------------------------------------------ controller

@pytest_asyncio.fixture
async def ctrl(env, tree):
    c = Controller(MockCamilla(), MockMpd(), ramp_s=0, throttle_s=0, dsp_min_interval_s=0, state_delay_s=0.01, version="test")
    c.client = Client(type("W", (), {"sent": [], "send_str": lambda self, t: asyncio.sleep(0, self.sent.append(json.loads(t)))})())
    c.clients.add(c.client)
    c.wall = lambda: 1_800_000_000.0
    c.devices = hardware.DeviceWatcher(c.on_devices, proc=tree.proc, sys_sound=tree.sys, interval_s=0.02, uevents=False)
    await c.apply_dsp(force=True)
    yield c
    await c.flush_settings()
    await c.writer.flush()


def toasts(c):
    return [m["data"]["text"] for m in c.client.ws.sent if m.get("type") == "event" and m["name"] == "toast"]


async def settle(c):
    await asyncio.sleep(0.05)
    await asyncio.gather(*list(c._bg), return_exceptions=True)


@pytest.mark.asyncio
async def test_state_devices_before_any_scan(ctrl):
    d = ctrl.snapshot()["devices"]
    assert d == [{"id": "alsa:sndrpihifiberry", "name": "HiFiBerry DAC8x", "card_id": "sndrpihifiberry", "channels": 8,
                  "rates": [44100, 48000, 88200, 96000, 176400, 192000], "formats": ["S32_LE"], "connected": False, "role": "primary",
                  "kind": "platform", "capture": False, "outputs": ["mains", "vu", "sub", "headphones"]}]
    json.dumps(d)


@pytest.mark.asyncio
async def test_new_usb_card_is_registered_as_unassigned_extra(ctrl, tree):
    codec(tree)
    await ctrl.devices.rescan()
    await settle(ctrl)
    by = {d["id"]: d for d in ctrl.snapshot()["devices"]}
    assert set(by) == {"alsa:sndrpihifiberry", "usb:08bb:2902@usb1/1-2", "alsa:vc4hdmi0"}
    c = by["usb:08bb:2902@usb1/1-2"]
    assert (c["name"], c["card_id"], c["channels"], c["connected"], c["role"], c["kind"], c["outputs"]) == (
        "USB Audio CODEC", "CODEC", 2, True, "extra", "usb", [])
    assert c["rates"] and c["formats"] == ["S16_LE"]
    h = by["alsa:vc4hdmi0"]
    assert (h["kind"], h["role"], h["connected"], h["outputs"]) == ("hdmi", None, True, [])         # listed, never registered
    assert by["alsa:sndrpihifiberry"]["connected"] is False
    reg = ctrl.cfg["devices"]["usb:08bb:2902@usb1/1-2"]
    assert reg["role"] == "extra" and reg["last_seen"] == "2027-01-15T08:00:00Z"
    assert "alsa:vc4hdmi0" not in ctrl.cfg["devices"]
    assert ctrl.cfg["outputs"] == settings.load_defaults()["outputs"]        # no auto-routing
    assert toasts(ctrl) == []                                               # first scan: no toast
    await ctrl.flush_settings()
    assert "usb:08bb:2902@usb1/1-2" in json.loads(paths.SETTINGS.read_text())["values"]["devices"]


@pytest.mark.asyncio
async def test_disconnect_of_a_routed_device_toasts_and_keeps_the_chain(ctrl, tree):
    codec(tree)
    await ctrl.devices.rescan()
    await settle(ctrl)
    cid = "usb:08bb:2902@usb1/1-2"
    await ctrl.set_setting("outputs.extra", {"extra1": {"device": cid, "channels": [0, 1], "trim_db": 0.0, "delay_ms": 0.0, "mute": False}})
    assert {d["id"]: d for d in ctrl.snapshot()["devices"]}[cid]["outputs"] == ["extra1"]
    applied = ctrl._applied
    tree.unplug(2)
    await ctrl.devices.rescan()
    await settle(ctrl)
    assert toasts(ctrl) == ["USB AUDIO CODEC DISCONNECTED"]
    d = {d["id"]: d for d in ctrl.snapshot()["devices"]}[cid]
    assert d["connected"] is False and d["outputs"] == ["extra1"] and d["name"] == "USB Audio CODEC"
    assert ctrl.cfg["outputs"]["extra"]["extra1"]["device"] == cid and ctrl.cfg["devices"][cid]["last_seen"] == "2027-01-15T08:00:00Z"
    assert ctrl._applied == applied and ctrl.camilla.connected        # the DSP chain was not touched
    codec(tree)
    await ctrl.devices.rescan()
    await settle(ctrl)
    assert toasts(ctrl)[-1] == "USB AUDIO CODEC CONNECTED"


@pytest.mark.asyncio
async def test_unrouted_device_disconnect_is_silent(ctrl, tree):
    codec(tree)
    await ctrl.devices.rescan()
    tree.unplug(2)
    await ctrl.devices.rescan()
    await settle(ctrl)
    assert toasts(ctrl) == []
    assert [d["connected"] for d in ctrl.snapshot()["devices"] if d["id"].startswith("usb:")] == [False]


@pytest.mark.asyncio
async def test_primary_entry_is_never_rewritten_by_a_scan(ctrl, tree):
    tree.cards[1] = ("sndrpihifiberry", "simple-card", "snd_rpi_hifiberry_dac8x", "x")
    tree.write_cards()
    await ctrl.devices.rescan()
    await settle(ctrl)
    p = ctrl.cfg["devices"]["alsa:sndrpihifiberry"]
    assert (p["name"], p["channels"], p["role"]) == ("HiFiBerry DAC8x", 8, "primary")
    assert {d["id"]: d for d in ctrl.snapshot()["devices"]}["alsa:sndrpihifiberry"]["connected"] is True
