"""UX2-17 / 18 / 20: tappable things do not look disabled, the browse error state is a real RETRY button with a cause line and SEARCH off,
and the NO LINK banner is a 28 px row that leaves BACK usable."""
import functools
import http.server
import os
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
SHOTS = os.environ.get("AMBER_SHOTS")
TAG = os.environ.get("AMBER_SHOT_TAG", "after")
LANGS = ["en", "sv"]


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


@pytest.fixture(params=LANGS)
def page(request, browser, server):
    pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.lang = request.param
    pg.goto(f"{server}/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    if pg.lang == "sv":
        pg.evaluate("import('/js/i18n.js').then(m => m.setLang('sv'))")
        pg.wait_for_timeout(200)
    yield pg
    pg.context.close()


def shot(pg, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        pg.wait_for_timeout(400)
        pg.screenshot(path=str(Path(SHOTS) / f"{pg.lang}-{name}-{TAG}.png"))


def mock(pg, js):
    pg.evaluate(f"() => {{ const m = window.amberMock, s = m.state; {js}; m.push(); }}")


def link(pg, up):
    pg.evaluate(f"import('/js/store.js').then(m => m.store.setConnected({'true' if up else 'false'}))")


def test_ux2_17_tappable_does_not_look_disabled(page):
    pg = page
    mock(pg, "s.nas.servers = []")
    pg.click("[data-tab=src]")
    pg.wait_for_selector(".src .row")
    row = pg.locator(".src .row.setup")
    assert row.count() == 1
    text = row.inner_text()
    assert ("SET UP NAS" if pg.lang == "en" else "STÄLL IN NAS") in text and "NOT SET UP" not in text
    color = lambda sel: pg.evaluate(f"getComputedStyle(document.querySelector('{sel}')).color")
    assert color(".src .row.setup span") == color(".src .row.act span, .src .row:not(.setup) span")     # same colour as a live row
    assert pg.evaluate("document.querySelector('.src .row.setup .st').getBoundingClientRect().height") > 0
    shot(pg, "17-src")
    pg.click(".shead .srch")                                   # search with NAS unset: the toggle is an action too
    pg.wait_for_selector(".stog")
    d = pg.locator(".stog.d")
    assert d.inner_text().startswith("+ ")
    assert pg.evaluate("e => getComputedStyle(e).borderTopStyle", d.element_handle()) == "solid"
    assert pg.evaluate("e => getComputedStyle(e).color", d.element_handle()) == pg.evaluate("e => getComputedStyle(e).color", pg.locator(".stog:not(.on):not(.d)").first.element_handle())
    shot(pg, "17-search")
    assert pg.errors == []


def test_ux2_18_error_state_has_a_real_retry_button(page):
    pg = page
    pg.evaluate("window.amberMock.dev.fail = 'Spotify API unreachable: ClientConnectorError'")
    pg.click("[data-tab=src]")
    pg.get_by_text("SPOTIFY").first.click()
    pg.wait_for_selector(".neterr .retry")
    btn = pg.locator(".neterr .retry")
    assert btn.bounding_box()["height"] == 64
    assert pg.evaluate("e => getComputedStyle(e).borderTopWidth", btn.element_handle()) == "2px"
    assert btn.inner_text() == ("RETRY" if pg.lang == "en" else "FÖRSÖK IGEN")
    msg = pg.locator(".neterr .em")
    assert pg.evaluate("e => getComputedStyle(e).fontSize", msg.element_handle()) == "32px"
    assert msg.inner_text() == ("NETWORK DOWN: CANNOT REACH SPOTIFY" if pg.lang == "en" else "NÄTET ÄR NERE: KAN INTE NÅ SPOTIFY")
    cause = pg.locator(".neterr .ec").inner_text()
    assert ("THE SERVICE DID NOT ANSWER" in cause) if pg.lang == "en" else ("TJÄNSTEN SVARADE INTE" in cause)     # Wi-Fi is up in the mock: the service failed
    assert pg.locator("[data-act=search]").evaluate("e => e.classList.contains('dis')")      # header SEARCH is off while the error shows
    shot(pg, "18-service")
    mock(pg, "s.network.wifi.state = 'disconnected'; s.network.wifi.ssid = null; s.network.ethernet.connected = false")
    pg.wait_for_function("document.querySelector('.neterr .ec').textContent.match(/OFFLINE/)")
    shot(pg, "18-offline")
    pg.evaluate("window.amberMock.dev.fail = null")
    pg.click(".neterr .retry")
    pg.wait_for_selector(".brow.br-b")
    assert not pg.locator("[data-act=search]").evaluate("e => e.classList.contains('dis')")
    assert pg.errors == []


def test_ux2_20_link_banner_leaves_back_usable(page):
    pg = page
    pg.click("[data-tab=src]")
    pg.get_by_text("SPOTIFY").first.click()
    pg.wait_for_selector(".bhead .bk")
    bk0 = pg.locator(".bhead .bk").bounding_box()
    link(pg, False)
    pg.wait_for_selector("#nolink:not([hidden])")
    ban = pg.locator("#nolink").bounding_box()
    assert ban["height"] == 28 and ban["width"] == 960
    bk = pg.locator(".bhead .bk").bounding_box()
    assert bk["y"] >= ban["y"] + ban["height"] - 0.5 and bk["y"] == bk0["y"] + 28           # pushed down, not covered
    assert pg.evaluate("(() => { const b = document.querySelector('.bhead .bk').getBoundingClientRect(); return document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2).closest('.bk') !== null; })()")
    assert float(pg.evaluate("getComputedStyle(document.querySelector('.bhead .bk')).opacity")) == 1
    assert pg.evaluate("getComputedStyle(document.querySelector('.bhead .btn.big:not(.bk)')).pointerEvents") == "none"      # the others are dim and inert
    assert float(pg.evaluate("getComputedStyle(document.querySelector('.blist')).opacity")) < 0.5
    shot(pg, "20-sub")
    pg.click(".bhead .bk")
    pg.wait_for_selector(".src .srow")                         # BACK acts without a link
    shot(pg, "20-tab")
    link(pg, True)
    pg.wait_for_selector("#nolink", state="hidden")
    assert pg.errors == []


def test_ux2_20_encoder_skips_dimmed_controls_but_keeps_back(page):
    pg = page
    pg.click("[data-tab=src]")
    pg.get_by_text("SPOTIFY").first.click()
    pg.wait_for_selector(".bhead .bk")
    pg.wait_for_selector(".brow")
    link(pg, False)
    pg.wait_for_selector("#nolink:not([hidden])")
    pg.keyboard.press("ArrowDown")                               # first press enters NAV
    pg.wait_for_timeout(100)
    seen = set()
    for _ in range(6):
        pg.keyboard.press("ArrowDown")
        pg.wait_for_timeout(60)
        seen.add(pg.evaluate("(() => { const f = document.querySelector('#view .focus'); return f ? (f.classList.contains('bk') ? 'bk' : 'other') : 'none'; })()"))
    assert seen <= {"bk"}, seen                                    # the ring only holds BACK while the link is down
    pg.keyboard.press("Enter")
    pg.wait_for_selector(".src .srow")                             # and a push on BACK acts
    link(pg, True)
    pg.wait_for_selector("#nolink", state="hidden")
