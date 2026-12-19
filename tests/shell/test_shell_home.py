"""Home strip and sleep timer in mock mode: the strip on SRC (last played tiles only; the sleep timer moved to NOW, UX2-13), the
SLEEP button and picker on NOW, the countdown, OFF cancels, run-out, encoder reach, recents, EN and SV fit. Screenshots go to $AMBER_SHOTS."""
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
    pg.wait_for_selector(".src .srch")


def to_picker(pg):
    pg.click(".sleepbtn")
    pg.wait_for_selector(".sleeppage")


def test_sleep_timer_is_not_on_src(page):
    to_src(page)
    assert page.locator(".sleepchip").count() == 0 and "SLEEP" not in page.locator(".shead").inner_text().upper()
    assert page.locator(".srch").count() == 1                # SEARCH keeps the header
    strip, srch = page.locator(".strip").bounding_box(), page.locator(".srch").bounding_box()
    assert strip["x"] >= srch["x"] + srch["width"] and abs(strip["y"] - srch["y"]) < 4
    shot(page, "src-after")


def test_picker_is_reachable_from_now_and_sends_the_right_command(page):
    btn = page.locator(".sleepbtn").bounding_box()
    assert btn["height"] >= 64 and btn["x"] + btn["width"] <= 960
    shot(page, "now-after")
    to_picker(page)
    assert page.locator(".sleeppage .btn[data-min]").evaluate_all("els => els.map(e => e.textContent)") == ["OFF", "15 MIN", "30 MIN", "60 MIN", "90 MIN"]
    shot(page, "picker-after")
    for m in (15, 30, 60, 90, 0):
        page.click(f".sleeppage [data-min='{m}']")
        page.wait_for_function(f"window.amberMock.state.sleep.minutes === {m}")
    assert page.evaluate("window.amberMock.dev.sleepCalls") == [15, 30, 60, 90, 0]
    page.click(".sleeppage .bk")                              # BACK returns to NOW
    page.wait_for_selector(".now .title")


def test_remaining_time_shows_on_now_and_off_cancels(page):
    mock(page, "m.state.now.title = 'TRACK'; m.state.now.source = 'spotify'; m.state.now.playing = true; m.push();")
    assert page.locator(".sleepbtn small").is_hidden()
    to_picker(page)
    page.click(".sleeppage [data-min='15']")
    page.wait_for_function("document.querySelector('.sleepstat').textContent.match(/^SLEEP 1[45]:\\d\\d$/)")
    assert "on" in page.locator(".sleeppage [data-min='15']").get_attribute("class").split()
    page.click(".sleeppage .bk")
    page.wait_for_function("document.querySelector('.sleepbtn small').textContent.match(/^1[45]:\\d\\d$/)")
    assert "run" in page.locator(".sleepbtn").get_attribute("class").split()
    assert page.locator(".sleepbtn").evaluate("e => getComputedStyle(e).backgroundColor") in ("rgba(0, 0, 0, 0)", "rgb(0, 0, 0)")      # outlined, not a solid fill
    shot(page, "now-running")
    to_picker(page)
    page.click(".sleeppage [data-min='0']")                   # OFF cancels
    page.wait_for_function("window.amberMock.state.sleep.minutes === 0")
    page.click(".sleeppage .bk")
    page.wait_for_selector(".sleepbtn small", state="hidden")
    mock(page, "m.handlers['sleep.set']({ minutes: 30 });")
    page.wait_for_selector(".sleepbtn small:not([hidden])")
    mock(page, "m.expireSleep();")                            # it runs out: playback pauses, the time goes
    page.wait_for_selector(".sleepbtn small", state="hidden")
    assert page.evaluate("window.amberMock.state.now.playing") is False


def test_encoder_reaches_the_button_the_picker_and_back(page):
    mock(page, "m.state.now.title = 'TRACK'; m.state.now.source = 'spotify'; m.state.now.playing = true; m.push();")
    page.keyboard.press("ArrowDown")                          # the first cursor key enters NAV on NOW
    for _ in range(12):
        if page.evaluate("document.querySelector('.focus')?.classList.contains('sleepbtn')"):
            break
        page.keyboard.press("ArrowRight")
    assert page.evaluate("document.querySelector('.focus')?.classList.contains('sleepbtn')")
    page.keyboard.press("Enter")
    page.wait_for_selector(".sleeppage")
    seen = []
    for _ in range(7):
        seen.append(page.evaluate("document.querySelector('.focus')?.textContent"))
        page.keyboard.press("ArrowRight")
    assert "< BACK" in seen[0] and seen[1:6] == ["OFF", "15 MIN", "30 MIN", "60 MIN", "90 MIN"]
    for _ in range(8):
        if page.evaluate("document.querySelector('.focus')?.dataset.min") == "30":
            break
        page.keyboard.press("ArrowLeft")
    page.keyboard.press("Enter")
    page.wait_for_function("window.amberMock.state.sleep.minutes === 30")
    page.keyboard.press("Escape")


def test_recent_tiles_follow_what_played(page):
    mock(page, "m.state.now.source = 'spotify'; m.state.now.title = 'FIRST ONE'; m.state.now.playing = true; m.push();")
    page.wait_for_timeout(300)
    mock(page, "m.state.now.source = 'youtube'; m.state.now.title = 'SECOND ONE'; m.push();")
    page.wait_for_timeout(300)
    to_src(page)
    tiles = page.locator(".strip .stile")
    assert tiles.count() == 2                               # the two last tracks
    assert "SECOND ONE" in tiles.nth(0).inner_text() and "FIRST ONE" in tiles.nth(1).inner_text()
    for i in range(2):
        bb = tiles.nth(i).bounding_box()
        assert bb["height"] >= 64 and bb["x"] + bb["width"] <= 936 and bb["width"] >= 110
    shot(page, "src-strip-recents")
    tiles.nth(1).click()                                    # the tile selects its source and goes to NOW
    page.wait_for_selector(".now .title")
    assert page.evaluate("window.amberMock.state.now.source") == "spotify"


def test_swedish_picker_and_countdown(page):
    mock(page, "m.state.now.title = 'TRACK'; m.state.now.playing = true; m.push(); m.settings.values.display.language = 'sv'; m.pushSettings();")
    page.wait_for_timeout(400)
    assert page.locator(".sleepbtn span").inner_text() == "SOV"
    shot(page, "now-after-sv")
    to_picker(page)
    assert page.locator(".sleepstat").inner_text() == "SOVTIMER: AV"
    assert page.locator(".sleeppage .btn[data-min='0']").inner_text() == "AV"
    page.click(".sleeppage [data-min='15']")
    page.wait_for_function("document.querySelector('.sleepstat').textContent.match(/^SOV 1[45]:/)")
    shot(page, "picker-after-sv")
    page.click(".sleeppage .bk")
    page.wait_for_function("document.querySelector('.sleepbtn small').textContent.match(/^1[45]:/)")
    shot(page, "now-running-sv")


def test_src_fits_without_scrolling_with_the_strip_in_en_and_sv(page):
    for lang in ("en", "sv"):
        mock(page, f"m.state.now.title = 'TRACK'; m.state.now.playing = true; m.push(); m.settings.values.display.language = '{lang}'; m.pushSettings();")
        page.wait_for_timeout(300)
        to_src(page)
        page.wait_for_timeout(600)
        assert page.evaluate("() => { const e = document.querySelector('.src'); return e.scrollHeight <= e.clientHeight + 1; }"), lang
        page.click("[data-tab=now]")
        page.wait_for_selector(".now .title")
