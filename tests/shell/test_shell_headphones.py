"""Headphone plug events (mock mode): never navigate, a chip + a DSP entry, the HEADPHONES page is a normal sub-page (EN + SV)."""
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


@pytest.fixture(params=["en", "sv"])
def page(request, browser, server):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    if request.param == "sv":
        pg.evaluate("() => { const m = window.amberMock; m.settings.values.display.language = 'sv'; m.pushSettings(); }")
        pg.wait_for_timeout(300)
    pg.lang = request.param
    yield pg
    assert pg.errors == []
    pg.close()


def plug(pg, on):
    pg.evaluate("on => window.amberMock.setHeadphones(on)", on)
    pg.wait_for_timeout(300)


def active(pg):
    return pg.evaluate("document.querySelector('.tab.active').dataset.tab")


def test_plug_does_not_change_tab(page):
    assert active(page) == "now"
    plug(page, True)
    assert active(page) == "now" and page.locator(".now .title").count() == 1
    assert page.locator("#st-hp").is_visible()                                # persistent chip, no toast
    assert page.locator("#note").is_hidden()
    plug(page, False)
    assert active(page) == "now" and page.locator("#st-hp").is_hidden()


def test_dsp_main_stays_reachable_and_hp_page_has_back(page):
    plug(page, True)
    page.click("[data-tab=dsp]")
    page.wait_for_selector(".dsp")
    assert page.locator("[data-preset]").count() >= 5 and page.locator(".eq .band").count() == 5
    assert page.locator("[data-row=crossover]").count() == 1
    page.click("[data-row=headphones]")
    page.wait_for_selector(".hpsub")
    assert page.locator(".subhead .bk").is_visible()
    assert page.inner_text(".subhead .crumb").endswith("HEADPHONES" if page.lang == "en" else "HÖRLURAR")
    page.click(".subhead .bk")
    page.wait_for_selector(".dsp")
    assert active(page) == "dsp" and page.locator("[data-preset]").count() >= 5


def test_encoder_reaches_the_entry_and_unplug_closes_the_page(page):
    plug(page, True)
    page.click("[data-tab=dsp]")
    page.wait_for_selector("[data-row=headphones]")
    page.keyboard.press("ArrowDown")                                          # enter NAV, then the encoder walks the focus stops
    for _ in range(12):
        if page.evaluate("document.querySelector('[data-row=headphones]').classList.contains('focus')"):
            break
        page.keyboard.press("ArrowRight")
    page.keyboard.press("Enter")
    page.wait_for_selector(".hpsub")
    plug(page, False)
    page.wait_for_selector(".dsp")
    assert active(page) == "dsp" and page.locator("[data-row=headphones]").count() == 0 and page.locator(".hpsub").count() == 0


def test_plug_while_on_dsp_or_hp_page_keeps_screen(page):
    page.click("[data-tab=dsp]")
    page.wait_for_selector(".dsp")
    plug(page, True)
    assert page.locator(".dsp").count() == 1 and page.locator(".hpsub").count() == 0
    assert page.locator("[data-row=headphones]").count() == 1
