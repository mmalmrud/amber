"""BridgeManager with a fake systemd: start/stop on hot-plug, restart on a config change, status, ports, files."""
import pytest

from amber import camilla_gen as g
from amber import settings
from amber.backend.bridges import BridgeManager, unit_name

pytestmark = pytest.mark.asyncio

DAC = "alsa:sndrpihifiberry"
CODEC = "usb:08bb:2902@usb1/1-2"
PUNIT = "amber-bridge@alsa-sndrpihifiberry.service"
OTHER = "usb:1234:abcd:SER1"


class FakeSystemd:
    def __init__(self):
        self.calls = []
        self.units = {}                       # unit -> {"active", "sub", "restarts"}
        self.xrun_count = 0

    async def start(self, unit):
        self.calls.append(("start", unit))
        self.units[unit] = {"active": "active", "sub": "running", "restarts": 0}
        return True

    async def restart(self, unit):
        self.calls.append(("restart", unit))
        self.units[unit] = {"active": "active", "sub": "running", "restarts": 0}
        return True

    async def stop(self, unit):
        self.calls.append(("stop", unit))
        self.units.pop(unit, None)
        return True

    async def show(self, unit):
        return self.units.get(unit, {"active": "inactive", "sub": "dead", "restarts": 0})

    async def xruns(self, unit, since):
        return self.xrun_count


def card(rates=(32000, 44100, 48000), formats=("S16_LE",), card_id="CODEC", name="USB Audio CODEC"):
    return {"name": name, "card_id": card_id, "channels": 2, "rates": list(rates), "formats": list(formats),
            "role": "extra", "last_seen": None, "kind": "usb"}


@pytest.fixture
def cfg(env):
    c = settings.effective()
    c["hardware"]["dac_present"] = True
    c["devices"][CODEC] = card()
    c["outputs"]["extra"] = {"rear": {"device": CODEC, "channels": [0, 1], "trim_db": 0.0, "delay_ms": 0.0, "mute": False}}
    return c


def P(cfg):
    return g.bridge_plans(cfg, set(g.extra_devices(cfg)))


@pytest.fixture
def mgr(tmp_path):
    state = {"probe": {"state": "running", "buffer_level": 1500, "rate_adjust": 1.00002, "load": 0.01, "clipped": 0}}
    m = BridgeManager(FakeSystemd(), directory=tmp_path / "gen", probe=None, wall=lambda: 5000.0)

    async def probe(port):
        return state["probe"]
    m.probe = probe
    m.state = state
    m.settle_s = 0.0
    m.changes = 0
    m.on_change = lambda: setattr(m, "changes", m.changes + 1)
    return m


async def test_bridge_starts_for_a_connected_mapped_card(cfg, mgr, tmp_path):
    plans = P(cfg)
    await mgr.sync(plans, {CODEC, DAC})
    unit = unit_name("usb-08bb-2902-usb1-1-2")
    assert unit == "amber-bridge@usb-08bb-2902-usb1-1-2.service"
    assert mgr.systemd.calls == [("start", PUNIT), ("start", unit)]          # leg 0 (the primary) first
    gen = tmp_path / "gen"
    env = (gen / "bridge-usb-08bb-2902-usb1-1-2.env").read_text()
    assert env.startswith("AMBER_BRIDGE_PORT=1242\n") and "AMBER_BRIDGE_CAPTURE=amber_multi_leg_" in env and "_1_44100_" in env
    assert "AMBER_BRIDGE_CAPTURE=amber_multi_leg_" in (gen / "bridge-alsa-sndrpihifiberry.env").read_text()
    assert mgr.status(CODEC)["state"] == "starting"
    await mgr.poll()
    s = mgr.status(CODEC)
    assert (s["state"], s["rate"], s["xruns"], s["restarts"], s["buffer_level"], s["unit"]) == ("running", 44100, 0, 0, 1500, unit)


async def test_same_plan_again_does_nothing(cfg, mgr):
    plans = P(cfg)
    await mgr.sync(plans, {CODEC, DAC})
    await mgr.sync(plans, {CODEC, DAC})
    assert [c[0] for c in mgr.systemd.calls] == ["start", "start"]


async def test_card_absent_means_no_bridge_and_unplug_stops_it(cfg, mgr):
    plans = P(cfg)
    await mgr.sync(plans, {DAC}, {CODEC})
    assert mgr.systemd.calls == [("start", PUNIT)]                      # only the primary's bridge: the card is not there
    assert mgr.status(CODEC) == {"unit": None, "rate": None, "state": "stopped", "reason": "disconnected"}
    await mgr.sync(plans, {CODEC, DAC}, {CODEC})
    assert [c[0] for c in mgr.systemd.calls] == ["start", "start"]
    await mgr.sync(plans, {DAC}, {CODEC})                              # unplugged: the card's bridge stops, the primary's runs on
    assert mgr.systemd.calls[-1] == ("stop", unit_name("usb-08bb-2902-usb1-1-2"))
    assert mgr.status(CODEC)["state"] == "stopped" and mgr.status(CODEC)["reason"] == "disconnected"
    assert mgr.status(DAC)["unit"] == PUNIT
    await mgr.sync(plans, {CODEC, DAC}, {CODEC})                       # and back
    assert [c[0] for c in mgr.systemd.calls] == ["start", "start", "stop", "start"]


async def test_removing_the_mapping_stops_every_bridge(cfg, mgr):
    await mgr.sync(P(cfg), {CODEC, DAC})
    await mgr.sync([], {CODEC, DAC})
    assert [c[0] for c in mgr.systemd.calls[-2:]] == ["stop", "stop"] and mgr.status(CODEC) is None and mgr.status(DAC) is None


async def test_a_changed_card_rate_restarts_only_that_bridge_and_rewrites_the_config(cfg, mgr, tmp_path):
    await mgr.sync(P(cfg), {CODEC, DAC})
    cfg["devices"][CODEC] = card(rates=(48000,))
    await mgr.sync(P(cfg), {CODEC, DAC})
    assert mgr.systemd.calls[2:] == [("restart", unit_name("usb-08bb-2902-usb1-1-2"))]
    assert "capture_samplerate: 44100" in (tmp_path / "gen" / "bridge-usb-08bb-2902-usb1-1-2.yml").read_text()
    assert mgr.started[CODEC] == 5000.0


async def test_reopened_legs_restart_every_bridge(cfg, mgr):
    await mgr.sync(P(cfg), {CODEC, DAC})
    await mgr.sync(P(cfg), {CODEC, DAC}, restart=True)
    assert [c[0] for c in mgr.systemd.calls] == ["start", "start", "restart", "restart"]


async def test_ports_are_unique_and_stable(cfg, mgr, tmp_path):
    cfg["devices"][OTHER] = card(card_id="Other", name="Other")
    cfg["outputs"]["extra"]["aux"] = {"device": OTHER, "channels": [0, 1], "trim_db": 0.0, "delay_ms": 0.0, "mute": False}
    plans = P(cfg)
    await mgr.sync(plans, {CODEC, OTHER, DAC})
    assert sorted(mgr.ports.values()) == [1241, 1242, 1243]
    first = dict(mgr.ports)
    await mgr.sync([p for p in plans if p.device != OTHER], {CODEC, OTHER, DAC})
    await mgr.sync(plans, {CODEC, OTHER, DAC})
    assert mgr.ports == first
    # a fresh manager (backend restart) keeps the port of an existing .env
    m2 = BridgeManager(FakeSystemd(), directory=tmp_path / "gen")
    assert m2._port_for(next(p for p in plans if p.device == CODEC)) == first[CODEC]


async def test_dead_unit_is_an_error_and_xruns_are_reported(cfg, mgr):
    await mgr.sync(P(cfg), {CODEC, DAC})
    unit = unit_name("usb-08bb-2902-usb1-1-2")
    mgr.systemd.units[unit] = {"active": "activating", "sub": "auto-restart", "restarts": 3}
    mgr.systemd.xrun_count = 2
    await mgr.poll()
    s = mgr.status(CODEC)
    assert (s["state"], s["restarts"], s["xruns"]) == ("error", 3, 2)
    assert mgr.status(DAC)["state"] == "running"                       # the other bridges are independent
    mgr.systemd.units[unit] = {"active": "active", "sub": "running", "restarts": 3}
    await mgr.poll()
    assert mgr.status(CODEC)["state"] == "running"


async def test_probe_failure_while_active_is_starting_not_running(cfg, mgr):
    await mgr.sync(P(cfg), {CODEC, DAC})
    mgr.state["probe"] = None
    await mgr.poll()
    assert mgr.status(CODEC)["state"] == "starting"


async def test_wait_running_returns_when_all_bridges_run(cfg, mgr):
    mgr.settle_s = 0.3
    await mgr.sync(P(cfg), {CODEC, DAC})
    assert await mgr.wait_running(0.2) is True
    mgr.state["probe"] = None
    assert await mgr.wait_running(0.2) is False


async def test_status_of_a_device_without_bridge_is_none(mgr):
    assert mgr.status("alsa:sndrpihifiberry") is None


async def test_stop_all(cfg, mgr):
    await mgr.sync(P(cfg), {CODEC, DAC})
    await mgr.stop_all()
    assert [c[0] for c in mgr.systemd.calls[-2:]] == ["stop", "stop"] and mgr.plans == {}


async def test_a_stalled_bridge_is_restarted_after_a_few_polls(cfg, mgr):
    t = {"now": 5000.0}
    mgr.wall = lambda: t["now"]
    await mgr.sync(P(cfg), {CODEC, DAC})
    mgr.state["probe"] = {"state": "stalled", "buffer_level": 0, "rate_adjust": 1.0, "load": 0.0, "clipped": 0}
    t["now"] += 20
    for _ in range(2):
        await mgr.poll()
    assert [c[0] for c in mgr.systemd.calls] == ["start", "start"]
    await mgr.poll()
    assert [c[0] for c in mgr.systemd.calls][2:] == ["restart", "restart"]


async def test_a_unit_stopped_from_outside_is_restarted_while_its_card_is_planned(cfg, mgr):
    t = {"now": 5000.0}
    mgr.wall = lambda: t["now"]
    await mgr.sync(P(cfg), {CODEC, DAC})
    unit = unit_name("usb-08bb-2902-usb1-1-2")
    del mgr.systemd.units[unit]                                          # systemctl stop from a shell
    t["now"] += 20
    for _ in range(2):
        await mgr.poll()
    assert mgr.status(CODEC)["state"] == "error"
    assert ("restart", unit) not in mgr.systemd.calls
    await mgr.poll()
    assert ("restart", unit) in mgr.systemd.calls
    await mgr.poll()
    assert mgr.status(CODEC)["state"] == "running"


async def test_a_unit_that_is_already_up_when_the_manager_first_syncs_is_restarted_to_read_the_new_files(cfg, mgr):
    for unit in (PUNIT, unit_name("usb-08bb-2902-usb1-1-2")):        # started by the installer, with the files of the previous version
        mgr.systemd.units[unit] = {"active": "active", "sub": "running", "restarts": 0}
    await mgr.sync(P(cfg), {CODEC, DAC})
    assert mgr.systemd.calls == [("restart", PUNIT), ("restart", unit_name("usb-08bb-2902-usb1-1-2"))]


async def test_a_bridge_that_keeps_underrunning_is_restarted(cfg, mgr):
    await mgr.sync(P(cfg), {CODEC, DAC})
    unit = unit_name("usb-08bb-2902-usb1-1-2")
    t = {"now": 5100.0}
    mgr.wall = lambda: t["now"]
    await mgr.poll()
    for n in (1, 2):                                    # one or two underruns: the card hiccuped, nothing to do
        t["now"] += 5.0
        mgr.systemd.xrun_count = n
        await mgr.poll()
    assert ("restart", unit) not in mgr.systemd.calls
    t["now"] += 5.0
    mgr.systemd.xrun_count = 3                          # three within a minute: the resampler's rate adjust has run away
    await mgr.poll()
    assert ("restart", unit) in mgr.systemd.calls and mgr.started[CODEC] == 5115.0


async def test_underrun_restarts_back_off_and_a_quiet_spell_resets_them(cfg, mgr):
    await mgr.sync(P(cfg), {CODEC, DAC})
    unit = unit_name("usb-08bb-2902-usb1-1-2")
    t = {"now": 5100.0}
    mgr.wall = lambda: t["now"]

    async def burst():                                  # a burst of three underruns inside a minute, then a poll that sees it
        mgr.systemd.xrun_count = 0                      # (a restarted unit's journal starts from zero)
        await mgr.poll()
        t["now"] += 5.0
        mgr.systemd.xrun_count = 3
        await mgr.poll()

    def restarts():
        return mgr.systemd.calls.count(("restart", unit))

    mgr.started[CODEC] = 0.0
    await burst()
    assert restarts() == 1                              # first burst: restart
    t["now"] += 40.0                                    # past the start-up grace
    await burst()
    assert restarts() == 1                              # second burst 45 s later: the backoff (60 s) holds it back
    t["now"] += 40.0
    await burst()
    assert restarts() == 2                              # allowed again, the next wait is 120 s
    assert mgr.xrun_restart_wait(CODEC) > 100
    t["now"] += 700.0                                   # quiet for more than XRUN_QUIET_S
    assert mgr.xrun_restart_wait(CODEC) <= 0
    await burst()
    assert restarts() == 3
    assert mgr._xr_restarts[CODEC][1] == 1              # the count started over


async def test_underruns_in_the_start_up_grace_never_restart(cfg, mgr):
    await mgr.sync(P(cfg), {CODEC, DAC})
    t = {"now": 5100.0}
    mgr.wall = lambda: t["now"]
    mgr.started[CODEC] = mgr.started[DAC] = 5100.0
    await mgr.poll()
    t["now"] += 10.0
    mgr.systemd.xrun_count = 5
    await mgr.poll()
    assert not any(c[0] == "restart" for c in mgr.systemd.calls)


async def test_underrun_restart_wait_is_capped_below_the_quiet_reset(cfg, mgr):
    from amber.backend.bridges import XRUN_BACKOFF_MAX_S, XRUN_QUIET_S
    assert XRUN_BACKOFF_MAX_S < XRUN_QUIET_S             # else the cap could never be reached: the quiet spell would reset first
    mgr.wall = lambda: 1000.0
    mgr._xr_restarts[CODEC] = (1000.0, 8)                # the 8th restart in a row: 60 * 2**7 would be 7680 s
    assert mgr.xrun_restart_wait(CODEC) == XRUN_BACKOFF_MAX_S


async def test_release_changed_stops_only_bridges_whose_leg_settings_changed(cfg, mgr, tmp_path):
    await mgr.sync(P(cfg), present={DAC, CODEC})
    assert await mgr.release_changed(P(cfg)) == []                       # same legs: nothing released
    cfg["audio"]["sample_rate"] = 48000
    gone = await mgr.release_changed(P(cfg))
    assert set(gone) == {DAC, CODEC} and ("stop", unit_name("usb-08bb-2902-usb1-1-2")) in mgr.systemd.calls
    assert not mgr.plans                                                  # sync() starts them again behind the main
    await mgr.sync(P(cfg), present={DAC, CODEC})
    assert ("start", unit_name("usb-08bb-2902-usb1-1-2")) in mgr.systemd.calls
