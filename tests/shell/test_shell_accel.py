"""UX2-16 encoder acceleration: the pure curve (node) and the mock shell (fast/slow turns in a long list and on volume)."""
import json
import pathlib
import shutil
import subprocess

import pytest

pw = pytest.importorskip("playwright.sync_api")
from test_shell_browse import browser, enter_spotify, open_chill, open_page, server  # noqa: E402,F401

ACCEL = pathlib.Path(__file__).resolve().parents[2] / "shell/js/accel.js"


def node(expr):
    if not shutil.which("node"):
        pytest.skip("node not available")
    code = f"import('{ACCEL}').then(m => console.log(JSON.stringify({expr})))"
    return json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)


def test_curve_slow_turns_are_one_step():
    assert node("[m.multiplier(500, m.LIST_CURVE), m.multiplier(130, m.LIST_CURVE), m.multiplier(Infinity, m.LIST_CURVE)]") == [1, 1, 1]
    assert node("m.listSteps(1, 400, 200)") == 1
    assert node("m.volumeSteps(1, 400, 1)") == 1 


def test_curve_fast_turns_grow_and_are_monotonic():
    got = node("[200, 120, 70, 40, 10].map(dt => m.listSteps(1, dt, 200))")
    assert got == [1, 2, 5, 10, 10] or got[0] == 1 and got == sorted(got) and got[-1] == 10


def test_short_lists_never_accelerate():
    assert node("m.listSteps(1, 5, 8)") == 1
    assert node("m.listSteps(1, 5, 30)") == 5


def test_volume_up_is_capped_at_2_db():
    for step_db in (0.25, 0.5, 1, 2, 3):
        for dt in (1, 20, 60, 100):
            n = node(f"m.volumeSteps(1, {dt}, {step_db})")
            assert n >= 1 and (n == 1 or n * step_db <= 2 + 1e-9), (step_db, dt, n)
    assert node("m.volumeSteps(1, 5, 1)") == 2
    assert node("m.volumeSteps(1, 5, 0.25)") == 2                      # the curve is in detents; dB per event stays far below the cap
    assert node("m.volumeSteps(5, 5, 1)") <= 5                        # a batched event is not boosted past the cap either


def test_volume_down_accelerates_more_but_is_capped():
    assert node("m.volumeSteps(-1, 5, 1)") == 6 and node("m.volumeSteps(-1, 5, 3)") == 2    # 6 dB cap at 3 dB steps
    assert node("m.volumeSteps(-1, 400, 1)") == 1


@pytest.fixture()
def page(browser, server):
    pg = open_page(browser, server)
    yield pg
    pg.close()


def turn(pg, delta, count, gap_ms):
    pg.evaluate("([d, n, g]) => new Promise(r => { let i = 0; const t = setInterval(() => { window.amberMock.event('encoder', { delta: d }); if (++i >= n) { clearInterval(t); r(); } }, g); })", [delta, count, gap_ms])


def focus_index(pg):
    return pg.evaluate("[...document.querySelectorAll('.blist .brow')].indexOf(document.querySelector('.blist .brow.focus'))")


def enter_rows(pg):
    pg.keyboard.press("ArrowDown")                                    # enter NAV
    for _ in range(10):                                               # walk (one step at a time) onto the first track row
        pg.keyboard.press("ArrowRight")
        pg.wait_for_timeout(30)
        if focus_index(pg) >= 0:
            return focus_index(pg)
    raise AssertionError("no row focused")


def test_fast_turn_moves_further_than_slow_turn_in_a_long_list(page):
    open_chill(page)                                                  # 60 tracks
    start = enter_rows(page)
    turn(page, 1, 4, 400)                                             # slow: one row per detent
    page.wait_for_timeout(100)
    slow = focus_index(page) - start
    assert slow == 4, slow
    here = focus_index(page)
    turn(page, 1, 4, 10)                                              # fast
    page.wait_for_timeout(100)
    assert focus_index(page) - here > 8
    turn(page, -1, 1, 400)                                            # reversal resets: single row
    page.wait_for_timeout(100)


def test_keyboard_never_accelerates(page):
    open_chill(page)
    start = enter_rows(page)
    for _ in range(6):
        page.keyboard.press("ArrowRight")
    assert focus_index(page) - start == 6


def vol_steps(pg):
    return pg.evaluate("window.amberMock.dev.volCalls.filter(c => c.cmd === 'step').map(c => c.steps)")


def test_volume_slow_one_step_fast_capped_up_more_down(page):
    page.evaluate("window.amberMock.state.volume.db = -40; window.amberMock.dev.volCalls.length = 0;")
    turn(page, 1, 3, 400)
    assert vol_steps(page) == [1, 1, 1]                               # slow: exactly as before
    page.evaluate("window.amberMock.dev.volCalls.length = 0;")
    turn(page, 1, 12, 8)
    up = vol_steps(page)
    assert up and all(1 <= s <= 2 for s in up) and max(up) == 2       # 1 dB step setting: never more than 2 dB per event
    page.evaluate("window.amberMock.dev.volCalls.length = 0;")
    turn(page, -1, 12, 8)
    down = vol_steps(page)
    assert all(-6 <= s <= -1 for s in down) and min(down) < -2        # down accelerates further
