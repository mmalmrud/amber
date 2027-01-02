"""UX2-44: display.encoder_nav. On (default) = today's knob; off = a plain remote (turn = volume, push = play/pause, hold = standby),
no NAV, no cursor, no letter jump, no double push back."""
With it off, sheets and confirm pages are touch-only (decided 2027-01-02): focus.show() / enterNav() are no-ops.
import pathlib

import pytest

pw = pytest.importorskip("playwright.sync_api")
from test_shell_browse import browser, open_chill, open_page, server  # noqa: E402,F401

SHOTS = pathlib.Path(__file__).resolve().parents[2] / ".claude/screens/encnav"


@pytest.fixture(params=["en", "sv"])
def page(request, browser, server):
    pg = open_page(browser, server)
    pg.lang = request.param
    yield pg
    pg.close()


def to_sv(pg):
    if pg.lang == "sv":
        pg.evaluate("import('/js/i18n.js').then(m => m.setLang('sv'))")
        pg.wait_for_timeout(400)


def nav_off(pg, off=True):
    pg.evaluate("v => import('/js/store.js').then(m => { m.store.settings.values.display.encoder_nav = v; m.store.notify('settings'); })", not off)
    pg.wait_for_timeout(100)


def ev(pg, name, **data):
    pg.evaluate("([n, d]) => window.amberMock.event(n, d)", [name, data])
    pg.wait_for_timeout(120)


def spy(pg):
    pg.evaluate("""(() => { const m = window.amberMock; window.__c = [];
        for (const k of ['transport.toggle', 'display.standby', 'volume.step']) { const h = m.handlers[k]; m.handlers[k] = (...a) => { window.__c.push([k, a[0]]); return h ? h(...a) : undefined; }; } })()""")


def calls(pg):
    return pg.evaluate("window.__c")


def test_default_is_on_and_the_setting_row_exists(page):
    assert page.evaluate("import('/js/store.js').then(m => m.store.get('display.encoder_nav'))") is True
    page.click("[data-tab=sys]")
    page.locator(".sysmenu .row").nth(2).click()
    to_sv(page)
    page.wait_for_selector("[data-key='display.encoder_nav']")
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.evaluate("document.querySelector(\"[data-key='display.encoder_nav']\").scrollIntoView({block: 'center'})")
    page.wait_for_timeout(200)
    page.screenshot(path=str(SHOTS / f"after-{page.lang}-setting.png"))
    label = page.locator("[data-key='display.encoder_nav']").inner_text()
    assert ("RATTNAVIGERING" if page.lang == "sv" else "ENCODER NAVIGATION") in label.upper()


def test_on_still_navigates(page):
    page.click("[data-tab=src]")
    ev(page, "encoder_push")
    assert page.inner_text("#st-mode") == "NAV"


def test_off_push_long_and_turn_are_a_plain_remote(page):
    page.click("[data-tab=src]")
    page.wait_for_selector("#view .srow")
    nav_off(page)
    spy(page)
    ev(page, "encoder_push")                                           # a list screen: still no NAV, a push is play/pause
    assert page.locator(".focus").count() == 0 and page.is_hidden("#st-mode")
    assert any(c[0] == "transport.toggle" for c in calls(page))
    ev(page, "encoder", delta=1)
    assert any(c[0] == "volume.step" and c[1]["steps"] >= 1 for c in calls(page))
    assert page.locator(".focus").count() == 0
    ev(page, "encoder_long")
    assert any(c[0] == "display.standby" for c in calls(page))
    assert page.locator(".focus").count() == 0 and page.is_hidden("#st-mode")


def test_off_turn_keeps_the_accel_cap(page):
    nav_off(page)
    page.evaluate("window.amberMock.state.volume.db = -40; window.amberMock.dev.volCalls.length = 0;")
    for _ in range(12):
        page.evaluate("window.amberMock.event('encoder', { delta: 1 })")
        page.wait_for_timeout(8)
    steps = page.evaluate("window.amberMock.dev.volCalls.filter(c => c.cmd === 'step').map(c => c.steps)")
    assert steps and all(1 <= s <= 2 for s in steps) and max(steps) == 2      # up: never more than 2 dB per event


def test_off_has_no_letter_jump_or_double_push_back(page):
    open_chill(page)
    nav_off(page)
    ev(page, "encoder_long")
    assert page.locator(".letterjump:visible").count() == 0 and page.locator(".bdetail").count() == 1
    page.evaluate("window.amberMock.event('encoder_push', {}); setTimeout(() => window.amberMock.event('encoder_push', {}), 100)")
    page.wait_for_timeout(400)
    assert page.locator(".bdetail").count() == 1


def test_turning_it_off_ends_a_running_nav_and_on_restores_it(page):
    page.click("[data-tab=src]")
    ev(page, "encoder_push")
    assert page.inner_text("#st-mode") == "NAV"
    nav_off(page)
    ev(page, "encoder", delta=1)                                       # the next input drops the cursor
    assert page.locator("#view .focus").count() == 0
    nav_off(page, False)
    ev(page, "encoder_push")
    assert page.inner_text("#st-mode") == "NAV"


def test_off_input_that_only_wakes_does_nothing_else(page):
    nav_off(page)
    spy(page)
    page.evaluate("window.amberMock.event('wake', {})")
    ev(page, "encoder_push")
    ev(page, "encoder_long")
    assert not [c for c in calls(page) if c[0] in ("transport.toggle", "display.standby")]
