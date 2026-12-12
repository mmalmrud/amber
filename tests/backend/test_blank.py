"""Real screen blanking: display.blank_mode `off` turns the sway outputs off (DPMS) on sleep and back on at wake."""
import pytest

from amber import settings
from amber.backend import wm
from amber.backend.camilla import MockCamilla
from amber.backend.controller import Controller
from amber.backend.mpd import MockMpd


def make(known_on=True):
    c = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t")
    c._display_on = True if known_on else None
    c.cfg["display"]["blank_mode"] = "off"       # the shipped default is "dim" until the panel is confirmed; these tests exercise "off"
    return c


async def set_mode(ctrl, mode):
    await ctrl.handle_cmd(None, "settings.set", {"key": "display.blank_mode", "value": mode})


@pytest.mark.asyncio
async def test_desktop_display_runs_swaymsg_output_power(monkeypatch):
    d = wm.Desktop(settings.effective)
    sent = []

    async def fake(self, *args, timeout=5.0):
        sent.append(args)
        return ""
    monkeypatch.setattr(wm.Sway, "msg", fake)
    assert await d.display(False) and await d.display(True)
    assert sent == [("output", "*", "power", "off"), ("output", "*", "power", "on")]


@pytest.mark.asyncio
async def test_off_mode_sleeps_the_outputs_and_wake_turns_them_on(env):
    ctrl = make()
    assert ctrl.cfg["display"]["blank_mode"] == "off"
    await ctrl.dispatch_idle(ctrl.idle.sleep())
    assert ctrl.desktop.calls == [("display", False)]
    await ctrl.dispatch_idle(ctrl.idle.sleep())                     # no change: no second call
    await ctrl.tick()
    assert ctrl.desktop.calls == [("display", False)]
    await ctrl.handle_cmd(None, "display.wake", {})
    assert ctrl.desktop.calls == [("display", False), ("display", True)]
    await ctrl.activity()
    assert len(ctrl.desktop.calls) == 2


@pytest.mark.asyncio
async def test_dim_mode_never_calls_the_desktop_and_switching_restores(env):
    ctrl = make()
    await set_mode(ctrl, "dim")
    await ctrl.dispatch_idle(ctrl.idle.sleep())
    assert ctrl.idle.power == "off" and ctrl.desktop.calls == []
    await set_mode(ctrl, "off")
    assert ctrl.desktop.calls == [("display", False)]               # already blank: the setting takes effect now
    await set_mode(ctrl, "dim")
    assert ctrl.desktop.calls[-1] == ("display", True)              # never leave the panel dark in dim mode


@pytest.mark.asyncio
async def test_a_failed_call_is_retried_on_the_next_tick(env):
    ctrl = make()
    now = {"t": 100.0}
    ctrl.clock = lambda: now["t"]
    ok = {"v": False}
    orig = ctrl.desktop.display

    async def flaky(on):
        if not ok["v"]:
            raise RuntimeError("no sway")
        return await orig(on)
    ctrl.desktop.display = flaky
    await ctrl.dispatch_idle(ctrl.idle.sleep())
    assert ctrl.desktop.calls == []
    ok["v"] = True
    await ctrl.tick()                                               # still inside the 1 s backoff: no call
    assert ctrl.desktop.calls == []
    now["t"] += 1.1
    await ctrl.tick()
    assert ctrl.desktop.calls == [("display", False)]


@pytest.mark.asyncio
async def test_standby_blanks_and_playback_wakes(env):
    ctrl = make()
    await ctrl.dispatch_idle(ctrl.idle.enter_standby())
    assert ctrl.desktop.calls == [("display", False)]
    await ctrl.dispatch_idle(ctrl.idle.set_playing(True))
    assert ctrl.desktop.calls == [("display", False), ("display", True)]


@pytest.mark.asyncio
async def test_idle_timer_blanks_through_tick(env):
    ctrl = make()
    t = {"now": 1000.0}
    ctrl.clock = ctrl.idle.clock = lambda: t["now"]
    ctrl.idle.activity()
    t["now"] += 11 * 60
    await ctrl.tick()
    assert ctrl.idle.power == "off" and ctrl.desktop.calls == [("display", False)]


@pytest.mark.asyncio
async def test_a_fresh_backend_powers_the_outputs_on_at_the_first_tick_or_touch(env):
    ctrl = make(known_on=False)
    await ctrl.tick()                                   # unknown state at start: sway is told once (a restart may find them off)
    assert ctrl.desktop.calls == [("display", True)]
    ctrl = make(known_on=False)
    await ctrl.handle_cmd(None, "display.wake", {})
    assert ctrl.desktop.calls == [("display", True)]


@pytest.mark.asyncio
async def test_stop_powers_the_outputs_on(env):
    ctrl = make()
    await ctrl.dispatch_idle(ctrl.idle.sleep())
    assert ctrl.desktop.calls == [("display", False)]
    await ctrl.stop()
    assert ctrl.desktop.calls == [("display", False), ("display", True)]


def test_shipped_default_is_dim():
    c = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t")
    assert c.cfg["display"]["blank_mode"] == "dim"
