"""App-wide chrome (mock mode): the knob model (VOL / NAV, tabs in the ring, sticky sheets), the offline banner, ctx.fail notes, border contrast and the
hairline, ::selection, glow only on large text, HIGH CONTRAST, the focus marker, settings rows (segments, arrows, notes), the SYS menu and flexible tab widths."""
import functools
import http.server
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"


@pytest.fixture(scope="module")
def server():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(SHELL))
    handler.log_message = lambda *a, **k: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        b = launch_chromium(p)
        yield b
        b.close()


@pytest.fixture()
def page(browser, server):
    pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(8000)
    pg.goto(server + "/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    yield pg
    pg.context.close()


def tab(pg, name):
    pg.click(f"[data-tab={name}]")
    pg.wait_for_timeout(350)


def knob(pg, name, **data):
    pg.evaluate("([n, d]) => window.amberMock.event(n, d)", [name, data])
    pg.wait_for_timeout(60)


def vol_db(pg):
    return pg.evaluate("window.amberMock.state.volume.db")


def set_language(pg, lang):
    tab(pg, "sys")
    pg.locator(".sysmenu .row").nth(2).click()
    pg.wait_for_timeout(300)
    pg.locator(f"[data-key='display.language'] [data-val={lang}]").click()
    pg.wait_for_timeout(400)


# ------------------------------------------------------------------------------------------------ F11: errors and offline
def test_failed_command_shows_a_persistent_error_note_until_the_next_action(page):
    page.evaluate("() => { window.amberMock.handlers['transport.toggle'] = () => { throw new Error('boom'); }; }")
    knob(page, "encoder_push")                                    # NOW: push = play/pause, which fails
    page.wait_for_selector("#note:not([hidden])")
    assert page.inner_text("#note") == "ERR BOOM"
    page.wait_for_timeout(4500)
    assert page.is_visible("#note")
    page.wait_for_timeout(2200)                                   # no timer at all
    assert page.is_visible("#note")
    page.click("[data-tab=sys]")                                  # the next action clears it
    assert page.is_hidden("#note")


def test_offline_banner_dims_and_blocks_the_view(page):
    assert page.is_hidden("#nolink")
    page.evaluate("import('/js/store.js').then(m => m.store.setConnected(false))")
    page.wait_for_selector("#nolink:not([hidden])")
    box = page.locator("#nolink").bounding_box()
    assert box["width"] == 960 and box["height"] == 28           # impl-states: a 28 px row, the view starts under it
    assert page.inner_text("#nolink") == "NO LINK TO AMBER · RETRYING"
    assert float(page.evaluate("getComputedStyle(document.getElementById('view')).opacity")) < 0.5
    assert page.evaluate("getComputedStyle(document.getElementById('view')).pointerEvents") == "none"
    assert page.evaluate("!document.elementFromPoint(480, 300)?.closest('#view')")      # a tap lands on nothing of the screen
    page.evaluate("import('/js/store.js').then(m => m.store.setConnected(true))")
    page.wait_for_selector("#nolink", state="hidden")
    assert page.evaluate("getComputedStyle(document.getElementById('view')).pointerEvents") != "none"


def test_error_note_is_silent_while_offline(page):
    page.evaluate("() => { window.amberMock.handlers['transport.toggle'] = () => { throw new Error('boom'); }; }")
    page.evaluate("import('/js/store.js').then(m => m.store.setConnected(false))")
    knob(page, "encoder_push")
    page.wait_for_timeout(200)
    assert page.is_hidden("#note")


# ------------------------------------------------------------------------------------------------ F08 / F16 / F26: theme
def luminance(rgb):
    def ch(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(rgb[0]) + 0.7152 * ch(rgb[1]) + 0.0722 * ch(rgb[2])


def hexrgb(h):
    h = h.strip().lstrip("#")
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)]


def test_border_colour_is_3_to_1_and_the_hairline_is_darker(page):
    b, hair = (page.evaluate(f"getComputedStyle(document.documentElement).getPropertyValue('{v}')") for v in ("--b", "--hair"))
    assert (luminance(hexrgb(b)) + 0.05) / 0.05 >= 3.0
    assert luminance(hexrgb(hair)) < luminance(hexrgb(b))
    assert page.evaluate("getComputedStyle(document.querySelector('.tab:not(.active)')).borderTopColor") == "rgb(128, 85, 0)"
    assert page.evaluate("getComputedStyle(document.getElementById('tabs')).borderBottomColor") == "rgb(61, 41, 0)"     # divider: the hairline


def test_selection_is_amber(page):
    assert page.evaluate("getComputedStyle(document.querySelector('.tab'), '::selection').backgroundColor") == "rgb(255, 176, 0)"


SMALL = """() => [...document.querySelectorAll('#app *')].filter(e => e.offsetParent !== null && !e.closest('#scan, #bright, #dim') &&
    [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()) && parseFloat(getComputedStyle(e).fontSize) < 26 && getComputedStyle(e).textShadow !== 'none')
  .map(e => (e.id || e.className || e.tagName) + ' ' + getComputedStyle(e).fontSize + ': ' + e.textContent.trim().slice(0, 30))"""


def test_no_glow_on_text_under_26_px(page):
    bad = {}

    def check(name):
        page.wait_for_timeout(300)
        r = page.evaluate(SMALL)
        if r:
            bad[name] = r
    check("now")
    page.click(".qbtn"); check("queue"); page.click(".qback")
    tab(page, "src"); check("src")
    tab(page, "dsp"); check("dsp")
    tab(page, "sys"); check("sys")
    for i in (3, 4, 5, 6):
        tab(page, "sys"); page.locator(".sysmenu .row").nth(i).click(); check(f"sys{i}")
    assert not bad, bad


def test_high_contrast_turns_glow_and_scanlines_off_and_brightens_borders(page):
    tab(page, "sys")
    page.locator(".sysmenu .row").nth(2).click()
    page.wait_for_timeout(300)
    assert page.evaluate("document.documentElement.dataset.contrast") is None
    page.locator("[data-key='display.high_contrast']").click()
    page.wait_for_timeout(300)
    assert page.evaluate("document.documentElement.dataset.contrast") == "high"
    assert page.evaluate("getComputedStyle(document.getElementById('scan')).display") == "none"
    assert page.evaluate("getComputedStyle(document.getElementById('app')).textShadow") == "none"
    b = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--b')")
    assert (luminance(hexrgb(b)) + 0.05) / 0.05 > 5
    page.locator("[data-key='display.high_contrast']").click()
    page.wait_for_timeout(300)
    assert page.evaluate("document.documentElement.dataset.contrast") is None
    assert page.evaluate("getComputedStyle(document.getElementById('scan')).display") != "none"


# ------------------------------------------------------------------------------------------------ F04 / F05 / F19: the knob
def test_turn_is_volume_on_every_screen_and_push_enters_nav(page):
    for name in ("now", "src", "dsp", "sys"):
        tab(page, name)
        before = vol_db(page)
        knob(page, "encoder", delta=1)
        assert vol_db(page) > before, name
        assert page.locator(".focus").count() == 0 and page.is_hidden("#st-mode"), name
    tab(page, "src")
    knob(page, "encoder_push")                                    # a list screen: push enters NAV
    assert page.inner_text("#st-mode") == "NAV"
    assert page.locator("#view .focus").count() == 1
    before = vol_db(page)
    knob(page, "encoder", delta=1)                                # NAV: the turn moves the cursor, not the volume
    assert vol_db(page) == before
    assert page.evaluate("[...document.querySelectorAll('#view button, #view .row')].indexOf(document.querySelector('#view .focus'))") > 0


def test_nav_ends_after_eight_seconds_idle(page):
    tab(page, "src")
    knob(page, "encoder_push")
    assert page.inner_text("#st-mode") == "NAV"
    page.wait_for_timeout(5000)
    assert page.inner_text("#st-mode") == "NAV"
    knob(page, "encoder", delta=1)                                # a turn restarts the 8 s
    page.wait_for_timeout(5000)
    assert page.inner_text("#st-mode") == "NAV"
    page.wait_for_timeout(3500)
    assert page.inner_text("#st-mode") == "VOL" and page.locator(".focus").count() == 0
    before = vol_db(page)
    knob(page, "encoder", delta=1)
    assert vol_db(page) > before
    page.wait_for_timeout(1800)
    assert page.is_hidden("#st-mode")


def test_a_touch_ends_nav(page):
    tab(page, "src")
    knob(page, "encoder_push")
    page.mouse.click(700, 300)
    page.wait_for_timeout(100)
    assert page.locator(".focus").count() == 0


def test_now_push_plays_pauses_and_long_press_enters_nav(page):
    playing = page.evaluate("window.amberMock.state.now.playing")
    knob(page, "encoder_push")
    page.wait_for_timeout(100)
    assert page.evaluate("window.amberMock.state.now.playing") != playing and page.is_hidden("#st-mode")
    knob(page, "encoder_long")
    assert page.inner_text("#st-mode") == "NAV"


def test_tabs_are_reachable_with_the_knob(page):
    tab(page, "src")
    knob(page, "encoder_push")                                    # NAV, cursor on the first item
    knob(page, "encoder", delta=-1)                               # up from the first item: the tabs
    assert page.locator(".tab.focus").get_attribute("data-tab") == "src"
    page.wait_for_timeout(300)                                    # (two pushes closer than 250 ms are a double push = BACK)
    knob(page, "encoder_push")                                    # edit: the turn cycles the tabs
    knob(page, "encoder", delta=1)
    page.wait_for_timeout(400)
    assert page.locator(".tab.active").get_attribute("data-tab") == "dsp"
    assert page.locator(".tab.focus").get_attribute("data-tab") == "dsp"
    knob(page, "encoder", delta=1); knob(page, "encoder", delta=1); knob(page, "encoder", delta=1)
    page.wait_for_timeout(300)
    assert page.locator(".tab.active").get_attribute("data-tab") == "src"      # sys -> wraps to now -> src ... (four tabs cycle)
    knob(page, "encoder_push")                                    # confirm; the next turn goes down into the list
    knob(page, "encoder", delta=1)
    assert page.locator(".tab.focus").count() == 0


def test_focus_marker_is_a_chevron_and_distinct_from_the_active_fill(page):
    tab(page, "sys")
    knob(page, "encoder_push")
    knob(page, "encoder", delta=1)
    assert page.evaluate("getComputedStyle(document.querySelector('#view .focus'), '::before').content") == '">"'
    assert page.evaluate("getComputedStyle(document.querySelector('#view .focus')).backgroundColor") != "rgb(255, 176, 0)"      # focus is not the fill


def test_sheet_keeps_nav_without_a_timeout(page):
    tab(page, "sys")
    page.locator(".sysmenu .row").nth(2).click()
    page.wait_for_timeout(300)
    page.evaluate("document.querySelector('[data-key=\"display.language\"]').scrollIntoView()")
    page.evaluate("window.amberMock.event('encoder_push', {})")
    assert page.inner_text("#st-mode") == "NAV"
    # a confirm page (POWER DOWN) is sticky: still NAV after more than 8 s
    tab(page, "sys")
    page.locator(".sysmenu .row").nth(6).click()
    page.click("[data-act=poweroff]")
    page.wait_for_selector(".confirm")
    knob(page, "encoder_push")
    knob(page, "encoder", delta=1)
    page.wait_for_timeout(8600)
    assert page.inner_text("#st-mode") == "NAV" and page.locator(".confirm .focus").count() == 1


def test_room_correction_wizard_is_usable_with_the_knob(page):
    tab(page, "sys")
    page.locator(".sysmenu .row").nth(5).click()
    page.wait_for_timeout(400)
    knob(page, "encoder_push")
    assert page.inner_text("#st-mode") == "NAV"
    page.wait_for_timeout(8600)                                   # the wizard is sticky: no fall back to VOL mid-run
    assert page.inner_text("#st-mode") == "NAV" and page.locator("#view .focus").count() == 1


# ------------------------------------------------------------------------------------------------ F15 / F34 / F35: settings and SYS
def test_display_page_uses_segments_arrows_and_rows_of_the_right_size(page):
    tab(page, "sys")
    page.locator(".sysmenu .row").nth(2).click()
    page.wait_for_timeout(400)
    seg = page.evaluate("""() => [...document.querySelectorAll("[data-key='display.glow'] .seg .btn")].map(b => { const r = b.getBoundingClientRect(); return [r.width, r.height]; })""")
    assert len(seg) == 4 and all(h == 56 and w >= 72 for w, h in seg)
    gaps = page.evaluate("""() => { const b = [...document.querySelectorAll("[data-key='display.glow'] .seg .btn")].map(x => x.getBoundingClientRect()); return b.slice(1).map((r, i) => r.left - b[i].right); }""")
    assert all(g == 8 for g in gaps)
    arr = page.evaluate("""() => [...document.querySelectorAll("[data-key='display.brightness'] .arr")].map(b => { const r = b.getBoundingClientRect(); return [r.width, r.height]; })""")
    assert len(arr) == 2 and all(w >= 72 and h >= 56 for w, h in arr)
    rows = page.evaluate("[...document.querySelectorAll('#view .row')].map(r => r.getBoundingClientRect().height)")
    assert rows and all(56 <= h <= 64 for h in rows)
    assert page.evaluate("[...document.querySelectorAll('#view .row .lbl')].filter(e => e.scrollWidth > e.clientWidth + 1).length") == 0
    page.locator("[data-key='display.glow'] [data-val=high]").click()                    # one tap on a segment sets it
    page.wait_for_timeout(300)
    assert page.evaluate("window.amberMock.settings.values.display.glow") == "high"
    assert page.locator("[data-key='display.glow'] .btn.on").inner_text() == "HIGH"


def test_long_enum_keeps_arrows_and_the_note_sits_under_the_row(page):
    tab(page, "sys")
    page.locator(".sysmenu .row").nth(0).click()
    page.wait_for_timeout(400)
    assert page.locator("[data-key='audio.resampler']").inner_text().startswith("RESAMPLER")       # short label ...
    note = page.locator(".sitem:has([data-key='audio.resampler']) .note")                          # ... the explanation as a note
    assert note.inner_text() == "ONLY USED IF THE RATES DIFFER"
    row, nb = page.locator("[data-key='audio.resampler']").bounding_box(), note.bounding_box()
    assert nb["y"] >= row["y"] + row["height"]


def test_sys_menu_rows_show_values_and_power_down_is_no_longer_on_the_menu(page):
    tab(page, "sys")
    rows = page.locator(".sysmenu .row")
    assert rows.count() == 7 and all(rows.nth(i).bounding_box()["height"] == 56 for i in range(7))
    assert "LANGUAGE · ENGLISH" in rows.nth(2).inner_text()
    assert page.locator("[data-act=poweroff]").count() == 0 and "POWER DOWN" not in page.inner_text("#view")


# ------------------------------------------------------------------------------------------------ Swedish S01-S11
def test_swedish_wording_and_flexible_tabs(page):
    set_language(page, "sv")
    assert page.inner_text("#kbd") == "TGB"
    assert [page.inner_text(f"[data-tab={t}]") for t in ("now", "src", "dsp", "sys")] == ["SPELAS NU", "KÄLLA", "TON", "SYSTEM"]
    now = page.locator("[data-tab=now]")
    assert now.evaluate("e => e.scrollWidth <= e.clientWidth") and now.bounding_box()["width"] >= 128
    hl, act = page.locator("#tabhl").bounding_box(), page.locator(".tab.active").bounding_box()
    assert abs(hl["x"] - act["x"]) < 2 and abs(hl["width"] - act["width"]) < 2
    tab(page, "sys")
    assert abs(page.locator("#tabhl").bounding_box()["x"] - page.locator("[data-tab=sys]").bounding_box()["x"]) < 2
    page.evaluate("import('/js/store.js').then(m => m.store.setConnected(false))")
    page.wait_for_timeout(200)
    assert page.inner_text("#nolink") == "INGEN LÄNK TILL AMBER · FÖRSÖKER IGEN"
    assert page.evaluate("(() => { const e = document.getElementById('nolink'); return e.scrollWidth <= e.clientWidth; })()")
    assert page.errors == []


def test_back_is_in_the_ring_on_sys_sub_screens(page):
    for i in (0, 1, 2, 3, 4, 6):
        tab(page, "sys")
        page.locator(".sysmenu .row").nth(i).click()
        page.wait_for_selector("#view .subhead")                  # the sub-screen is built before the push (no race with the render)
        page.wait_for_timeout(350)
        knob(page, "encoder_push")
        page.wait_for_selector("#view .focus")
        assert "BACK" in page.locator("#view .focus").inner_text(), i
        knob(page, "encoder", delta=1)
        page.wait_for_selector("#view .focus")
        assert page.locator("#view .focus").count() == 1


def test_numeric_setting_has_a_tap_and_drag_bar_next_to_the_arrows(page):
    tab(page, "sys")
    page.locator(".sysmenu .row").nth(2).click()
    page.wait_for_selector("[data-key='display.brightness'] .nbar")
    bar = page.locator("[data-key='display.brightness'] .nbar")
    box = bar.bounding_box()
    assert box["width"] >= 200 and box["height"] >= 32
    vals = lambda: page.evaluate("window.amberMock.settings.values.display.brightness")
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)          # a tap in the middle: about halfway between 10 and 100
    page.wait_for_function("() => { const v = window.amberMock.settings.values.display.brightness; return v >= 50 && v <= 60; }")
    page.mouse.move(box["x"] + 10, box["y"] + 18)                                         # a drag to the right end
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + 18, steps=4)
    page.mouse.move(box["x"] + box["width"] + 20, box["y"] + 18, steps=4)
    assert page.locator("[data-key='display.brightness'] .nbar .v").inner_text() == "100%"      # the bar was not rebuilt under the finger
    page.mouse.up()
    page.wait_for_function("window.amberMock.settings.values.display.brightness === 100")
    arrows = page.locator("[data-key='display.brightness'] .arr")
    arrows.first.click()                                                                  # the arrows still do the fine steps
    page.wait_for_function("window.amberMock.settings.values.display.brightness === 95")
    assert vals() == 95
