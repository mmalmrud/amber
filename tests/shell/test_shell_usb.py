"""USB inputs in mock mode: the SRC row (greyed without a card), the input list, NOW with the level and no transport, EDIT, hot-unplug."""
import functools
import http.server
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
CODEC = "usb:08bb:2902@usb1/1-2"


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
def open_src(browser, server):
    pages = []

    def go(query="usb=one"):
        pg = browser.new_page(viewport={"width": 960, "height": 544})
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.set_default_timeout(6000)
        pg.goto(f"{server}/index.html?mock=1&{query}")
        pg.wait_for_selector(".now .title")
        pg.click("[data-tab=src]")
        pg.wait_for_selector(".srow")
        pg.wait_for_timeout(350)
        pages.append(pg)
        return pg

    yield go
    for pg in pages:
        assert pg.errors == []
        pg.close()


def usb_row(pg):
    return pg.locator(".srow", has_text="USB").first


def calls(pg):
    return pg.evaluate("window.amberMock.dev.usbCalls")


def play_first(pg):
    usb_row(pg).locator(".row").click()
    pg.wait_for_selector("[data-input]")
    pg.locator("[data-input]").first.click()
    pg.wait_for_selector(".now .title")


def test_src_row_lists_the_card_count(open_src):
    pg = open_src()
    assert "1 INPUT" in usb_row(pg).inner_text() and "d" not in usb_row(pg).locator(".row").get_attribute("class").split()


def test_no_card_greys_the_row_with_the_reason_and_taps_only_note(open_src):
    pg = open_src("usb=none")
    row = usb_row(pg).locator(".row")
    assert "NO USB AUDIO INPUTS" in row.inner_text() and "d" not in row.get_attribute("class").split()   # UX2-17: a no-card USB row is still tappable (opens the list), so it is not marked disabled
    row.click()
    pg.wait_for_timeout(300)
    assert pg.locator("[data-input]").count() == 0 and calls(pg) == []
    assert "NO USB AUDIO INPUTS" in pg.locator("body").inner_text()


def test_list_shows_every_input_with_its_state(open_src):
    pg = open_src("usb=busy")
    usb_row(pg).locator(".row").click()
    pg.wait_for_selector("[data-input]")
    rows = pg.locator("[data-input]")
    assert rows.count() == 2
    assert "AVAILABLE" in rows.nth(0).inner_text() and "USB AUDIO CODEC" in rows.nth(0).inner_text()
    assert "IN USE BY ROOM CORRECTION" in rows.nth(1).inner_text()
    rows.nth(1).click()                                           # the busy one only notes
    pg.wait_for_timeout(300)
    assert calls(pg) == []


def test_playing_an_input_shows_now_with_name_level_and_no_transport(open_src):
    pg = open_src()
    play_first(pg)
    assert calls(pg) == [{"cmd": "play", "device": CODEC}]
    assert pg.evaluate("window.amberMock.state.now.source") == "usb"
    pg.wait_for_function("document.querySelector('.now .title').textContent.includes('USB · USB AUDIO CODEC')")      # typed in
    pg.wait_for_function("document.querySelector('.now .times').textContent.includes('dBFS')")
    first = pg.locator(".now .times").inner_text()
    pg.wait_for_function("t => document.querySelector('.now .times').textContent !== t", arg=first)       # the level moves
    assert "LEVEL" in first
    for sel in ("[aria-label=previous]", "[aria-label=next]", "[aria-label='play/pause']", ".qbtn"):
        assert pg.locator(".now " + sel).evaluate("e => getComputedStyle(e).visibility") == "hidden"
    assert pg.locator(".now [aria-label='volume up']").evaluate("e => getComputedStyle(e).visibility") == "visible"
    pg.click("[data-tab=src]")
    pg.wait_for_timeout(300)
    assert usb_row(pg).evaluate("e => e.classList.contains('act')") is True


def test_second_input_while_playing_switches_inputs(open_src):
    pg = open_src("usb=two")
    play_first(pg)
    pg.click("[data-tab=src]")
    pg.wait_for_timeout(300)
    usb_row(pg).locator(".row").click()
    pg.wait_for_selector("[data-input]")
    states = [r.inner_text() for r in pg.locator("[data-input]").all()]
    assert "PLAYING" in states[0] and "AVAILABLE" in states[1]
    pg.locator("[data-input]").nth(1).click()
    pg.wait_for_function("document.querySelector('.now .title').textContent.includes('PNP')", timeout=8000)
    assert calls(pg)[-1] == {"cmd": "play", "device": "usb:0d8c:0014@usb1/1-3"}


def test_selecting_another_source_stops_the_usb_input(open_src):
    pg = open_src()
    play_first(pg)
    pg.click("[data-tab=src]")
    pg.wait_for_timeout(300)
    pg.evaluate("window.amberMock.handlers['source.select']({source: 'spotify'})")      # SPOTIFY's row only browses now
    pg.wait_for_timeout(400)
    st = pg.evaluate("window.amberMock.state")
    assert st["now"]["source"] == "spotify" and st["usb"]["state"] == "idle" and st["usb"]["level_db"] is None


def test_edit_page_sets_trim_and_auto_switch_per_input(open_src):
    pg = open_src("usb=two")
    usb_row(pg).locator(".edit").click()
    pg.wait_for_selector("[data-row^='trim:']")
    assert "USB > SETTINGS" in pg.locator(".subhead").inner_text()
    pg.locator(f"[data-row='trim:{CODEC}'] .arr").nth(1).click()
    pg.wait_for_function(f"document.querySelector(\"[data-row='trim:{CODEC}'] .v\").textContent.includes('+0.5')")
    pg.locator(f"[data-row='auto:{CODEC}']").click()
    pg.wait_for_function(f"document.querySelector(\"[data-row='auto:{CODEC}']\").textContent.includes('[X]')")
    assert calls(pg) == [{"cmd": "set_input", "device": CODEC, "trim_db": 0.5}, {"cmd": "set_input", "device": CODEC, "auto_switch": True}]
    other = "usb:0d8c:0014@usb1/1-3"
    assert "+" not in pg.locator(f"[data-row='trim:{other}'] .v").inner_text()
    assert pg.locator("[data-key='usb.auto_threshold_db']").count() == 1 and pg.locator("[data-key='usb.auto_hold_s']").count() == 1


def test_hot_unplug_shows_the_reason_inline_without_a_toast(open_src):
    pg = open_src()
    play_first(pg)
    pg.evaluate("window.amberMock.usbUnplug()")
    pg.wait_for_function("document.querySelector('.now .errline') && !document.querySelector('.now .errline').hidden")
    assert pg.locator(".now .errline").inner_text() == "USB AUDIO CODEC UNPLUGGED"
    assert pg.evaluate("window.amberMock.state.now.playing") is False
    pg.click("[data-tab=src]")
    pg.wait_for_timeout(300)
    assert "NO USB AUDIO INPUTS" in usb_row(pg).inner_text()
