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




def dim_fully(pg):
    # --dimmask lives on #app (set by fx.js from display.dim_level), so override it there
    pg.evaluate("document.getElementById('app').style.setProperty('--dimmask', '1'); document.body.dataset.power = 'dim'")
    pg.wait_for_timeout(1300)                                # #dim fades in over 1 s


def brightest(pg, clip):
    from io import BytesIO
    from PIL import Image
    img = Image.open(BytesIO(pg.screenshot(clip=clip))).convert("RGB")
    return max(max(p) for p in img.getdata())


FULL = {"x": 0, "y": 0, "width": 960, "height": 544}


def test_top_bar_is_covered_when_dimmed(page):
    assert brightest(page, {"x": 0, "y": 0, "width": 960, "height": 72}) > 40      # sanity: the bar is visible when on
    dim_fully(page)
    assert brightest(page, {"x": 0, "y": 0, "width": 960, "height": 72}) < 8


def test_open_sheet_is_covered_when_dimmed(page):
    page.click("[data-tab=src]")
    page.click(".srow:has-text('BLUETOOTH') .edit")
    page.click("[data-key='bluetooth.device_name']")
    page.wait_for_selector("[data-sheet=text] input")
    assert brightest(page, FULL) > 40
    dim_fully(page)
    assert brightest(page, FULL) < 8


def test_full_screen_overlay_z60_is_covered_when_dimmed(page):
    page.evaluate("""() => { const d = document.createElement('div'); d.className = 'btconfirm';
        d.innerHTML = '<div class="btkey">123456</div>'; document.getElementById('screen').appendChild(d); }""")
    assert brightest(page, FULL) > 40
    dim_fully(page)
    assert brightest(page, FULL) < 8


def test_press_while_dimmed_wakes(page):
    n = page.evaluate("window.amberMock.dev.wakes")
    page.keyboard.press("d")                                  # mock: display.power = dim
    page.wait_for_function("document.body.dataset.power === 'dim'")
    page.mouse.click(480, 300)
    page.wait_for_function("document.body.dataset.power === 'on'")
    assert page.evaluate("window.amberMock.dev.wakes") > n
