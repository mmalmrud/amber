"""UX2-28 network page layout, UX2-30 apply sub-menu, UX2-32 DISPLAY & IDLE (the pages pair)."""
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


def open_page(browser, server, lang):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    if lang == "sv":
        pg.click("[data-tab=sys]")
        pg.wait_for_timeout(350)
        pg.locator(".sysmenu .row").nth(2).click()
        pg.wait_for_timeout(350)
        pg.locator("[data-key='display.language']").locator("[data-val=sv]").click()
        pg.wait_for_timeout(400)
        pg.click("[data-tab=sys]")
        pg.wait_for_timeout(350)
    return pg


def sys_row(pg, n):
    pg.click("[data-tab=sys]")
    pg.wait_for_timeout(350)
    pg.locator(".sysmenu .row").nth(n).click()
    pg.wait_for_timeout(350)


def shot(pg, name, lang):
    out = Path(__file__).resolve().parents[2] / ".claude" / "screens" / "pages"
    out.mkdir(parents=True, exist_ok=True)
    pg.screenshot(path=str(out / f"{name}-{lang}-after.png"))


@pytest.mark.parametrize("lang", ["en", "sv"])
def test_ux2_28_network_layout_signal_text_and_disconnect_apart(browser, server, lang):
    pg = open_page(browser, server, lang)
    try:
        sys_row(pg, 3)
        pg.wait_for_selector(".netrow[data-ssid='Mock Home']")
        body = pg.inner_text(".netscreen")
        assert "█" not in body and "░" not in body
        assert "%" in pg.inner_text(".netrow[data-ssid='Mock Home'] .sg")
        assert pg.inner_text(".netrow[data-ssid='Mock Home'] .nm").startswith("> ")
        for sel, h in {".netbar .btn": 56, ".netrow": 58, ".netdanger .btn": 64, ".nettabs .btn": 64}.items():   # UX2-33 compacts bar and rows
            for b in pg.locator(sel).all():
                assert abs(b.bounding_box()["height"] - h) <= 1, sel
        # harmless actions in the bar; DISCONNECT apart (own block, below the bar), and it asks first
        bar = {e.get_attribute("data-act") for e in pg.locator(".netbar .btn").all()}
        assert {"wifi-toggle", "scan", "ipconfig"} <= bar and "wifi-disconnect" not in bar
        d = pg.locator("[data-act=wifi-disconnect]")
        assert d.evaluate("e => !!e.closest('.netdanger')")
        d.scroll_into_view_if_needed()
        d.click()
        assert pg.query_selector(".sheet [data-act=confirm]") is not None
        assert "disconnect" not in pg.evaluate("window.amberMock.dev.netCalls.map(c => c.cmd)")
        shot(pg, "network", lang)
        assert not pg.errors
    finally:
        pg.close()


@pytest.mark.parametrize("lang", ["en", "sv"])
def test_ux2_30_apply_menu_no_repeats_one_marker_focus_on_value(browser, server, lang):
    pg = open_page(browser, server, lang)
    try:
        sys_row(pg, 0)
        pg.click("[data-key='audio.sample_rate']")
        pg.wait_for_selector(".applymenu")
        pg.wait_for_timeout(100)
        ch = pg.locator("[data-role=choices]")
        assert ch.locator(".lbl").count() == 0
        assert "●" not in ch.inner_text()
        run = pg.locator("[data-role=running]")
        assert run.evaluate("e => !e.classList.contains('row') && getComputedStyle(e).pointerEvents === 'none'")
        assert pg.evaluate("import('/js/focus.js').then(m => m.focus.index())") == 1          # the choices, not BACK / RETURN
        pg.evaluate("import('/js/focus.js').then(m => m.focus.show())")
        assert pg.evaluate("document.querySelector('.applymenu .focus')?.dataset.role") == "choices"       # the frame is on the choices, not RETURN / APPLY
        shot(pg, "apply", lang)
        assert not pg.errors
    finally:
        pg.close()


def timers(pg):
    return pg.evaluate("import('/js/store.js').then(m => ['dim_after_min','off_after_min','standby_after_min'].map(k => m.store.get('display.' + k)))")


@pytest.mark.parametrize("lang", ["en", "sv"])
def test_ux2_32_idle_group_labels_and_timer_order(browser, server, lang):
    pg = open_page(browser, server, lang)
    try:
        sys_row(pg, 2)
        pg.wait_for_selector("[data-idle-group]")
        g = pg.locator("[data-idle-group]")
        txt = g.inner_text()
        assert ("BLANK SCREEN" not in txt.upper()) and ("AT SCREEN OFF" in txt or "VID SKÄRM AV" in txt)
        assert g.locator("[data-role=blank-note]").count() == 1 and g.locator("[data-role=idle-order]").count() == 1
        assert timers(pg) == [2, 10, 30]
        # dim 15 min pushes SCREEN OFF and STANDBY to longer steps
        for _ in range(5):
            pg.click("[data-key='display.dim_after_min'] .arr:last-child")
        pg.wait_for_timeout(500)
        d, o, s = timers(pg)
        assert d == 15 and o > d and s > o, (d, o, s)
        # STANDBY down to 10 min pulls SCREEN OFF and DIM below it
        for _ in range(8):
            if timers(pg)[2] <= 10:
                break
            pg.click("[data-key='display.standby_after_min'] .arr:first-child")
            pg.wait_for_timeout(250)
        pg.wait_for_timeout(300)
        d, o, s = timers(pg)
        assert (d == 0 or d < o) and (o == 0 or o < s) and s <= 10, (d, o, s)
        shot(pg, "idle", lang)
        assert not pg.errors
    finally:
        pg.close()
