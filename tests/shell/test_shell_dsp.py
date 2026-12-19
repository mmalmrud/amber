"""DSP screen (mock mode): 64 px targets and fit, focus order, preset SAVE AS / DELETE, clip display, live state, drag coalescing."""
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
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("console", lambda m: pg.errors.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    pg.click("[data-tab=dsp]")
    pg.wait_for_selector(".dsp")
    yield pg
    assert pg.errors == []
    pg.close()


def mock(pg, js):
    return pg.evaluate("() => { const m = window.amberMock, s = m.state, v = m.settings.values; " + js + " }")


def calls(pg):
    return pg.evaluate("() => window.amberMock.dev.dspCalls")


def test_targets_are_64px_and_the_screen_fits(page):
    boxes = page.evaluate("""() => [...document.querySelectorAll('.dsp .row, .dsp .sec .btn, .dsp .chip, .dsp .row .arr, .dsp .bandbar, .cliprow .btn')]
        .map(e => { const r = e.getBoundingClientRect(); return [e.className, Math.round(r.width), Math.round(r.height), Math.round(r.bottom)]; })""")
    assert boxes
    for cls, w, h, bottom in boxes:
        assert h >= 48 and w >= 64, (cls, w, h)         # chips and the secondary row are 48 px tall, the setting rows 56
    assert page.evaluate("() => { const v = document.getElementById('view'); return v.scrollHeight <= v.clientHeight + 1; }")
    assert page.evaluate("() => document.querySelector('.dsp .note').getBoundingClientRect().bottom <= 544")


def test_crossover_view_fits_with_64px_rows(page):
    page.click("[data-row=crossover]")
    page.wait_for_selector(".dspsub")
    heights = page.evaluate("() => [...document.querySelectorAll('.dspsub .row')].map(e => Math.round(e.getBoundingClientRect().height))")
    assert heights and min(heights) >= 64
    assert page.evaluate("() => { const v = document.getElementById('view'); return v.scrollHeight <= v.clientHeight + 1; }")


def test_encoder_focus_order_is_top_to_bottom_left_to_right(page):
    desc = """() => { const e = document.querySelector('.focus'); return !e ? null : e.dataset.row || e.dataset.act || e.dataset.key || (e.classList.contains('band') ? 'band' : e.className); }"""
    seen = []
    page.keyboard.press("ArrowDown")                                  # the first turn only shows the cursor
    for _ in range(16):
        seen.append(page.evaluate(desc))
        page.keyboard.press("ArrowDown")
    assert seen[:13] == ["preset", "bypass", "save", "band", "band", "band", "band", "band",       # DELETE is disabled on "custom": not in the ring
                         "dsp.bass_db", "dsp.treble_db", "dsp.balance_db", "clip-reset", "crossover"]


def test_save_as_flow(page):
    page.click("[data-act=save]")
    page.wait_for_selector(".sheet.top .sfield")
    inp = page.locator(".sheet.top .sfield")
    page.wait_for_function("() => document.activeElement.classList.contains('sfield')")
    assert inp.input_value() == "CUSTOM 1"
    assert page.evaluate("() => document.activeElement.selectionStart === 0 && document.activeElement.selectionEnd === 8")   # typing replaces it
    page.keyboard.type("my room")
    assert page.inner_text(".smsg").startswith("BANDS, BASS AND TREBLE")
    assert page.inner_text("[data-act=confirm-save]") == "SAVE"
    page.click("[data-act=confirm-save]")
    page.wait_for_selector(".sheetwrap", state="detached")
    assert calls(page) == [{"cmd": "preset_save", "name": "MY ROOM"}]
    assert page.locator("#note").is_hidden()                                # the preset name on screen is the confirmation
    page.wait_for_function("() => document.querySelector('.chip.on').dataset.preset === 'MY ROOM'")
    # the saved preset joins the arrows; DELETE is now live
    page.click("[data-act=save]")
    page.wait_for_selector(".sheet.top")
    assert page.locator(".sheet.top .sfield").input_value() == "MY ROOM"
    assert page.inner_text("[data-act=confirm-save]") == "REPLACE" and "REPLACES" in page.inner_text(".smsg")
    page.click(".sheet.top .sbtn:not(.btok)")                         # CANCEL
    page.wait_for_selector(".sheetwrap", state="detached")
    assert len(calls(page)) == 1
    assert "dis" not in page.get_attribute("[data-act=delete]", "class").split()


def test_save_as_enter_key_and_validation(page):
    page.click("[data-act=save]")
    page.wait_for_selector(".sheet.top .sfield")
    inp = page.locator(".sheet.top .sfield")
    for text, hint in (("warm", "BUILT-IN"), ("bad/name", "USE A-Z"), ("", "TYPE A NAME"), ("-x", "USE A-Z")):
        inp.fill(text)
        assert hint in page.inner_text(".smsg"), text
        page.click("[data-act=confirm-save]")
        assert calls(page) == []                                       # nothing is sent for a bad name
    inp.fill("ab" * 8 + "c")                                           # the field stops at 16 characters
    assert inp.input_value() == "AB" * 8 or inp.input_value() == "ab" * 8
    inp.fill("jazz 2.0")
    inp.press("Enter")
    page.wait_for_selector(".sheetwrap", state="detached")
    assert calls(page) == [{"cmd": "preset_save", "name": "JAZZ 2.0"}]


def test_backend_error_stays_in_the_sheet(page):
    mock(page, "const f = m.dev; m.dev.fail = null;")
    page.click("[data-act=save]")
    page.wait_for_selector(".sheet.top .sfield")
    mock(page, "for (let i = 0; i < 20; i++) s.dsp.user_presets.push('P' + i); m.push();")   # the mock's 20-preset cap
    page.locator(".sheet.top .sfield").fill("one more")
    page.click("[data-act=confirm-save]")
    page.wait_for_function("() => document.querySelector('.smsg').textContent.startsWith('ERR')")
    assert "AT MOST 20" in page.inner_text(".smsg")
    assert page.locator(".sheet.top").is_visible()


def test_save_sheet_survives_state_pushes_and_dies_with_the_tab(page):
    page.click("[data-act=save]")
    page.wait_for_selector(".sheet.top .sfield")
    page.locator(".sheet.top .sfield").fill("keep me")
    mock(page, "s.dsp.clipped = true; s.dsp.clip = { count: 3, last_at: Date.now() / 1000 }; m.push();")
    page.wait_for_timeout(200)
    assert page.locator(".sheet.top .sfield").input_value() == "KEEP ME" or page.locator(".sheet.top .sfield").input_value() == "keep me"
    page.click("[data-tab=sys]")
    page.wait_for_timeout(300)
    assert page.locator(".sheetwrap").count() == 0
    page.click("[data-tab=dsp]")
    page.wait_for_selector(".dsp")
    assert page.locator(".sheetwrap").count() == 0


def test_delete_flow_and_builtin_protection(page):
    assert page.is_disabled("[data-act=delete]")                       # "custom": nothing to delete; the reason is a permanent line, not a note
    assert "NOTHING TO DELETE" in page.inner_text(".dsp .why") and page.locator("#note").is_hidden()
    page.click(".chip[data-preset=flat]")                              # a built-in
    page.wait_for_function("() => document.querySelector('.chip.on').dataset.preset === 'flat'")
    assert "dis" in page.get_attribute("[data-act=delete]", "class").split()
    assert page.is_disabled("[data-act=delete]") and "BUILT-IN" in page.inner_text(".dsp .why") and page.locator("#note").is_hidden()
    mock(page, "m.settings.values.dsp.presets['MINE'] = structuredClone(m.settings.values.dsp.presets.flat); s.dsp.user_presets = ['MINE']; s.dsp.preset = 'MINE'; m.pushSettings(); m.push();")
    page.wait_for_function("() => document.querySelector('.chip.on').dataset.preset === 'MINE'")
    page.click("[data-act=delete]")
    page.wait_for_selector(".sheet:not(.top)")
    assert "DELETE MINE?" in page.inner_text(".stitle")
    page.click(".sheet .sbtn:not(.btok)")                              # CANCEL
    page.wait_for_selector(".sheetwrap", state="detached")
    assert calls(page) == []
    page.click("[data-act=delete]")
    page.click("[data-act=confirm-delete]")
    page.wait_for_selector(".sheetwrap", state="detached")
    assert calls(page) == [{"cmd": "preset_delete", "name": "MINE"}]
    page.wait_for_function("() => document.querySelector('.chip.on').dataset.preset === 'custom'")


def test_clip_display_and_reset(page):
    assert page.inner_text(".cl2") == "CLIP: NONE" and "dis" in page.get_attribute(".cliprow .rbtn", "class").split()
    mock(page, "s.dsp.clipped = true; s.dsp.clip = { count: 12, last_at: Date.now() / 1000 - 5 }; m.push();")
    page.wait_for_function("() => document.querySelector('.cl2').textContent.startsWith('CLIP: 12')")
    assert "LAST 5S AGO" in page.inner_text(".cl2") or "LAST 6S AGO" in page.inner_text(".cl2")
    assert page.is_visible("#st-clip")
    page.click(".cliprow .rbtn")
    page.wait_for_function("() => document.querySelector('.cl2').textContent === 'CLIP: NONE'")
    assert calls(page) == [{"cmd": "clip_reset"}] and page.locator("#st-clip").is_hidden()


def test_state_from_another_client_shows_live(page):
    mock(page, "v.dsp.bass_db = 5; v.dsp.bands[0].gain_db = 4; v.dsp.balance_db = -2; m.pushSettings();")
    page.wait_for_function("() => document.querySelector('[data-key=\"dsp.bass_db\"] .v').textContent.includes('+5')")
    assert page.inner_text("[data-key='dsp.balance_db'] .v").startswith("-2")
    assert page.inner_text(".band .bv") == "+4"
    mock(page, "s.dsp.bypass = v.dsp.bypass = true; m.push(); m.pushSettings();")
    page.wait_for_selector(".eq.inactive")
    assert page.inner_text("[data-act=bypass]") == "[ ] EQ ON" and "BYPASS" in page.inner_text(".dsp [data-role=status]")
    assert page.locator("[data-key='dsp.balance_db'].inactive").count() == 0        # balance still applies in bypass
    mock(page, "s.dsp.preset = v.dsp.preset = 'warm'; m.push(); m.pushSettings();")
    page.wait_for_function("() => document.querySelector('.chip.on').dataset.preset === 'warm'")


def test_crossover_is_disabled_with_a_hint_in_stereo_mode(page):
    mock(page, "s.output.mode = v.output.mode = 'sub_off'; s.output.label = 'STEREO'; m.push(); m.pushSettings();")
    page.wait_for_function("() => document.querySelector('[data-row=crossover]').classList.contains('inactive')")
    assert "N/A: STEREO" in page.inner_text("[data-row=crossover]")
    assert page.is_disabled("[data-row=crossover]") and "NO SUB" in page.inner_text(".dsp .why") and page.locator("#note").is_hidden()
    mock(page, "s.output.mode = v.output.mode = 'sub_stereo'; m.push(); m.pushSettings();")
    page.wait_for_function("() => !document.querySelector('[data-row=crossover]').classList.contains('inactive')")


def test_band_drag_is_coalesced_and_ends_with_the_final_value(page):
    page.wait_for_timeout(400)
    bar = page.locator(".bandbar").nth(2)
    box = bar.bounding_box()
    x = box["x"] + box["width"] / 2
    page.mouse.move(x, box["y"] + box["height"] / 2)
    page.mouse.down()
    for i in range(40):                                                # 40 moves at once: far more than 5/s
        page.mouse.move(x, box["y"] + box["height"] * (0.5 - i * 0.01))
    final_y = box["y"] + box["height"] * 0.1
    page.mouse.move(x, final_y)
    page.mouse.up()
    page.wait_for_timeout(300)
    sets = page.evaluate("() => window.amberMock.dev.sets.filter(s => s.key === 'dsp.bands')")
    assert 1 <= len(sets) < 15
    shown = float(page.inner_text(".band:nth-child(3) .bv").replace("+", ""))
    assert sets[-1]["value"][2]["gain_db"] == shown and shown > 8     # the final value was sent
    assert page.evaluate("() => window.amberMock.settings.values.dsp.preset") == "custom"


def test_preset_chips_show_every_preset_and_fill_the_active_one(page):
    chips = page.evaluate("() => [...document.querySelectorAll('.dsp .chip')].map(e => [e.textContent, e.classList.contains('on')])")
    assert chips == [["FLAT", False], ["WARM", False], ["BRIGHT", False], ["VOCAL", False], ["LOUDNESS", False], ["CUSTOM*", True]]
    page.click(".chip[data-preset=vocal]")
    page.wait_for_function("() => document.querySelector('.chip.on').textContent === 'VOCAL'")
    assert page.locator(".chip.on").count() == 1 and page.locator(".chip.custom").count() == 0
    assert calls(page) == []                                            # (dspCalls only records save/delete/reset)
    mock(page, "m.settings.values.dsp.presets['MINE'] = structuredClone(m.settings.values.dsp.presets.flat); s.dsp.user_presets = ['MINE']; m.pushSettings(); m.push();")
    page.wait_for_selector(".chip[data-preset=MINE]")                   # a saved preset joins the strip
    # a hand edit turns the filled chip into CUSTOM*
    page.keyboard.press("ArrowDown")
    page.locator(".band").first.click()
    mock(page, "v.dsp.bands[0].gain_db = 3; s.dsp.preset = v.dsp.preset = 'custom'; m.pushSettings(); m.push();")
    page.wait_for_selector(".chip.on.custom")


def test_encoder_steps_through_the_chips(page):
    page.keyboard.press("ArrowDown")                                    # shows the cursor on the preset strip
    page.keyboard.press("Enter")                                        # edit mode: turns now step the preset
    page.keyboard.press("ArrowDown")
    page.wait_for_function("() => document.querySelector('.chip.on').dataset.preset === 'flat'")
    page.keyboard.press("ArrowDown")
    page.wait_for_function("() => document.querySelector('.chip.on').dataset.preset === 'warm'")


def test_eq_toggle_is_separate_from_save_and_delete(page):
    assert page.inner_text("[data-act=bypass]") == "[X] EQ ON"
    boxes = page.evaluate("() => ['bypass', 'save', 'delete'].map(a => { const r = document.querySelector('[data-act=' + a + ']').getBoundingClientRect(); return [r.left, r.right, r.top]; })")
    assert boxes[0][1] < boxes[1][0] - 20 and boxes[1][1] <= boxes[2][0]    # the toggle sits apart from the SAVE AS / DELETE pair
    assert len({round(b[2]) for b in boxes}) == 1                        # one row, below the chips
    assert boxes[0][2] > page.evaluate("() => document.querySelector('.chips').getBoundingClientRect().bottom") - 1
    page.click("[data-act=bypass]")
    page.wait_for_function("() => document.querySelector('[data-act=bypass]').textContent === '[ ] EQ ON'")
    assert page.evaluate("() => window.amberMock.state.dsp.bypass") is True


def test_band_sliders_show_their_value(page):
    vals = page.evaluate("() => [...document.querySelectorAll('.band .bv')].map(e => e.textContent)")
    assert vals == ["+2", "-1", "0", "+3", "-2"]
