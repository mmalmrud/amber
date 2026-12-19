"""SYS > SYSTEM INFO (mock mode): the resource monitor page (CPU, RAM, storage, uptime, version), its 2 s polling that stops when the page closes,
and POWER DOWN / REBOOT living only on this page, behind their confirm pages, reachable with the knob."""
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
def opened(browser, server):
    pages = []

    def go(query="mock=1", lang=None):
        pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.set_default_timeout(8000)
        pg.goto(f"{server}/index.html?{query}")
        pg.wait_for_selector(".now .title")
        pg.click("[data-tab=sys]")
        pg.wait_for_timeout(350)
        if lang:
            pg.locator(".sysmenu .row").nth(2).click()
            pg.wait_for_timeout(300)
            pg.locator(f"[data-key='display.language'] [data-val={lang}]").click()
            pg.wait_for_timeout(400)
            pg.click("[data-tab=now]")
            pg.click("[data-tab=sys]")
            pg.wait_for_selector(".sysmenu")
        pg.locator(".sysmenu .row").nth(6).click()
        pg.wait_for_selector(".syspage")
        pg.wait_for_timeout(300)
        pages.append(pg)
        return pg
    yield go
    for pg in pages:
        pg.context.close()


def knob(pg, name, **data):
    pg.evaluate("([n, d]) => window.amberMock.event(n, d)", [name, data])
    pg.wait_for_timeout(60)


def polls(pg):
    return pg.evaluate("window.amberMock.dev.statsCalls || 0")


def test_page_shows_cpu_ram_storage_uptime_version(opened):
    pg = opened()
    assert pg.inner_text(".subhead .title") == "SYS > SYSTEM INFO"
    cpu = pg.inner_text("[data-m=cpu]")
    assert "CPU" in cpu and " %" in cpu and "51 °C" in cpu
    assert "1." in pg.inner_text("[data-m=ram] .mv") and "/ 7.9 GB" in pg.inner_text("[data-m=ram] .mv")
    assert "11.4 / 58 GB" in pg.inner_text("[data-m=st-root] .mv") or "11.4 / 58.0 GB" in pg.inner_text("[data-m=st-root] .mv")
    assert pg.locator("[data-m^=st-]").count() == 1                      # the data dir is on the same filesystem
    assert pg.inner_text("[data-role=uptime]").startswith("3D 04:1") and pg.inner_text("[data-role=version]") == "A44826F"
    assert pg.evaluate("parseFloat(document.querySelector('[data-m=cpu] .mfill').style.width)") > 0
    assert pg.errors == []


def test_second_filesystem_and_missing_temperature(opened):
    pg = opened("mock=1&stats=data")
    assert pg.locator("[data-m^=st-]").count() == 2 and "402 / 931 GB" in pg.inner_text("[data-m=st-data]")
    pg2 = opened("mock=1&stats=notemp")
    assert "°C" not in pg2.inner_text("[data-m=cpu]")


def test_polls_every_two_seconds_only_while_open(opened):
    pg = opened()
    n0 = polls(pg)
    v0 = pg.inner_text("[data-m=cpu] .mv")
    pg.wait_for_timeout(4300)
    assert polls(pg) >= n0 + 2 and pg.inner_text("[data-m=cpu] .mv") != v0
    pg.click(".subhead .bk")
    pg.wait_for_selector(".sysmenu")
    n1 = polls(pg)
    pg.wait_for_timeout(4300)
    assert polls(pg) == n1                                              # BACK stopped the polling
    pg.click("[data-tab=now]")
    pg.click("[data-tab=sys]")
    pg.locator(".sysmenu .row").nth(6).click()
    pg.wait_for_selector(".syspage")
    pg.click("[data-tab=dsp]")
    n2 = polls(pg)
    pg.wait_for_timeout(4300)
    assert polls(pg) == n2                                              # so did leaving the tab


def test_power_down_only_here_and_still_confirms(opened):
    pg = opened()
    pg.click("[data-act=poweroff]")
    assert "POWER DOWN?" in pg.inner_text(".confirm")
    pg.click(".confirm .btn:first-child")                               # CANCEL: back to the page, nothing sent
    pg.wait_for_selector(".syspage")
    pg.wait_for_timeout(1600)
    assert pg.evaluate("document.body.dataset.power") != "off"
    pg.click("[data-act=poweroff]")
    pg.click(".confirm .btn.on")
    pg.wait_for_function("document.body.dataset.power === 'off'")
    assert pg.errors == []


def test_reboot_asks_first_and_returns_to_the_page(opened):
    pg = opened()
    pg.click("[data-act=reboot]")
    assert "REBOOT?" in pg.inner_text(".confirm") and pg.evaluate("window.amberMock.dev.systemCalls") == []
    pg.click("[data-act=cancel]")
    pg.wait_for_selector(".syspage")
    assert pg.evaluate("window.amberMock.dev.systemCalls") == []
    pg.click("[data-act=reboot]")
    pg.click("[data-act=confirm]")
    pg.wait_for_selector(".syspage")
    assert pg.evaluate("window.amberMock.dev.systemCalls") == ["reboot"]


def test_knob_reaches_back_reboot_and_power_down_and_focus_survives_polling(opened):
    pg = opened()
    knob(pg, "encoder_push")                                            # NAV
    seen = []
    for _ in range(4):
        seen.append(pg.locator("#view .focus").inner_text().strip())
        knob(pg, "encoder", delta=1)
    assert seen[0].endswith("BACK") and "RESTART PLAYER" in seen[1] and seen[2].endswith("REBOOT") and "POWER DOWN" in seen[3]
    pg.wait_for_timeout(2600)                                           # a poll in between must not move the focus
    assert "POWER DOWN" in pg.locator("#view .focus").inner_text()
    knob(pg, "encoder_push")
    pg.wait_for_selector(".confirm")
    assert "POWER DOWN?" in pg.inner_text(".confirm")


@pytest.mark.parametrize("lang", [None, "sv"])
def test_no_overflow_and_buttons_visible(opened, lang):
    pg = opened("mock=1&stats=data", lang=lang)
    if lang:
        assert pg.inner_text(".subhead .title") == "SYSTEM > ENHET" and "MINNE" in pg.inner_text(".syspage") and "DRIFTTID" in pg.inner_text(".syspage")
    view = pg.locator("#view").bounding_box()
    for sel in ("[data-act=reboot]", "[data-act=poweroff]", "[data-m=st-data]", ".subhead .bk"):
        b = pg.locator(sel).bounding_box()
        assert b["x"] >= view["x"] and b["x"] + b["width"] <= view["x"] + view["width"] + 1, sel
        assert b["y"] + b["height"] <= view["y"] + view["height"] + 1, sel
    assert pg.evaluate("(() => { const e = document.querySelector('.syspage'); return e.scrollWidth <= e.clientWidth + 1 && e.scrollHeight <= e.clientHeight + 1; })()")
    for el in pg.locator(".syspage .meter .mh span, .syspage .row span, .syspage .btn").all():
        assert el.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    assert pg.errors == []
