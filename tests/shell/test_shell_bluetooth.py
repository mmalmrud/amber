"""BLUETOOTH screen, NOW with the Bluetooth source, SRC > BLUETOOTH > SETTINGS and the #screen stacking context (mock mode)."""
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


def open_page(browser, server, query="mock=1&source=bluetooth"):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("console", lambda m: pg.errors.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?{query}")
    pg.wait_for_selector(".now .title")
    return pg


@pytest.fixture()
def page(browser, server):
    pg = open_page(browser, server)
    yield pg
    pg.close()


def to_bt(pg):
    pg.click("[data-tab=src]")
    pg.get_by_text("BLUETOOTH").first.click()
    pg.wait_for_selector(".btscreen")


def test_now_shows_avrcp_metadata_without_queue(page):
    page.wait_for_timeout(300)
    text = page.inner_text(".now")
    assert "MOCK STREAM" in text and "BLUETOOTH" in text
    assert page.evaluate("getComputedStyle(document.querySelector('.qbtn')).visibility") == "hidden"
    assert page.errors == []


def test_now_hints(browser, server):
    pg = open_page(browser, server, "mock=1&source=bluetooth&bt=none")
    pg.wait_for_timeout(300)
    assert "PAIR A PHONE: SRC > BLUETOOTH" in pg.inner_text(".now")
    pg.evaluate("() => { const m = window.amberMock; m.state.bluetooth.devices[0].connected = true; m.state.bluetooth.connected = true; m.state.now.device = 'Mock Phone'; m.push(); }")
    pg.wait_for_timeout(300)
    assert "CONNECTED: MOCK PHONE" in pg.inner_text(".now")
    assert pg.errors == []
    pg.close()


def test_pair_window_countdown_and_cancel(page):
    to_bt(page)
    assert "CONNECTED: MOCK PHONE" in page.inner_text(".btstatus")
    page.click(".btpair")
    page.wait_for_function("document.querySelector('.btstatus').textContent.includes('PAIRING')")
    status = page.inner_text(".btstatus")
    assert "VISIBLE AS AMBER" in status and ":" in status
    assert page.evaluate("window.amberMock.dev.btCalls.map(c => c.cmd)") == ["pair_start"]
    assert page.inner_text(".btpair") == "CANCEL"
    page.click(".btpair")                                   # tap again = cancel
    page.wait_for_function("document.querySelector('.btpair').textContent === 'PAIR'")
    assert page.evaluate("window.amberMock.dev.btCalls.map(c => c.cmd)") == ["pair_start", "pair_cancel"]
    assert page.errors == []


def test_connect_disconnect_and_forget_needs_confirm(page):
    to_bt(page)
    page.click(".btmain[data-addr='AA:BB:CC:33:44:55']")
    page.wait_for_function("document.querySelector(\".btmain[data-addr='AA:BB:CC:33:44:55']\").textContent.includes('CONNECTED')")
    page.click(".btmain[data-addr='AA:BB:CC:33:44:55']")
    page.wait_for_function("!document.querySelector(\".btmain[data-addr='AA:BB:CC:33:44:55']\").textContent.includes('CONNECTED')")
    page.click(".btforget[data-addr='AA:BB:CC:33:44:55']")
    assert "FORGET KITCHEN" in page.inner_text(".sheet")
    assert page.evaluate("window.amberMock.dev.btCalls.filter(c => c.cmd === 'forget').length") == 0
    page.click(".sheet .btn:has-text('CANCEL')")
    assert page.query_selector(".sheet") is None
    page.click(".btforget[data-addr='AA:BB:CC:33:44:55']")
    page.click(".sheet .btok")
    page.wait_for_function("!document.querySelector(\".btmain[data-addr='AA:BB:CC:33:44:55']\")")
    assert page.errors == []


def test_touch_targets_are_at_least_64px(page):
    to_bt(page)
    for sel in (".bk", ".btpair", ".btmain", ".btforget"):
        box = page.locator(sel).first.bounding_box()
        assert box["height"] >= 64 and box["width"] >= 64, sel


def test_not_available(browser, server):
    pg = open_page(browser, server, "mock=1&bt=off")
    to_bt(pg)
    assert pg.inner_text(".btstatus") == "NOT AVAILABLE"
    pg.click(".btpair")
    assert pg.evaluate("window.amberMock.dev.btCalls.length") == 0
    pg.close()


def test_src_bluetooth_settings(page):
    page.click("[data-tab=src]")
    page.click(".srow:has-text('BLUETOOTH') .edit")
    assert "SRC > BLUETOOTH > SETTINGS" in page.inner_text(".subhead")
    text = page.inner_text("#view")
    assert "BLUETOOTH NAME" in text and "AMBER" in text and "PAIRING WINDOW" in text and "2 MIN" in text
    page.get_by_text("AUTO-SWITCH TO BLUETOOTH").click()
    page.wait_for_timeout(200)
    assert page.evaluate("window.amberMock.settings.values.bluetooth.auto_source") is False
    assert page.errors == []


def test_screen_is_a_stacking_context_so_dim_covers_the_tabs(page):
    assert page.evaluate("getComputedStyle(document.getElementById('screen')).isolation") == "isolate"
    # the tab has z-index 1: without isolation it would paint above #dim; the overlays must be above the tab in paint order
    assert page.evaluate("""() => { const tab = document.querySelector('.tab'), dim = document.getElementById('dim');
        return getComputedStyle(tab).zIndex === '1' && !!(document.getElementById('screen').compareDocumentPosition(dim) & Node.DOCUMENT_POSITION_FOLLOWING); }""")
    page.evaluate("document.getElementById('app').style.setProperty('--dimmask', '1'); document.body.dataset.power = 'dim'")
    page.wait_for_timeout(1300)                              # #dim fades in over 1 s
    shot = page.screenshot(clip={"x": 12, "y": 8, "width": 128, "height": 56})
    from io import BytesIO
    try:
        from PIL import Image
        img = Image.open(BytesIO(shot)).convert("RGB")
        assert max(max(p) for p in img.getdata()) < 8, "tab buttons are not covered by the dim layer"
    except ImportError:
        pass


def open_name_sheet(page):
    page.click("[data-tab=src]")
    page.click(".srow:has-text('BLUETOOTH') .edit")
    page.click("[data-key='bluetooth.device_name']")
    page.wait_for_selector("[data-sheet=text] input")


def test_device_name_edit_save(page):
    open_name_sheet(page)
    assert page.input_value("[data-sheet=text] input") == "Amber"
    page.fill("[data-sheet=text] input", "Den")
    page.click("[data-act=text-save]")
    page.wait_for_selector("[data-sheet=text]", state="detached")
    assert page.evaluate("window.amberMock.settings.values.bluetooth.device_name") == "Den"
    assert "DEN" in page.inner_text("[data-key='bluetooth.device_name']")
    assert page.query_selector(".applybar") is None          # apply: live
    assert page.errors == []


def test_device_name_edit_cancel_and_validation(page):
    open_name_sheet(page)
    page.fill("[data-sheet=text] input", "")
    page.click("[data-act=text-save]")
    assert "TYPE A VALUE" in page.inner_text("[data-sheet=text] .smsg")
    assert page.query_selector("[data-sheet=text]") is not None
    assert page.evaluate("window.amberMock.dev.sets.length") == 0
    assert page.evaluate("document.querySelector('[data-sheet=text] input').maxLength") == 32
    page.fill("[data-sheet=text] input", "Other")
    page.click("[data-act=text-cancel]")
    page.wait_for_selector("[data-sheet=text]", state="detached")
    assert page.evaluate("window.amberMock.dev.sets.length") == 0
    assert page.evaluate("window.amberMock.settings.values.bluetooth.device_name") == "Amber"


def test_bluetooth_on_off_opens_the_apply_submenu_and_apply_restarts(page):
    page.click("[data-tab=src]")
    page.click(".srow:has-text('BLUETOOTH') .edit")
    page.click("[data-key='bluetooth.enabled']")
    page.wait_for_selector(".applymenu")
    assert page.evaluate("window.amberMock.dev.sets.length") == 0 and page.query_selector(".applybar") is None
    page.click("[data-role=choices] .btn:nth-child(2)")                      # OFF: still nothing written
    assert page.evaluate("window.amberMock.dev.sets.length") == 0
    page.click("[data-act=apply-go]")
    page.wait_for_function("(window.amberMock.dev.sysCalls || []).length === 1")
    assert page.evaluate("window.amberMock.dev.sysCalls") == ["restart"]
    assert page.evaluate("window.amberMock.dev.sets") == [{"key": "bluetooth.enabled", "value": False}]
    page.evaluate("import('/js/store.js').then(m => m.store.setRestarting(false))")


def test_bluetooth_apply_return_sends_nothing(page):
    page.click("[data-tab=src]")
    page.click(".srow:has-text('BLUETOOTH') .edit")
    page.click("[data-key='bluetooth.enabled']")
    page.wait_for_selector(".applymenu")
    page.click("[data-act=apply-return]")
    page.wait_for_selector(".applymenu", state="detached")
    assert (page.evaluate("window.amberMock.dev.sysCalls") or []) == [] and page.evaluate("window.amberMock.dev.sets.length") == 0
    assert page.query_selector(".applybar") is None


def test_text_pattern_is_anchored_like_the_backend(page):
    assert page.evaluate("""async () => { const m = await import('./js/controls.js');
        const sc = { pattern: '[a-z]+' };
        return [m.textProblem(sc, 'abc'), m.textProblem(sc, 'abc1'), m.textProblem({ values: ['a'] }, 'b')]; }""") == ["", "CHARACTERS NOT ALLOWED", "NOT AN ALLOWED VALUE"]


def test_focus_returns_to_name_row_after_escape_and_save(page):
    page.click("[data-tab=src]")
    page.click(".srow:has-text('BLUETOOTH') .edit")
    page.mouse.move(0, 0)
    for _ in range(8):                       # encoder (keyboard fallback): walk down to the name row
        page.keyboard.press("ArrowDown")
        if page.evaluate("document.querySelector('.focus')?.dataset.key") == "bluetooth.device_name":
            break
    assert page.evaluate("document.querySelector('.focus')?.dataset.key") == "bluetooth.device_name"
    for how in ("escape", "save"):
        page.wait_for_timeout(300)                                          # (two pushes closer than 250 ms are a double push = BACK)
        page.keyboard.press("Enter")
        page.wait_for_selector("[data-sheet=text] input")
        page.focus("[data-sheet=text] input")
        page.keyboard.press("Escape" if how == "escape" else "Enter")
        page.wait_for_selector("[data-sheet=text]", state="detached")
        assert page.evaluate("document.querySelector('.focus')?.dataset.key") == "bluetooth.device_name"
