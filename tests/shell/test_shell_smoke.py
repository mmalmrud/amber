"""Smoke test for the web shell in mock mode (skipped when playwright/chromium is unavailable)."""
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


@pytest.fixture()
def page(server):
    with pw.sync_playwright() as p:
        browser = launch_chromium(p)
        pg = browser.new_page(viewport={"width": 960, "height": 544})
        pg.errors = []
        pg.on("console", lambda m: pg.errors.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.goto(server + "/index.html?mock=1")
        pg.wait_for_selector(".now .title")
        yield pg
        browser.close()


def test_tabs_and_no_console_errors(page):
    for tab, needle in [("src", "NAS LIBRARY"), ("dsp", "EQ ON"), ("sys", "DISPLAY & IDLE"), ("now", "NOW PLAYING")]:
        page.click(f"[data-tab={tab}]")
        page.wait_for_timeout(350)
        assert needle in page.inner_text("#view")
    page.click("[data-tab=sys]")
    page.get_by_text("DISPLAY & IDLE").click()
    page.locator("[data-key='display.glow'] [data-val=high]").click()
    page.wait_for_timeout(200)
    assert page.evaluate("getComputedStyle(document.getElementById('app')).getPropertyValue('--glow-a')").strip() == "0.7"
    assert page.errors == []


def test_headphones_screen_and_poweroff_wake_swallow(page):
    page.click("[data-tab=dsp]")
    page.keyboard.press("h")
    page.wait_for_timeout(400)
    page.click("[data-row=headphones]")
    assert "HEADPHONE VOLUME" in page.inner_text("#view")
    page.keyboard.press("h")
    page.keyboard.press("o")
    page.wait_for_timeout(600)
    assert page.evaluate("document.body.dataset.power") == "off"
    page.mouse.click(100, 400)  # first touch only wakes
    page.wait_for_timeout(600)
    assert page.evaluate("document.body.dataset.power") == "on"
    assert page.errors == []


def test_infinite_animations_and_glow_stop_when_display_is_not_fully_on(page):
    anim = "getComputedStyle(document.querySelector('#st-dsp')).animationName"
    page.evaluate("document.getElementById('st-dsp').hidden = false")
    assert page.evaluate(anim) == "blink"
    glow = "getComputedStyle(document.getElementById('app')).textShadow"
    assert page.evaluate(glow) != "none"
    page.evaluate("document.body.dataset.power = 'dim'")
    assert page.evaluate(anim) == "none" and page.evaluate(glow) == "none"
    page.evaluate("document.body.dataset.power = 'on'")
    assert page.evaluate(anim) == "blink"
    page.evaluate("document.documentElement.dataset.motion = 'reduced'")
    assert page.evaluate(anim) == "none"
    page.evaluate("document.documentElement.dataset.motion = 'full'; document.documentElement.dataset.glow = 'off'")
    assert page.evaluate(glow) == "none"
    assert page.errors == []


def test_spotify_source_shows_cast_hint_not_web_player(page):
    page.evaluate("""() => { const m = window.amberMock; m.state.now = {...m.state.now, source: 'spotify', title: '', artist: '',
                    album: '', playing: false, cover_url: null}; m.push(); }""")
    page.click("[data-tab=now]")
    page.wait_for_timeout(400)
    assert "CAST TO AMBER FROM THE SPOTIFY APP" in page.inner_text("#view")
    page.evaluate("""() => { const m = window.amberMock; m.state.now = {...m.state.now, title: 'So What', artist: 'Miles Davis, Bill Evans',
                    album: 'Kind of Blue'}; m.push(); }""")
    page.wait_for_timeout(600)
    text = page.inner_text("#view")
    assert "MILES DAVIS, BILL EVANS" in text and "CAST TO" not in text
    page.click("[data-tab=src]")
    page.wait_for_timeout(350)
    page.get_by_text("SPOTIFY").first.click()
    page.wait_for_timeout(200)
    assert page.errors == []
