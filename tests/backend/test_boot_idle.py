"""UX2-42: the panel boots fully on and the dim / off / standby clocks start at boot, not when the backend process built the idle machine."""
import pytest

from test_controller import ctrl  # noqa: F401  (fixture: Controller with a fake clock)

pytestmark = pytest.mark.asyncio


async def test_start_restarts_the_idle_clocks(ctrl):
    clock = ctrl.test_clock
    clock.t += 5 * 60                                    # the startup steps before the tick loop took minutes
    await ctrl.start()
    try:
        await ctrl.tick()
        assert ctrl.snapshot()["display"]["power"] == "on"            # not dimmed at the first tick
        clock.t += 3 * 60
        await ctrl.tick()
        assert ctrl.snapshot()["display"]["power"] == "dim"           # the timers do run, from boot
    finally:
        await ctrl.stop()


async def test_first_shell_ready_wakes_a_dimmed_panel_and_restarts_the_clocks(ctrl):
    clock = ctrl.test_clock
    clock.t += 3 * 60
    await ctrl.tick()
    assert ctrl.snapshot()["display"]["power"] == "dim"
    await ctrl._dispatch(None, "shell.ready", {})
    assert ctrl.snapshot()["display"]["power"] == "on"
    clock.t += 1 * 60
    await ctrl.tick()
    assert ctrl.snapshot()["display"]["power"] == "on"


async def test_shell_ready_does_not_wake_standby_or_an_off_screen(ctrl):
    await ctrl.dispatch_idle(ctrl.idle.enter_standby())
    await ctrl._dispatch(None, "shell.ready", {})
    assert ctrl.snapshot()["standby"] and ctrl.snapshot()["display"]["power"] == "off"
