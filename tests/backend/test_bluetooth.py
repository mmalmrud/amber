import asyncio

import pytest

from amber.backend import bluetooth as bt
from amber.backend.bluetooth import (ADAPTER, AGENT_PATH, DEVICE, PLAYER, TRANSPORT, AgentRejected,
                                     BluetoothService, BluezBus, MockBluetooth, addr_of, unwrap)

pytestmark = pytest.mark.asyncio

HCI = "/org/bluez/hci0"
PHONE = HCI + "/dev_AA_BB_CC_DD_EE_01"
PHONE2 = HCI + "/dev_AA_BB_CC_DD_EE_02"
A2DP_SINK = "0000110b-0000-1000-8000-00805f9b34fb"
HFP = "0000111e-0000-1000-8000-00805f9b34fb"


class FakeBus(BluezBus):
    def __init__(self, objects=None):
        self.objects = objects if objects is not None else {HCI: {ADAPTER: {"Powered": False, "Alias": "x"}}}
        self.handler = None
        self.connected = False
        self.connect_error = None          # raise this from connect()/get_managed_objects()
        self.calls = []                    # (path, iface, method, args)
        self.sets = []                     # (path, iface, prop, value)
        self.exported = []
        self.fail = {}                     # method / prop name -> exception
        self.log = []                      # every set/call in order
        self.props = {}

    def subscribe(self, handler):
        self.handler = handler

    async def connect(self):
        if self.connect_error:
            raise self.connect_error
        self.connected = True

    async def close(self):
        self.connected = False

    async def get_managed_objects(self):
        if self.connect_error:
            raise self.connect_error
        return self.objects

    async def get_property(self, path, iface, prop):
        return self.props.get((path, iface, prop), self.objects.get(path, {}).get(iface, {}).get(prop))

    async def set_property(self, path, iface, prop, value, signature):
        if prop in self.fail:
            raise self.fail[prop]
        self.sets.append((path, iface, prop, value))
        self.log.append(prop)
        self.objects.setdefault(path, {}).setdefault(iface, {})[prop] = value

    async def call(self, path, iface, method, signature="", *args):
        if method in self.fail:
            raise self.fail[method]
        self.calls.append((path, iface, method, args))
        self.log.append(method)

    async def export_agent(self, path, handler):
        self.exported.append((path, handler))

    def emit(self, *ev):
        self.handler(*ev)

    def last(self, prop):
        return [v for (_, _, p, v) in self.sets if p == prop][-1]

    def methods(self):
        return [c[2] for c in self.calls]


def device(addr="AA:BB:CC:DD:EE:01", name="Phone", paired=True, connected=False, trusted=True):
    return {DEVICE: {"Address": addr, "Alias": name, "Paired": paired, "Connected": connected, "Trusted": trusted}}


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def make(bus=None, cfg=None, **kw):
    bus = bus or FakeBus()
    changes = []
    cfg = {"bluetooth": {"device_name": "Amber", "pair_window_s": 120}} if cfg is None else cfg
    svc = BluetoothService(bus, cfg, lambda: changes.append(1), clock=Clock(),
                           backoff_start=0.01, backoff_max=0.04, **kw)
    return svc, bus, changes


async def started(objects=None, cfg=None):
    bus = FakeBus(objects)
    svc, bus, changes = make(bus, cfg)
    await svc.start()
    return svc, bus, changes


async def stopped(svc):
    await svc.stop()


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


# ---------------------------------------------------------------- start

async def test_start_sets_up_adapter_and_agent_and_derives_state():
    svc, bus, _ = await started({HCI: {ADAPTER: {"Powered": False, "Discoverable": True}},
                                  PHONE: device(connected=True),
                                  PHONE2: device("AA:BB:CC:DD:EE:02", "Tablet", connected=False),
                                  HCI + "/dev_ZZ": device("ZZ:00:00:00:00:00", "Stranger", paired=False)})
    snap = svc.snapshot()
    assert snap["available"] and snap["connected"] and not snap["playing"]
    assert [d["name"] for d in snap["devices"]] == ["Phone", "Tablet"]      # unpaired strangers hidden
    assert bus.last("Powered") is True and bus.last("Alias") == "Amber"
    assert bus.last("Discoverable") is False and bus.last("Pairable") is False   # stale window closed
    assert bus.exported == [(AGENT_PATH, svc)]
    assert [(c[2], c[3]) for c in bus.calls] == [("RegisterAgent", (AGENT_PATH, "DisplayYesNo")),
                                                 ("RequestDefaultAgent", (AGENT_PATH,))]
    await stopped(svc)


async def test_window_closed_after_agent_registration():
    # bluez 5.82 leaves the adapter Pairable after RegisterAgent: closing must come last
    svc, bus, _ = await started()
    assert bus.log.index("RequestDefaultAgent") < max(i for i, x in enumerate(bus.log) if x == "Pairable")
    assert bus.log[-2:] == ["Discoverable", "Pairable"]
    await stopped(svc)


async def test_snapshot_shape_exact_when_idle():
    svc, bus, _ = await started()
    assert svc.snapshot() == {"available": True, "pairing": {"active": False, "until": None}, "confirm": None,
                              "devices": [], "connected": False, "playing": False, "player": None}
    await stopped(svc)


async def test_alias_follows_setting_and_apply_settings():
    cfg = {"bluetooth": {"device_name": "Living room"}}
    svc, bus, _ = await started(cfg=cfg)
    assert bus.last("Alias") == "Living room"
    cfg["bluetooth"]["device_name"] = "Den"
    await svc.apply_settings()
    assert bus.last("Alias") == "Den"
    await stopped(svc)


async def test_register_agent_already_exists_is_fine():
    bus = FakeBus()
    bus.fail["RegisterAgent"] = RuntimeError("org.bluez.Error.AlreadyExists")
    svc, bus, _ = make(bus)
    await svc.start()
    assert svc.snapshot()["available"]
    await stopped(svc)


async def test_quiet_and_unavailable_when_bluez_absent_then_recovers():
    bus = FakeBus()
    bus.connect_error = RuntimeError("ServiceUnknown")
    svc, bus, changes = make(bus)
    await svc.start()
    s = svc.snapshot()
    assert s["available"] is False and s["devices"] == [] and s["player"] is None
    assert await svc.pair_start() is None and await svc.connect("AA") is False
    assert await svc.play() is False and await svc.forget("AA") is False
    bus.connect_error = None
    for _ in range(100):
        await asyncio.sleep(0.01)
        if svc.snapshot()["available"]:
            break
    assert svc.snapshot()["available"]
    await stopped(svc)


async def test_no_adapter_is_unavailable():
    svc, bus, _ = await started({})
    assert not svc.snapshot()["available"]
    await stopped(svc)


async def test_bluetoothd_restart_reregisters_agent_and_rederives_state():
    svc, bus, changes = await started({HCI: {ADAPTER: {}}, PHONE: device(connected=True)})
    assert svc.snapshot()["connected"]
    bus.objects = {HCI: {ADAPTER: {}}, PHONE: device(connected=False)}      # what the new bluetoothd says
    bus.emit("owner", ":1.99")
    for _ in range(100):
        await asyncio.sleep(0.01)
        if bus.methods().count("RegisterAgent") == 2:
            break
    s = svc.snapshot()
    assert s["available"] and not s["connected"] and len(s["devices"]) == 1
    assert bus.methods().count("RegisterAgent") == 2 and bus.methods().count("RequestDefaultAgent") == 2
    assert len(bus.exported) == 2
    await stopped(svc)


async def test_bluetoothd_gone_then_back_with_backoff():
    svc, bus, _ = await started()
    bus.connect_error = RuntimeError("ServiceUnknown")
    bus.emit("owner", "")
    await asyncio.sleep(0.1)
    assert not svc.snapshot()["available"]
    bus.connect_error = None
    bus.emit("owner", ":1.5")                       # wakes the backoff sleep
    for _ in range(100):
        await asyncio.sleep(0.01)
        if svc.snapshot()["available"]:
            break
    assert svc.snapshot()["available"]
    await stopped(svc)


async def test_bus_disconnect_recovers():
    svc, bus, _ = await started()
    bus.emit("disconnected")
    for _ in range(100):
        await asyncio.sleep(0.01)
        if bus.methods().count("RegisterAgent") == 2:
            break
    assert bus.methods().count("RegisterAgent") == 2 and svc.snapshot()["available"]
    await stopped(svc)


async def test_adapter_removed_triggers_resetup():
    svc, bus, _ = await started()
    del bus.objects[HCI]
    bus.emit("removed", HCI, [ADAPTER])
    await asyncio.sleep(0.05)
    assert not svc.snapshot()["available"]
    bus.objects[HCI] = {ADAPTER: {}}
    for _ in range(100):
        await asyncio.sleep(0.01)
        if svc.snapshot()["available"]:
            break
    assert svc.snapshot()["available"]
    await stopped(svc)


# ---------------------------------------------------------------- pairing window

async def test_pair_start_opens_window_and_times_out():
    svc, bus, changes = await started()
    until = await svc.pair_start(0.05)
    assert until == 1000.05 and svc.until == until
    assert [v for (_, _, p, v) in bus.sets if p == "Discoverable"][-1] is True
    assert [v for (_, _, p, v) in bus.sets if p == "Pairable"][-1] is True
    assert svc.snapshot()["pairing"] == {"active": True, "until": until}
    n = len(changes)
    await asyncio.sleep(0.15)
    assert svc.until is None and bus.last("Pairable") is False and bus.last("Discoverable") is False
    assert not svc.snapshot()["pairing"]["active"] and len(changes) > n
    await stopped(svc)


async def test_pair_start_defaults_to_setting_and_cancel_closes():
    svc, bus, _ = await started(cfg={"bluetooth": {"pair_window_s": 45}})
    assert await svc.pair_start() == 1045.0
    await svc.pair_cancel()
    assert svc.until is None and bus.last("Discoverable") is False and bus.last("Pairable") is False
    assert svc._pair_timer is None
    await stopped(svc)


async def test_pair_start_sets_adapter_timeouts_to_zero_so_our_timer_rules():
    svc, bus, _ = await started()
    await svc.pair_start(30)
    assert ("DiscoverableTimeout", 0) in [(p, v) for (_, _, p, v) in bus.sets]
    await stopped(svc)


async def test_pair_start_again_extends_without_two_timers():
    svc, bus, _ = await started()
    await svc.pair_start(0.05)
    svc._clock.t = 1100.0
    u = await svc.pair_start(0.2)
    assert u == 1100.2
    await asyncio.sleep(0.1)
    assert svc.until is not None            # the first timer was replaced
    await svc.pair_cancel()
    await stopped(svc)


async def test_pair_start_failure_closes_and_returns_none():
    svc, bus, _ = await started()
    bus.fail["Pairable"] = RuntimeError("nope")
    assert await svc.pair_start(10) is None and svc.until is None
    await stopped(svc)


async def test_first_successful_pairing_trusts_device_and_closes_window():
    objs = {HCI: {ADAPTER: {}}, PHONE: device(paired=False, trusted=False)}
    svc, bus, changes = await started(objs)
    await svc.pair_start(60)
    bus.emit("changed", PHONE, DEVICE, {"Paired": True})
    await svc.wait_idle()
    assert (PHONE, DEVICE, "Trusted", True) in bus.sets
    assert svc.until is None and bus.last("Pairable") is False
    d = svc.snapshot()["devices"]
    assert d == [{"addr": "AA:BB:CC:DD:EE:01", "name": "Phone", "paired": True, "connected": False, "trusted": True}]
    await stopped(svc)


async def test_new_device_object_then_pairing_is_handled():
    svc, bus, _ = await started()
    await svc.pair_start(60)
    bus.emit("added", PHONE, device(paired=False, trusted=False))
    assert svc.devices() == []
    bus.emit("changed", PHONE, DEVICE, {"Paired": True})
    await svc.wait_idle()
    assert svc.until is None and svc.devices()[0]["trusted"]
    await stopped(svc)


async def test_pairing_outside_window_is_not_trusted_by_us():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device(paired=False, trusted=False)})
    bus.emit("changed", PHONE, DEVICE, {"Paired": True})
    await svc.wait_idle()
    assert not any(p == "Trusted" for (_, _, p, _) in bus.sets)
    await stopped(svc)


# ---------------------------------------------------------------- agent

async def test_agent_rejects_when_window_closed():
    svc, bus, _ = await started()
    for coro in (svc.agent_request_confirmation(PHONE, 123456), svc.agent_request_authorization(PHONE)):
        with pytest.raises(AgentRejected):
            await coro
    await stopped(svc)


async def test_agent_accepts_during_window():
    svc, bus, _ = await started()
    await svc.pair_start(60)
    task = asyncio.ensure_future(svc.agent_request_confirmation(PHONE, 123456))
    await settle()
    assert svc.pair_confirm(True)                     # numeric comparison waits for the user (test_bluetooth_confirm.py)
    await task
    await svc.agent_request_authorization(PHONE2)
    await stopped(svc)


async def test_agent_pin_and_passkey_rejected():
    svc, bus, _ = await started()
    await svc.pair_start(60)
    for coro in (svc.agent_request_pin_code(PHONE), svc.agent_request_passkey(PHONE),
                 svc.agent_display_passkey(PHONE, 1, 0), svc.agent_display_pin_code(PHONE, "0000")):
        with pytest.raises(AgentRejected):
            await coro
    await stopped(svc)


async def test_agent_cancel_and_release_are_quiet():
    svc, bus, _ = await started()
    await svc.agent_cancel()
    await svc.agent_release()
    assert svc._agent_registered is False
    await stopped(svc)


async def test_authorize_service_trusted_device_audio_uuids_only():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device(trusted=True)})
    for uuid in (A2DP_SINK, A2DP_SINK.upper(), "0000110e-0000-1000-8000-00805f9b34fb",
                 "0000110c-0000-1000-8000-00805f9b34fb"):
        await svc.agent_authorize_service(PHONE, uuid)
    with pytest.raises(AgentRejected):
        await svc.agent_authorize_service(PHONE, HFP)
    await stopped(svc)


async def test_authorize_service_untrusted_rejected_unless_pairing():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device(trusted=False)})
    with pytest.raises(AgentRejected):
        await svc.agent_authorize_service(PHONE, A2DP_SINK)
    await svc.pair_start(60)
    await svc.agent_request_authorization(PHONE)
    await svc.agent_authorize_service(PHONE, A2DP_SINK)
    await stopped(svc)


async def test_authorize_service_asks_bluez_when_cache_is_stale():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device(trusted=False)})
    bus.props[(PHONE, DEVICE, "Trusted")] = True
    await svc.agent_authorize_service(PHONE, A2DP_SINK)
    await stopped(svc)


# ---------------------------------------------------------------- devices and actions

async def test_connect_disconnect_forget():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device()})
    assert await svc.connect("aa:bb:cc:dd:ee:01")
    assert await svc.disconnect("AA:BB:CC:DD:EE:01")
    assert await svc.forget("AA:BB:CC:DD:EE:01")
    assert [(c[0], c[2], c[3]) for c in bus.calls[2:]] == [(PHONE, "Connect", ()), (PHONE, "Disconnect", ()),
                                                           (HCI, "RemoveDevice", (PHONE,))]
    assert svc.devices() == []
    assert not await svc.connect("11:22:33:44:55:66") and not await svc.forget("11:22:33:44:55:66")
    await stopped(svc)


async def test_connect_error_returns_false():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device()})
    bus.fail["Connect"] = RuntimeError("le-connection-abort-by-local")
    assert await svc.connect("AA:BB:CC:DD:EE:01") is False
    bus.fail["RemoveDevice"] = RuntimeError("x")
    assert await svc.forget("AA:BB:CC:DD:EE:01") is False and len(svc.devices()) == 1
    await stopped(svc)


async def test_connected_follows_signals_and_notifies_once_per_change():
    svc, bus, changes = await started({HCI: {ADAPTER: {}}, PHONE: device()})
    n = len(changes)
    bus.emit("changed", PHONE, DEVICE, {"RSSI": -50})                 # irrelevant: no notification
    assert len(changes) == n
    bus.emit("changed", PHONE, DEVICE, {"Connected": True})
    assert svc.snapshot()["connected"] and len(changes) == n + 1
    bus.emit("changed", PHONE, DEVICE, {"Connected": True})
    assert len(changes) == n + 1
    bus.emit("changed", PHONE, DEVICE, {"Alias": "Mikael's phone"})
    assert svc.devices()[0]["name"] == "Mikael's phone"
    bus.emit("removed", PHONE, [DEVICE])
    assert svc.devices() == [] and not svc.snapshot()["connected"]
    await stopped(svc)


async def test_on_change_exception_does_not_break_the_service():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device()})
    svc._on_change = lambda: 1 / 0
    bus.emit("changed", PHONE, DEVICE, {"Connected": True})
    assert svc.snapshot()["connected"]
    await stopped(svc)


# ---------------------------------------------------------------- playback

TRANSPORT_PATH = PHONE + "/fd0"
PLAYER_PATH = PHONE + "/player0"


async def test_playing_follows_transport_state():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device(connected=True),
                                  TRANSPORT_PATH: {TRANSPORT: {"State": "idle"}}})
    assert not svc.snapshot()["playing"]
    bus.emit("changed", TRANSPORT_PATH, TRANSPORT, {"State": "pending"})
    assert not svc.snapshot()["playing"]
    bus.emit("changed", TRANSPORT_PATH, TRANSPORT, {"State": "active"})
    assert svc.snapshot()["playing"]
    bus.emit("removed", TRANSPORT_PATH, [TRANSPORT])
    assert not svc.snapshot()["playing"]
    bus.emit("added", TRANSPORT_PATH, {TRANSPORT: {"State": "active"}})
    assert svc.snapshot()["playing"]
    await stopped(svc)


async def test_player_metadata_from_properties():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device(connected=True)})
    assert svc.snapshot()["player"] is None
    svc._clock.t = 2000.0
    bus.emit("added", PLAYER_PATH, {PLAYER: {
        "Status": "playing", "Position": 12500,
        "Track": {"Title": "So What", "Artist": "Miles Davis", "Album": "Kind of Blue", "Duration": 545000}}})
    assert svc.snapshot()["player"] == {"status": "playing", "title": "So What", "artist": "Miles Davis",
                                        "album": "Kind of Blue", "duration_s": 545.0, "position_s": 12.5,
                                        "updated_at": 2000.0}
    svc._clock.t = 2010.0
    bus.emit("changed", PLAYER_PATH, PLAYER, {"Status": "paused", "Position": 22500})
    p = svc.snapshot()["player"]
    assert p["status"] == "paused" and p["position_s"] == 22.5 and p["updated_at"] == 2010.0
    bus.emit("changed", PLAYER_PATH, PLAYER, {"Track": {"Title": "Freddie Freeloader"}})
    p = svc.snapshot()["player"]
    assert p["title"] == "Freddie Freeloader" and p["artist"] is None and p["duration_s"] is None
    assert p["position_s"] == 0.0                              # new track without a position
    bus.emit("removed", PLAYER_PATH, [PLAYER])
    assert svc.snapshot()["player"] is None
    await stopped(svc)


async def test_player_state_derived_at_start():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device(connected=True),
                                 PLAYER_PATH: {PLAYER: {"Status": "paused", "Track": {"Title": "T"}}}})
    assert svc.snapshot()["player"]["status"] == "paused" and svc.snapshot()["player"]["title"] == "T"
    await stopped(svc)


async def test_position_update_does_not_spam_on_change_but_status_does():
    svc, bus, changes = await started({HCI: {ADAPTER: {}}, PHONE: device(connected=True),
                                      PLAYER_PATH: {PLAYER: {"Status": "playing", "Position": 1000}}})
    n = len(changes)
    svc._clock.t += 5
    bus.emit("changed", PLAYER_PATH, PLAYER, {"Status": "playing"})      # same data, new updated_at only
    assert len(changes) == n
    bus.emit("changed", PLAYER_PATH, PLAYER, {"Status": "paused"})
    assert len(changes) == n + 1
    await stopped(svc)


async def test_transport_controls_go_to_the_active_player():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device(connected=True),
                                 PLAYER_PATH: {PLAYER: {"Status": "playing"}},
                                 PHONE2 + "/player0": {PLAYER: {"Status": "paused"}}})
    assert await svc.pause() and await svc.play() and await svc.next() and await svc.prev()
    assert [(c[0], c[2]) for c in bus.calls[2:]] == [(PLAYER_PATH, m) for m in ("Pause", "Play", "Next", "Previous")]
    await stopped(svc)


async def test_controls_without_player_return_false_and_errors_are_swallowed():
    svc, bus, _ = await started()
    assert not await svc.play()
    bus.emit("added", PLAYER_PATH, {PLAYER: {"Status": "paused"}})
    bus.fail["Play"] = RuntimeError("not supported")
    assert not await svc.play()
    await stopped(svc)


async def test_stop_closes_window_and_unregisters_agent():
    svc, bus, _ = await started()
    await svc.pair_start(60)
    await svc.stop()
    assert svc.until is None and bus.last("Discoverable") is False
    assert "UnregisterAgent" in bus.methods() and not bus.connected


# ---------------------------------------------------------------- helpers and mock

async def test_unwrap_variants_and_addr():
    class V:
        def __init__(self, v):
            self.signature, self.value = "x", v
    assert unwrap({"a": V([V(1), 2]), "b": V({"c": V("d")})}) == {"a": [1, 2], "b": {"c": "d"}}
    assert addr_of("/org/bluez/hci0/dev_aa_bb_cc_dd_ee_ff", {}) == "AA:BB:CC:DD:EE:FF"
    assert addr_of("/x", {"Address": "aa:bb"}) == "AA:BB"


async def test_agent_class_is_buildable_with_dbus_fast():
    pytest.importorskip("dbus_fast")
    bus = bt.DbusFastBus()

    class FakeMessageBus:
        def __init__(self):
            self.exported = {}

        def export(self, path, iface):
            self.exported[path] = iface
    bus._bus = FakeMessageBus()

    class H:
        pass
    await bus.export_agent("/amber/agent", H())
    iface = bus._bus.exported["/amber/agent"]
    assert iface.name == "org.bluez.Agent1"
    sigs = {m.name: (m.in_signature, m.out_signature) for m in iface.introspect().methods}
    assert sigs["RequestConfirmation"] == ("ou", "") and sigs["AuthorizeService"] == ("os", "")
    assert sigs["RequestPinCode"] == ("o", "s") and sigs["RequestPasskey"] == ("o", "u")
    assert sigs["DisplayPasskey"] == ("ouq", "") and sigs["Release"] == ("", "")


async def test_mock_bluetooth_api():
    changes = []
    m = MockBluetooth(lambda: changes.append(1), {"bluetooth": {"pair_window_s": 60}}, clock=Clock())
    await m.start()
    s = m.snapshot()
    assert set(s) == {"available", "pairing", "confirm", "devices", "connected", "playing", "player"}
    assert s["player"] is None and len(s["devices"]) == 1
    assert await m.pair_start() == 1060.0 and m.snapshot()["pairing"]["active"]
    m.simulate_pair()
    assert not m.snapshot()["pairing"]["active"] and len(m.devices()) == 2 and m.snapshot()["connected"]
    assert await m.play() and m.snapshot()["playing"] and m.snapshot()["player"]["status"] == "playing"
    assert await m.pause() and not m.snapshot()["playing"]
    assert await m.disconnect("DD:EE:FF:33:44:55") and not m.snapshot()["connected"]
    assert not await m.play()
    assert await m.forget("DD:EE:FF:33:44:55") and not await m.forget("nope")
    await m.pair_start(0.01)
    await asyncio.sleep(0.05)
    assert m.until is None and changes
    await m.stop()


# ---------------------------------------------------------------- sync: position, play/pause, volume

def pos(svc):
    """The player's position extrapolated to the service clock, the way the shell does."""
    p = svc.snapshot()["player"]
    return p["position_s"] + (svc._clock() - p["updated_at"] if p["status"] == "playing" else 0.0)


async def test_position_reanchor_keeps_the_trajectory_while_playing():
    svc, bus, changes = await started({HCI: {ADAPTER: {}}, PHONE: device(connected=True),
                                       PLAYER_PATH: {PLAYER: {"Status": "playing", "Position": 10000,
                                                              "Track": {"Title": "T", "Duration": 200000}}}})
    t0 = svc._clock.t
    svc._clock.t = t0 + 5
    n = len(changes)
    bus.emit("changed", PLAYER_PATH, PLAYER, {"Shuffle": "off"})        # an unrelated property: used to move updated_at only
    p = svc.snapshot()["player"]
    assert p["position_s"] == pytest.approx(15.0) and p["updated_at"] == t0 + 5
    assert pos(svc) == pytest.approx(15.0)
    assert len(changes) == n                                            # same trajectory: no push to the shell
    svc._clock.t = t0 + 8
    bus.emit("changed", PLAYER_PATH, PLAYER, {"Position": 60000})       # a seek on the phone re-anchors (and is pushed)
    assert pos(svc) == pytest.approx(60.0) and len(changes) == n + 1
    await stopped(svc)


async def test_pause_freezes_the_position_at_the_elapsed_time_and_resume_continues_from_it():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device(connected=True),
                                 PLAYER_PATH: {PLAYER: {"Status": "playing", "Position": 10000}}})
    t0 = svc._clock.t
    svc._clock.t = t0 + 4
    bus.emit("changed", PLAYER_PATH, PLAYER, {"Status": "paused"})      # no Position in the signal (sparse updates)
    assert svc.snapshot()["player"]["position_s"] == pytest.approx(14.0)
    svc._clock.t = t0 + 100
    assert pos(svc) == pytest.approx(14.0)                              # frozen
    bus.emit("changed", PLAYER_PATH, PLAYER, {"Repeat": "off"})
    assert svc.snapshot()["player"]["position_s"] == pytest.approx(14.0)
    bus.emit("changed", PLAYER_PATH, PLAYER, {"Status": "playing"})
    svc._clock.t = t0 + 103
    assert pos(svc) == pytest.approx(17.0)
    await stopped(svc)


async def test_track_change_resets_but_a_late_duration_and_a_repeat_of_the_same_track_do_not():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device(connected=True),
                                 PLAYER_PATH: {PLAYER: {"Status": "playing", "Position": 30000,
                                                        "Track": {"Title": "A", "Artist": "X"}}}})
    assert svc.snapshot()["player"]["duration_s"] is None               # Duration missing: stays None, nothing breaks
    svc._clock.t += 2
    bus.emit("changed", PLAYER_PATH, PLAYER, {"Track": {"Title": "A", "Artist": "X", "Duration": 180000}})
    p = svc.snapshot()["player"]
    assert p["duration_s"] == 180.0 and pos(svc) == pytest.approx(32.0)
    svc._clock.t += 1
    bus.emit("changed", PLAYER_PATH, PLAYER, {"Track": {"Title": "B", "Artist": "X", "Duration": 100000}})
    assert svc.snapshot()["player"]["position_s"] == 0.0 and pos(svc) == pytest.approx(0.0)
    svc._clock.t += 500                                                 # a phone that never reports Position: clamped
    bus.emit("changed", PLAYER_PATH, PLAYER, {"Shuffle": "on"})
    assert svc.snapshot()["player"]["position_s"] == 100.0
    await stopped(svc)


async def test_player_path_change_on_reconnect_follows_the_new_player():
    svc, bus, _ = await started({HCI: {ADAPTER: {}}, PHONE: device(connected=True),
                                 PLAYER_PATH: {PLAYER: {"Status": "paused", "Track": {"Title": "Old"}}}})
    bus.emit("removed", PLAYER_PATH, [PLAYER])
    assert svc.snapshot()["player"] is None and not await svc.play()
    new = PHONE + "/player1"
    svc._clock.t += 30
    bus.emit("added", new, {PLAYER: {"Status": "playing", "Position": 5000, "Track": {"Title": "New"}}})
    assert svc.snapshot()["player"]["title"] == "New" and svc.snapshot()["player"]["position_s"] == 5.0
    assert await svc.pause()
    assert bus.calls[-1][:3] == (new, PLAYER, "Pause")
    # a stale player of a gone device never wins over the connected phone's
    svc._clock.t += 5
    bus.emit("added", PHONE2 + "/player0", {PLAYER: {"Status": "paused", "Track": {"Title": "Ghost"}}})
    assert svc.snapshot()["player"]["title"] == "New"
    await stopped(svc)


async def test_play_pause_show_at_once_and_are_verified_when_the_phone_stays_silent():
    svc, bus, changes = await started({HCI: {ADAPTER: {}}, PHONE: device(connected=True),
                                       PLAYER_PATH: {PLAYER: {"Status": "playing", "Position": 1000}}})
    svc.verify_s = 0.01
    n = len(changes)
    bus.props[(PLAYER_PATH, PLAYER, "Status")] = "playing"              # the phone ignored the Pause
    assert await svc.pause()
    assert svc.snapshot()["player"]["status"] == "paused" and len(changes) == n + 1     # prompt, before any signal
    await asyncio.sleep(0.05)
    assert svc.snapshot()["player"]["status"] == "playing"              # corrected from the real Status
    # the phone does answer: the signal confirms, the verification finds nothing to change
    bus.props[(PLAYER_PATH, PLAYER, "Status")] = "paused"
    assert await svc.pause()
    bus.emit("changed", PLAYER_PATH, PLAYER, {"Status": "paused"})
    await asyncio.sleep(0.05)
    assert svc.snapshot()["player"]["status"] == "paused"
    await stopped(svc)


TVOL = {TRANSPORT: {"State": "active", "Volume": 64}}


async def vol_service(objs=None):
    svc, bus, changes = await started({HCI: {ADAPTER: {}}, PHONE: device(connected=True),
                                       TRANSPORT_PATH: {k: dict(v) for k, v in (objs or TVOL).items()}})
    seen = []
    svc.on_volume = seen.append
    return svc, bus, changes, seen


async def test_volume_phone_changes_are_forwarded_once_after_the_settle_window():
    svc, bus, changes, seen = await vol_service()
    assert svc.volume_supported and svc.volume() == 64
    bus.emit("changed", TRANSPORT_PATH, TRANSPORT, {"Volume": 70})      # right after it appeared: the phone's own report
    assert seen == [] and svc.volume() == 70
    svc._clock.t += 5
    bus.emit("changed", TRANSPORT_PATH, TRANSPORT, {"Volume": 80})
    bus.emit("changed", TRANSPORT_PATH, TRANSPORT, {"Volume": 80})      # repeated value
    assert seen == [80]
    await stopped(svc)


async def test_volume_write_and_its_echo_do_not_come_back():
    svc, bus, _, seen = await vol_service()
    svc._clock.t += 5
    assert await svc.set_volume(100)
    assert bus.sets[-1] == (TRANSPORT_PATH, TRANSPORT, "Volume", 100) and svc.volume() == 100
    bus.emit("changed", TRANSPORT_PATH, TRANSPORT, {"Volume": 100})     # BlueZ echoes our own write
    assert seen == []
    assert await svc.set_volume(100) and len([s for s in bus.sets if s[2] == "Volume"]) == 1   # nothing to write
    svc._clock.t += 1
    bus.emit("changed", TRANSPORT_PATH, TRANSPORT, {"Volume": 90})      # the user then moves the phone slider
    assert seen == [90]
    await stopped(svc)


async def test_volume_unsupported_phone_and_write_errors():
    svc, bus, _, seen = await vol_service({TRANSPORT: {"State": "active"}})
    assert not svc.volume_supported and svc.volume() is None and not await svc.set_volume(50)
    assert not [s for s in bus.sets if s[2] == "Volume"]
    await stopped(svc)
    svc, bus, _, seen = await vol_service()
    bus.fail["Volume"] = RuntimeError("refused")
    assert not await svc.set_volume(10) and svc.volume() == 64
    await stopped(svc)


async def test_volume_transport_appearing_notifies_and_new_transport_has_its_own_settle_window():
    svc, bus, changes = await started({HCI: {ADAPTER: {}}, PHONE: device(connected=True)})
    n = len(changes)
    bus.emit("added", TRANSPORT_PATH, {TRANSPORT: dict(TVOL[TRANSPORT])})
    assert len(changes) == n + 1 and svc.volume_supported                 # the controller learns it can push now
    bus.emit("removed", TRANSPORT_PATH, [TRANSPORT])
    assert not svc.volume_supported and len(changes) == n + 2
    await stopped(svc)
