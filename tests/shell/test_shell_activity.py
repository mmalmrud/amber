"""Every interaction reports activity (display.wake) so the backend's dim/sleep timers restart; throttled to 1/s (mock mode)."""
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
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    pg.wait_for_timeout(1200)          # let any startup activity pass the throttle window
    yield pg
    pg.close()


def wakes(pg):
    return pg.evaluate("window.amberMock.dev.wakes")


def test_tap_on_empty_area_sends_activity_once_per_second(page):
    n = wakes(page)
    page.mouse.click(480, 300)         # a tap that triggers no command of its own
    page.wait_for_timeout(100)
    assert wakes(page) == n + 1
    for _ in range(5):
        page.mouse.click(480, 300)     # inside the throttle window
    page.wait_for_timeout(100)
    assert wakes(page) == n + 1
    page.wait_for_timeout(1100)
    page.mouse.click(480, 300)
    page.wait_for_timeout(100)
    assert wakes(page) == n + 2


def test_wheel_scroll_sends_activity(page):
    n = wakes(page)
    page.mouse.move(480, 300)
    page.mouse.wheel(0, 200)
    page.wait_for_timeout(100)
    assert wakes(page) == n + 1


def test_key_sends_activity(page):
    n = wakes(page)
    page.keyboard.press("Shift")
    page.wait_for_timeout(100)
    assert wakes(page) == n + 1


def test_drag_keeps_reporting_throttled(page):
    n = wakes(page)
    page.mouse.move(300, 300)
    page.mouse.down()
    for i in range(30):
        page.mouse.move(300, 300 + i * 5)
        page.wait_for_timeout(100)      # a 3 s drag
    page.mouse.up()
    sent = wakes(page) - n
    assert 2 <= sent <= 6      # throttled: far fewer than the 30 moves
