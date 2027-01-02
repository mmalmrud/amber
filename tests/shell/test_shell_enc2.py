"""UX2-16 remainder: letter jump on a held push, the longer NAV timeout, the double-push shortcut (BACK)."""
import os
import pathlib

import pytest

pw = pytest.importorskip("playwright.sync_api")
from test_shell_browse import browser, enter_spotify, open_chill, open_page, server  # noqa: E402,F401
from test_shell_accel import enter_rows, focus_index  # noqa: E402

SHOTS = pathlib.Path(__file__).resolve().parents[2] / ".claude/screens/enc2"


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


def ev(pg, name, **data):
    pg.evaluate("([n, d]) => window.amberMock.event(n, d)", [name, data])
    pg.wait_for_timeout(80)


def names(pg):
    return pg.evaluate("[...document.querySelectorAll('.blist .brow .nm')].map(e => e.textContent.trim())")


def letter_box(pg):
    return pg.evaluate("(() => { const e = document.querySelector('.letterjump'); return e && !e.hidden ? e.textContent : null; })()")


def focused_name(pg):
    return pg.evaluate("document.querySelector('.blist .brow.focus .nm')?.textContent.trim()")


def test_held_push_jumps_by_first_letter(page):
    open_chill(page)
    to_sv(page)
    enter_rows(page)
    assert letter_box(page) is None
    ev(page, "encoder_long")                                          # held push: letter jump, not BACK
    assert page.locator(".bdetail").count() == 1
    first = focused_name(page)
    assert letter_box(page) == first[0].upper()
    ev(page, "encoder", delta=1)
    nxt = focused_name(page)
    assert nxt[0].upper() > first[0].upper() and letter_box(page) == nxt[0].upper()
    ev(page, "encoder", delta=1)
    ev(page, "encoder", delta=-1)
    assert focused_name(page) == nxt                                   # back to the start of the previous letter group
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / f"after-{page.lang}-letter.png"))
    ev(page, "encoder_push")                                           # push settles on the row
    assert letter_box(page) is None and focused_name(page) == nxt
    assert page.inner_text("#st-mode") == "NAV"


def test_second_hold_leaves_letter_jump_and_goes_back(page):
    open_chill(page)
    to_sv(page)
    enter_rows(page)
    ev(page, "encoder_long")
    assert letter_box(page) is not None and page.locator(".bdetail").count() == 1
    ev(page, "encoder_long")                                           # a second hold leaves the letter jump and goes back
    assert letter_box(page) is None and page.locator(".bdetail").count() == 0


def test_nav_timeout_is_longer_than_four_seconds(page):
    page.click("[data-tab=src]")
    ev(page, "encoder_push")
    assert page.inner_text("#st-mode") == "NAV"
    page.wait_for_timeout(6000)
    assert page.inner_text("#st-mode") == "NAV"
    page.wait_for_timeout(3000)
    assert page.inner_text("#st-mode") == "VOL"


def test_double_push_goes_back_one_level(page):
    open_chill(page)
    to_sv(page)
    enter_rows(page)
    ev(page, "encoder_push")                                           # single push on a track row: opens its sheet, no back
    page.wait_for_selector(".sheet")
    ev(page, "encoder_long")                                           # close the sheet
    page.wait_for_selector(".sheet", state="detached")
    assert page.locator(".bdetail").count() == 1
    for _ in range(6):                                                 # up onto PLAY (a button: a push does not open a sheet)
        page.keyboard.press("ArrowLeft")
        page.wait_for_timeout(30)
        if page.locator(".bdetail .brow.focus").count() == 0 and page.locator(".focus").count():
            break
    page.wait_for_timeout(300)
    page.evaluate("window.amberMock.event('encoder_push', {}); setTimeout(() => window.amberMock.event('encoder_push', {}), 120)")
    page.wait_for_timeout(500)
    assert page.locator(".bdetail").count() == 0


def test_double_push_is_off_where_a_push_is_play_pause(page):
    assert page.locator(".now .title").count() == 1                    # NOW: no list focus, a push is transport
    page.evaluate("(() => { const m = window.amberMock, h = m.handlers['transport.toggle']; window.__n = 0; m.handlers['transport.toggle'] = (...a) => { window.__n++; return h(...a); }; })()")
    page.evaluate("window.amberMock.event('encoder_push', {}); setTimeout(() => window.amberMock.event('encoder_push', {}), 100)")
    page.wait_for_timeout(400)
    assert page.locator(".now .title").count() == 1 and page.evaluate("window.__n") == 2   # two plain toggles, nothing went back


def test_letter_box_stacks_under_the_wake_overlay(page):
    open_chill(page)
    enter_rows(page)
    ev(page, "encoder_long")
    assert letter_box(page) is not None
    assert page.evaluate("document.getElementById('screen').contains(document.querySelector('.letterjump'))")
