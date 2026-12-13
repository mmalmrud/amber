"""Home strip and sleep timer (F28) in mock mode: the strip on top of SRC (sleep chip, last played tiles), the chip cycling the
sleep length, the countdown on NOW, cancel, run-out, recents, EN and SV fit. Screenshots go to $AMBER_SHOTS."""
import functools
import http.server
import os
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
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1&source=spotify")
    pg.wait_for_selector(".now .title")
    pg.wait_for_timeout(500)
    yield pg
    assert pg.errors == []
    pg.close()


def shot(pg, name):
    d = os.environ.get("AMBER_SHOTS")
    if d:
        pg.wait_for_timeout(1200)                           # the tab sweep ends
        Path(d).mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(Path(d) / f"{name}.png"))


def mock(pg, js):
    return pg.evaluate("() => { const m = window.amberMock; " + js + " }")


def to_src(pg):
    pg.click("[data-tab=src]")
    pg.wait_for_selector(".strip .sleepchip")


def test_strip_sits_above_the_rows_and_chip_cycles_the_sleep_length(page):
    to_src(page)
    strip, srch, first_row = page.locator(".strip").bounding_box(), page.locator(".srch").bounding_box(), page.locator(".src .srow").first.bounding_box()
    assert strip["x"] >= srch["x"] + srch["width"] and abs(strip["y"] - srch["y"]) < 4 and strip["y"] + strip["height"] <= first_row["y"]      # one row with SEARCH
    assert strip["height"] >= 64 and strip["x"] + strip["width"] <= 960
    assert page.locator(".sleepchip .tl2").inner_text() == "OFF"
    shot(page, "src-strip-off")
    seen = []
    for _ in range(5):
        page.click(".sleepchip")
        page.wait_for_timeout(250)
        seen.append(page.evaluate("window.amberMock.state.sleep.minutes"))
    assert seen == [15, 30, 60, 90, 0]                      # off -> 15 -> 30 -> 60 -> 90 -> off
    assert page.evaluate("window.amberMock.dev.sleepCalls") == [15, 30, 60, 90, 0]


def test_countdown_on_now_cancel_and_run_out(page):
    mock(page, "m.state.now.title = 'TRACK'; m.state.now.source = 'spotify'; m.state.now.playing = true; m.push();")
    to_src(page)
    page.click(".sleepchip")
    page.wait_for_function("document.querySelector('.sleepchip .tl2').textContent.match(/^1[45]:\\d\\d$/)")
    assert "on" in page.locator(".sleepchip").get_attribute("class").split()
    shot(page, "src-strip-on")
    page.click("[data-tab=now]")
    page.wait_for_selector(".sleeptag:not([hidden])")
    txt = page.locator(".sleeptag").inner_text()
    assert txt.startswith("SLEEP 1") and ":" in txt
    lbl = page.locator(".info .lbl").bounding_box()
    tag = page.locator(".sleeptag").bounding_box()
    assert tag["x"] + tag["width"] <= lbl["x"] + lbl["width"] and tag["x"] + tag["width"] <= 960
    shot(page, "now-sleep")
    page.click(".sleeptag")                                 # a tap cancels it
    page.wait_for_selector(".sleeptag", state="hidden")
    assert page.evaluate("window.amberMock.state.sleep.minutes") == 0
    mock(page, "m.handlers['sleep.set']({ minutes: 30 });")
    page.wait_for_selector(".sleeptag:not([hidden])")
    mock(page, "m.expireSleep();")                          # it runs out: playback pauses, the tag goes
    page.wait_for_selector(".sleeptag", state="hidden")
    assert page.evaluate("window.amberMock.state.now.playing") is False


def test_recent_tiles_follow_what_played(page):
    mock(page, "m.state.now.source = 'spotify'; m.state.now.title = 'FIRST ONE'; m.state.now.playing = true; m.push();")
    page.wait_for_timeout(300)
    mock(page, "m.state.now.source = 'youtube'; m.state.now.title = 'SECOND ONE'; m.push();")
    page.wait_for_timeout(300)
    to_src(page)
    tiles = page.locator(".strip .stile")
    assert tiles.count() == 3                               # the chip and the two last tracks
    assert "SECOND ONE" in tiles.nth(1).inner_text() and "FIRST ONE" in tiles.nth(2).inner_text()
    for i in range(3):
        bb = tiles.nth(i).bounding_box()
        assert bb["height"] >= 64 and bb["x"] + bb["width"] <= 936 and bb["width"] >= 110
    shot(page, "src-strip-recents")
    tiles.nth(2).click()                                    # the tile selects its source and goes to NOW
    page.wait_for_selector(".now .title")
    assert page.evaluate("window.amberMock.state.now.source") == "spotify"


def test_swedish_strip_and_countdown(page):
    mock(page, "m.state.now.title = 'TRACK'; m.state.now.playing = true; m.push(); m.settings.values.display.language = 'sv'; m.pushSettings();")
    page.wait_for_timeout(400)
    to_src(page)
    assert page.locator(".sleepchip .tl1").inner_text() == "SOVTIMER" and page.locator(".sleepchip .tl2").inner_text() == "AV"
    page.click(".sleepchip")
    page.wait_for_function("document.querySelector('.sleepchip .tl2').textContent.match(/^1[45]:/)")
    shot(page, "src-strip-sv")
    page.click("[data-tab=now]")
    page.wait_for_selector(".sleeptag:not([hidden])")
    assert page.locator(".sleeptag").inner_text().startswith("SOV 1")
    shot(page, "now-sleep-sv")


def test_src_fits_without_scrolling_with_the_strip_in_en_and_sv(page):
    for lang in ("en", "sv"):
        mock(page, f"m.state.now.title = 'TRACK'; m.state.now.playing = true; m.push(); m.settings.values.display.language = '{lang}'; m.pushSettings();")
        page.wait_for_timeout(300)
        to_src(page)
        page.wait_for_timeout(600)
        assert page.evaluate("() => { const e = document.querySelector('.src'); return e.scrollHeight <= e.clientHeight + 1; }"), lang
        page.click("[data-tab=now]")
        page.wait_for_selector(".now .title")
