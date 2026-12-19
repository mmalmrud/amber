"""F18 + F29: SRC rows with live status, no early source switch, SEARCH in the SRC header, recent-search chips, empty-result block (mock mode)."""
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


def open_src(browser, server, query="source=nas"):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1&{query}")
    pg.wait_for_selector(".now .title")
    pg.click("[data-tab=src]")
    pg.wait_for_selector(".srow")
    pg.wait_for_timeout(400)
    return pg


def status(pg, name):
    return pg.locator(".srow", has_text=name).locator(".st").inner_text()


def test_every_row_has_a_status_word(browser, server):
    pg = open_src(browser, server)
    assert pg.locator(".srow .st").count() == 5
    for name in ("NAS LIBRARY", "SPOTIFY", "BLUETOOTH", "YOUTUBE", "USB"):
        assert status(pg, name) in {"PLAYING", "READY", "NOT CONNECTED", "NOT SET UP", "UNAVAILABLE"}, name
    pg.close()


def test_status_follows_state(browser, server):
    pg = open_src(browser, server)
    pg.evaluate("amberMock.state.services.spotify = false; amberMock.push()")
    pg.wait_for_timeout(300)
    assert status(pg, "SPOTIFY") in {"READY", "PLAYING"}
    assert "ENGINE" not in pg.locator(".srow", has_text="SPOTIFY").inner_text()
    pg.close()


def test_browsing_does_not_switch_source(browser, server):
    pg = open_src(browser, server)
    before = pg.evaluate("amberMock.state.now.source")
    pg.locator(".srow", has_text="SPOTIFY").locator(".row").click()
    pg.wait_for_selector(".blist")
    assert pg.evaluate("amberMock.state.now.source") == before
    pg.close()


def test_search_header_opens_search_and_back_returns(browser, server):
    pg = open_src(browser, server)
    assert pg.locator(".shead .srch").inner_text() == "SEARCH"
    assert pg.locator(".shead .srch").bounding_box()["height"] >= 56
    pg.click(".shead .srch")
    pg.wait_for_selector(".sfield")
    pg.click(".bhead .bk")
    pg.wait_for_selector(".srow")
    pg.close()


def test_recent_searches_are_chips(browser, server):
    pg = open_src(browser, server)
    pg.evaluate("amberMock.handlers['browse.recent_queries'] = () => ['miles davis', 'bach']")
    pg.click(".shead .srch")
    pg.wait_for_selector(".sfield")
    pg.wait_for_selector(".schips .schip")
    chips = pg.locator(".schips .schip")
    assert chips.count() == 2
    assert chips.first.bounding_box()["height"] >= 48
    chips.first.click()
    assert pg.input_value(".sfield") == "miles davis"
    pg.close()


def test_empty_result_is_a_block(browser, server):
    pg = open_src(browser, server)
    pg.click(".shead .srch")
    pg.wait_for_selector(".sfield")
    pg.fill(".sfield", "zzzqq")
    pg.keyboard.press("Enter")
    pg.wait_for_selector(".nores")
    assert pg.locator(".nores").bounding_box()["height"] >= 150
    pg.close()


def test_unconfigured_toggle_is_readable(browser, server):
    pg = open_src(browser, server)
    pg.click(".shead .srch")
    pg.wait_for_selector(".stog")
    same = pg.evaluate("""() => { const d = document.querySelector('.stog.d'); if (!d) return true;
      return getComputedStyle(d).color !== getComputedStyle(d).borderTopColor; }""")
    assert same
    pg.close()


def test_header_line_and_five_rows_fit_without_scrolling(browser, server):
    pg = open_src(browser, server)
    r = pg.evaluate("""() => { const s = document.querySelector('.src'); const last = [...document.querySelectorAll('.srow')].at(-1).getBoundingClientRect();
      return [s.scrollHeight <= s.clientHeight + 1, last.bottom, document.querySelector('.shead').getBoundingClientRect().height]; }""")
    assert r[0] and r[1] <= 544 and r[2] == 64
    pg.close()


def test_swedish_rows_have_no_english_leftovers(browser, server):
    pg = open_src(browser, server)
    pg.evaluate("window.amberMock.handlers['settings.set']({key:'display.language',value:'sv'})")
    pg.wait_for_timeout(500)
    assert pg.locator(".srow", has_text="SPOTIFY").locator(".row").inner_text().split() == ["SPOTIFY", "REDO"]
    text = pg.locator(".src").inner_text()
    import re
    english = re.findall(r"\b(READY|PLAYING|NOT|CONNECTED|SINK|SERVERS?|EDIT|SETTINGS|UNAVAILABLE|INPUTS?|CAPTURE|CARDS|SEARCH|COLOR|LIBRARY|SET UP)\b", text)
    assert not english, (english, text)
    assert all(b.inner_text() == "INSTÄLLNINGAR" for b in pg.locator(".srow .edit").all())
    pg.close()


def test_nas_and_spotify_rows_show_no_reachability(browser, server):
    pg = open_src(browser, server)
    pg.evaluate("amberMock.state.nas.servers = [{id: 'a', name: 'Nas', type: 'smb', status: 'offline'}]; amberMock.state.now.source = 'usb'; amberMock.push()")
    pg.wait_for_timeout(300)
    assert status(pg, "NAS LIBRARY") in {"READY", "PLAYING"}
    assert "OFFLINE" not in pg.locator(".srow", has_text="NAS LIBRARY").inner_text()
    pg.close()


def test_unconfigured_nas_still_says_not_set_up(browser, server):
    pg = open_src(browser, server)
    pg.evaluate("amberMock.state.nas.servers = []; amberMock.push()")
    pg.wait_for_timeout(300)
    assert status(pg, "NAS LIBRARY") == "NOT SET UP"
    pg.close()
