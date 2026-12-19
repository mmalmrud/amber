"""UI fixes F01 F02 F09 F10 F13 F22: SRC rows fit and scroll, connected phone readable, + on track rows, FORGET dimmed, one sub-screen header, LOADING line."""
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


def open_page(browser, server, query="mock=1&source=spotify"):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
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


def box(pg, sel):
    return pg.evaluate("s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; }", sel)


def to_bt(pg):
    pg.click("[data-tab=src]")
    pg.get_by_text("BLUETOOTH").first.click()
    pg.wait_for_selector(".btscreen")
    pg.wait_for_timeout(350)


def enter_spotify(pg):
    pg.click("[data-tab=src]")
    pg.get_by_text("SPOTIFY").first.click()
    pg.wait_for_selector(".brow")
    pg.wait_for_timeout(350)


def test_src_five_rows_fit_and_list_scrolls(page):
    page.click("[data-tab=src]")
    page.wait_for_timeout(350)
    rows = page.evaluate("[...document.querySelectorAll('.src .srow')].map(e => { const r = e.getBoundingClientRect(); return [r.top, r.bottom, r.height]; })")
    assert len(rows) == 5 and all(r[2] == 72 for r in rows)
    assert rows[-1][1] <= 544 and rows[1][0] - rows[0][1] == 6       # the SEARCH / strip line plus all five rows fit without scrolling
    assert page.evaluate("getComputedStyle(document.querySelector('.src')).overflowY") == "auto"
    assert page.errors == []


def test_src_scrolls_when_more_rows(page):
    page.click("[data-tab=src]")
    page.wait_for_timeout(350)
    page.evaluate("() => { const s = document.querySelector('.src'); for (let i = 0; i < 3; i++) s.append(s.firstElementChild.cloneNode(true)); }")
    assert page.evaluate("(() => { const s = document.querySelector('.src'); return s.scrollHeight > s.clientHeight; })()")
    page.evaluate("document.querySelector('.src').scrollTop = 999")
    assert page.evaluate("document.querySelector('.src').scrollTop") > 0


def test_connected_phone_name_is_readable(page):
    page.evaluate("window.amberMock.state.bluetooth.devices[0].connected = true; window.amberMock.state.bluetooth.connected = true; window.amberMock.push()")
    to_bt(page)
    c = page.evaluate("""() => { const b = document.querySelector('.btrow.conn .btmain'), s = getComputedStyle(b), n = getComputedStyle(b.querySelector('.nm'));
      return [s.backgroundColor, n.color]; }""")
    assert c[0] == "rgb(255, 176, 0)" and c[1] == "rgb(0, 0, 0)"


def test_pairing_window_ends_when_a_phone_connects(page):
    to_bt(page)
    page.evaluate("window.amberMock.state.bluetooth.devices[0].connected = false; window.amberMock.state.bluetooth.connected = false; window.amberMock.push()")
    page.wait_for_timeout(300)
    page.click(".btpair")
    page.wait_for_function("document.querySelector('.btstatus').textContent.includes('PAIRING')")
    page.evaluate("window.amberMock.state.bluetooth.devices[0].connected = true; window.amberMock.state.bluetooth.connected = true; window.amberMock.push()")
    page.wait_for_function("!document.querySelector('.btstatus').textContent.includes('PAIRING')")
    assert "CONNECTED" in page.inner_text(".btstatus")
    assert {"cmd": "pair_cancel"} in page.evaluate("window.amberMock.dev.btCalls")


def test_forget_is_dimmed_until_its_row_is_focused(page):
    to_bt(page)
    op = lambda: float(page.evaluate("getComputedStyle(document.querySelector('.btforget')).opacity"))
    gap = page.evaluate("(() => { const m = document.querySelector('.btmain').getBoundingClientRect(), f = document.querySelector('.btforget').getBoundingClientRect(); return f.left - m.right; })()")
    assert gap >= 24
    page.evaluate("document.activeElement && document.activeElement.blur(); document.querySelectorAll('.focus').forEach(e => e.classList.remove('focus'))")
    assert op() < 1
    page.evaluate("document.querySelector('.btmain').classList.add('focus')")
    assert op() == 1


def open_chill(pg):
    enter_spotify(pg)
    pg.get_by_text("SEE ALL PLAYLISTS").click()
    pg.locator(".tile", has_text="Chill").first.click()
    pg.wait_for_selector(".bdetail")
    pg.wait_for_selector(".brow.br-t")


def test_plus_queues_directly_and_more_opens_the_sheet_on_track_rows(page):
    open_chill(page)
    row = page.locator(".brow.br-t").first
    plus = row.locator(".plus")
    b = plus.bounding_box()
    assert b["width"] == 64 and b["height"] == 64
    more = row.locator(".more").bounding_box()
    assert more["width"] == 64 and more["height"] == 64
    plus.click()                                                           # direct add: no sheet, the row is tagged
    page.wait_for_selector(".qdone")
    assert page.locator(".sheet").count() == 0
    row.locator(".more").click()
    page.wait_for_selector(".sheet")
    assert "ADD TO QUEUE" in page.inner_text(".sheet") or "IN QUEUE" in page.inner_text(".sheet")
    page.click(".sheet .sx")
    assert ":" in row.locator(".sb").inner_text()           # the duration sits under the title
    assert row.locator(".rt").count() == 0


def test_long_press_still_opens_the_sheet(page):
    open_chill(page)
    box_ = page.locator(".brow.br-t").first.bounding_box()
    page.mouse.move(box_["x"] + 200, box_["y"] + 30)
    page.mouse.down()
    page.wait_for_timeout(700)
    page.mouse.up()
    page.wait_for_selector(".sheet")


def test_loading_line_while_a_list_loads(browser, server):
    pg = open_page(browser, server)
    pg.evaluate("() => { const h = window.amberMock.handlers, o = h['browse.open']; h['browse.open'] = a => new Promise(r => setTimeout(() => r(o(a)), 1500)); }")
    pg.click("[data-tab=src]")
    pg.get_by_text("SPOTIFY").first.click()
    pg.wait_for_selector(".ldg")
    assert "LOADING" in pg.inner_text(".ldg")
    pg.wait_for_selector(".brow")
    assert pg.locator(".ldg").count() == 0
    pg.close()


def test_one_header_everywhere(page):
    """BACK is 124x64 at the same place on browse, queue, Bluetooth and the settings sub-screens."""
    seen = {}
    page.click(".qbtn")
    page.wait_for_selector(".qback")
    seen["queue"] = box(page, ".qback")
    page.click(".qback")
    page.wait_for_timeout(350)
    enter_spotify(page)
    seen["browse"] = box(page, ".bk")
    page.click(".bk")
    to_bt(page)
    seen["bt"] = box(page, ".bk")
    page.click(".bk")
    page.wait_for_timeout(350)
    page.locator(".srow").nth(2).locator(".edit").click()
    page.wait_for_selector(".subhead")
    page.wait_for_timeout(350)
    seen["settings"] = box(page, ".subhead .bk")
    assert len({tuple(v) for v in seen.values()}) == 1, seen
    assert seen["bt"][2:] == [124, 64]
    assert page.evaluate("getComputedStyle(document.querySelector('.crumb')).fontSize") == "26px"


def test_header_buttons_are_encoder_stops_and_the_cursor_starts_on_the_first_row(page):
    enter_spotify(page)
    page.wait_for_function("window.amberMock.grabbed()")
    page.keyboard.press("ArrowDown")                                       # first turn reveals the cursor: on the first row, not on BACK
    page.wait_for_function("document.querySelector('.brow.focus')")
    page.keyboard.press("ArrowUp")
    page.wait_for_function("document.querySelector('.bhead .btn.focus')?.textContent === 'SEARCH'")
    page.keyboard.press("ArrowUp")
    page.wait_for_function("document.querySelector('.bk.focus')")
