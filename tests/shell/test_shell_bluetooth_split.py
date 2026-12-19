"""UX2-15: Bluetooth pairing and settings reach each other in one tap, FORGET is a normal button, the countdown shows once, no stale restart note."""
import os
from pathlib import Path

import pytest

from test_shell_bluetooth import browser, open_page, server, to_bt  # noqa: F401

SHOTS = Path(os.environ.get("AMBER_SHOTS", "")) if os.environ.get("AMBER_SHOTS") else None


def set_lang(pg, lang):
    pg.evaluate(f"window.amberMock.settings.values.display.language = '{lang}'; window.amberMock.pushSettings()")
    pg.wait_for_timeout(300)


def shot(pg, name):
    pg.wait_for_timeout(500)
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(SHOTS / f"{name}.png"))


def to_settings(pg):
    pg.click("[data-tab=src]")
    pg.click(".srow:has-text('BLUETOOTH') .edit")


@pytest.fixture(params=["en", "sv"])
def lp(request, browser, server):  # noqa: F811
    pg = open_page(browser, server)
    set_lang(pg, request.param)
    pg.lang = request.param
    yield pg
    pg.close()


def test_pairing_and_settings_reach_each_other(lp):
    to_bt(lp)
    shot(lp, f"after-pair-{lp.lang}")
    lp.click(".btsettings")
    lp.wait_for_selector("[data-key='bluetooth.enabled']")
    shot(lp, f"after-settings-{lp.lang}")
    lp.click(".btpair")
    lp.wait_for_selector(".btscreen")
    assert lp.evaluate("document.querySelector('.btstatus') !== null")
    assert lp.errors == []


def test_settings_has_no_restart_note_or_pair_hint(lp):
    to_bt(lp)
    lp.click(".btsettings")
    lp.wait_for_selector("[data-key='bluetooth.enabled']")
    text = lp.inner_text("#view").upper()
    for bad in ("BACKEND RESTART", "PAIR IN SRC", "BACKEND STARTAS OM", "PARKOPPLA UNDER"):
        assert bad not in text
    assert "LAST STARTED WINS" in text or "SENAST STARTADE" in text
    assert lp.locator(".btpair").count() == 1


def test_forget_is_enabled_styled_and_still_confirms(lp):
    to_bt(lp)
    box = "AA:BB:CC:33:44:55"
    f = lp.locator(f".btforget[data-addr='{box}']")
    assert f.evaluate("e => getComputedStyle(e).opacity") == "1"
    lp.click(f".btforget[data-addr='{box}']")
    assert lp.query_selector(".sheet")
    assert lp.evaluate("window.amberMock.dev.btCalls.filter(c => c.cmd === 'forget').length") == 0
    lp.click(".sheet .btok")
    lp.wait_for_function(f"!document.querySelector(\".btmain[data-addr='{box}']\")")


def test_countdown_once_and_cancel_is_outlined(lp):
    to_bt(lp)
    idle = lp.evaluate("getComputedStyle(document.querySelector('.btpair')).backgroundColor")
    lp.click(".btpair")
    lp.wait_for_function("document.querySelector('.btstatus').textContent.match(/\\d:\\d\\d/)")
    shot(lp, f"after-pairing-{lp.lang}")
    btn = lp.inner_text(".btpair")
    assert ":" not in btn and btn in ("CANCEL", "AVBRYT")
    assert lp.evaluate("document.querySelector('.btpair').className.includes('on')") is False
    assert lp.evaluate("getComputedStyle(document.querySelector('.btpair')).backgroundColor") == idle
    assert lp.locator("#view").inner_text().count(":") >= 1
    import re
    assert len(re.findall(r"\d:\d\d", lp.inner_text("#view"))) == 1


def test_encoder_reaches_both_buttons_and_forget(lp):
    to_bt(lp)
    lp.evaluate("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))")
    seen = []
    for _ in range(8):
        seen.append(lp.evaluate("document.querySelector('.focus')?.className || ''"))
        lp.evaluate("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))")
    joined = " ".join(seen)
    assert "btsettings" in joined and "btpair" in joined and "btforget" in joined
    # activate SETTINGS by keyboard from the top
    lp.evaluate("""() => { const k = n => window.dispatchEvent(new KeyboardEvent('keydown', { key: n, bubbles: true }));
      for (let i = 0; i < 8; i++) k('ArrowUp'); }""")
    for _ in range(8):
        if "btsettings" in lp.evaluate("document.querySelector('.focus')?.className || ''"):
            break
        lp.evaluate("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))")
    lp.evaluate("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))")
    lp.wait_for_selector("[data-key='bluetooth.enabled']")
    assert lp.errors == []


def test_settings_button_fits_the_longer_swedish_label_and_scrollbar_clears_pair(lp):
    to_bt(lp)
    lp.evaluate("document.querySelector('.btsettings').textContent = 'INSTÄLLNINGAR'")      # the sv pair's pending rename of SETTINGS
    b = lp.locator(".btsettings")
    assert b.evaluate("e => e.scrollWidth <= e.clientWidth")
    assert b.bounding_box()["x"] > lp.locator(".bk").bounding_box()["x"] + 124
    lp.click(".btsettings")
    lp.wait_for_selector("[data-key='bluetooth.enabled']")
    lp.wait_for_timeout(300)
    pair = lp.locator(".btsetpair").bounding_box()
    strip = lp.evaluate("(() => { const e = document.querySelector('.sbar, .sbtrack'); return e ? e.getBoundingClientRect().left : 960; })()")
    assert pair["x"] + pair["width"] <= strip
