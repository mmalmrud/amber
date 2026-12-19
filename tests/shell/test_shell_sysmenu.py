"""SYS menu structure (UX2-11) and the single UPDATE page (UX2-12), mock mode, EN + SV: one route per item, no duplicate REBOOT, a real
UPDATE summary, one CHECK that checks both, installs behind confirm pages, reachable with the knob."""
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


def open_sys(browser, server, query="mock=1", sv=False):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?{query}")
    pg.wait_for_selector(".now .title")
    if sv:
        pg.evaluate("import('/js/controls.js').then(m => m.setValue('display.language', 'sv'))")
        pg.wait_for_function("document.documentElement.lang === 'sv'")
    pg.click("[data-tab=sys]")
    pg.wait_for_selector(".sysmenu")
    return pg


def names(pg):
    return [n.replace("> ", "") for n in pg.locator(".sysmenu .row > span:first-child").all_inner_texts()]


def test_menu_order_and_all_rows_fit(browser, server):
    pg = open_sys(browser, server)
    assert names(pg) == ["AUDIO SETTINGS", "OUTPUTS", "DISPLAY & IDLE", "NETWORK", "UPDATE", "ROOM CORRECTION", "SYSTEM INFO"]
    last = pg.locator(".sysmenu .row").last.bounding_box()
    assert last["y"] + last["height"] <= 544                          # nothing cut off
    pg.close()


def test_output_mode_has_one_home_under_outputs(browser, server):
    pg = open_sys(browser, server)
    assert "OUTPUT MODE" not in pg.inner_text(".sysmenu")
    pg.locator(".sysmenu .row", has_text="OUTPUTS").click()
    pg.click("[data-row=mode]")
    pg.wait_for_function("document.querySelector('.subhead .title')?.textContent === 'SYS / OUTPUTS / OUTPUT MODE'")
    pg.click(".bk")
    pg.wait_for_selector("[data-row=mode]")                           # back to OUTPUTS, not the SYS menu
    assert pg.errors == []
    pg.close()


def test_sample_rate_unit_is_the_same_in_menu_and_page(browser, server):
    pg = open_sys(browser, server)
    assert "48 kHz" in pg.locator(".sysmenu .row", has_text="AUDIO").inner_text()
    pg.locator(".sysmenu .row", has_text="AUDIO").click()
    pg.wait_for_selector(".scroll .row")
    txt = pg.inner_text("#view")
    assert "48 kHz" in txt and "48000" not in txt
    pg.close()


def test_reboot_only_on_system_info_and_update_links_there(browser, server):
    pg = open_sys(browser, server, "mock=1&os=reboot")
    pg.locator(".sysmenu .row", has_text="UPDATE").click()
    pg.wait_for_selector(".updscreen")
    assert pg.locator("[data-act=reboot], [data-act=restart]").count() == 0
    assert "REBOOT" in pg.inner_text("[data-role=os-reboot-note]")
    pg.click("[data-act=os-reboot]")
    pg.wait_for_selector(".syspage")
    assert pg.locator("[data-act=reboot]").count() == 1 and pg.locator("[data-act=restart]").count() == 1
    assert "RESTART PLAYER" in pg.inner_text(".syspage") and "BACKEND" not in pg.inner_text(".syspage")
    pg.click("[data-act=restart]")
    assert "RESTART PLAYER?" in pg.inner_text(".confirm") and pg.evaluate("window.amberMock.dev.systemCalls") == []
    pg.click("[data-act=confirm]")
    pg.wait_for_selector(".syspage")
    assert pg.evaluate("window.amberMock.dev.systemCalls") == ["restart"]
    pg.close()


def test_update_summary_is_real(browser, server):
    pg = open_sys(browser, server)
    row = pg.locator(".sysmenu .row", has_text="UPDATE")
    assert "VERSION · AUTO" not in row.inner_text() and "A44826F" in row.inner_text() and "NOT CHECKED YET" in row.inner_text()
    pg.locator(".sysmenu .row", has_text="UPDATE").click()
    pg.click("[data-act=check]")
    pg.wait_for_function("document.querySelector('[data-role=status]').textContent === 'UP TO DATE'")
    pg.click(".bk")
    pg.wait_for_selector(".sysmenu")
    assert "A44826F · UP TO DATE" in pg.locator(".sysmenu .row", has_text="UPDATE").inner_text()
    pg.close()
    pg = open_sys(browser, server, "mock=1&os=waiting")
    pg.locator(".sysmenu .row", has_text="UPDATE").click()
    pg.click("[data-act=check]")
    pg.wait_for_function("document.querySelector('[data-role=os-status]').textContent === '9 OS UPDATES WAITING'")
    pg.click(".bk")
    pg.wait_for_selector(".sysmenu")
    assert "9 OS UPDATES WAITING" in pg.locator(".sysmenu .row", has_text="UPDATE").inner_text()
    pg.close()


def test_single_check_covers_both_and_installs_use_confirm_pages(browser, server):
    pg = open_sys(browser, server, "mock=1&os=waiting&update=available")
    pg.locator(".sysmenu .row", has_text="UPDATE").click()
    pg.wait_for_selector(".updscreen")
    t = pg.inner_text(".updscreen")
    assert t.count("CHECK FOR UPDATES") == 1 and "AMBER" in t and "OPERATING SYSTEM" in t
    assert pg.is_disabled("[data-act=update-now]") and pg.is_disabled("[data-act=os-install]")
    pg.click("[data-act=check]")
    pg.wait_for_function("document.querySelector('[data-role=os-status]').textContent === '9 OS UPDATES WAITING' && document.querySelector('[data-role=status]').textContent.startsWith('UPDATE AVAILABLE')")
    assert pg.evaluate("window.amberMock.dev.updateCalls") == ["check", "os_check"]
    pg.click("[data-act=os-install]")                                 # confirm page first, nothing sent
    assert "INSTALL OS UPDATES?" in pg.inner_text(".confirm")
    pg.click("[data-act=cancel]")
    pg.wait_for_selector(".updscreen")
    pg.click("[data-act=update-now]")
    assert "UPDATE AMBER?" in pg.inner_text(".confirm") and pg.evaluate("window.amberMock.dev.updateCalls") == ["check", "os_check"]
    pg.click("[data-act=confirm]")
    pg.wait_for_function("window.amberMock.dev.updateCalls.includes('apply')")
    assert pg.locator(".toast, .applybar").count() == 0 and pg.errors == []
    pg.close()


def knob(pg, name, **data):
    pg.evaluate("([n, d]) => window.amberMock.event(n, d)", [name, data])
    pg.wait_for_timeout(60)


def test_encoder_reaches_every_update_action(browser, server):
    pg = open_sys(browser, server, "mock=1&os=waiting&update=available")
    pg.locator(".sysmenu .row", has_text="UPDATE").click()
    pg.click("[data-act=check]")
    pg.wait_for_function("document.querySelector('[data-role=os-status]').textContent === '9 OS UPDATES WAITING' && !document.querySelector('[data-act=update-now]').disabled")
    knob(pg, "encoder_push")                                          # NAV
    seen = []
    for _ in range(6):
        seen.append(pg.locator("#view .focus").inner_text().strip())
        knob(pg, "encoder", delta=1)
    joined = " | ".join(seen)
    assert seen[0].endswith("BACK") and "CHECK FOR UPDATES" in joined and "UPDATE AMBER" in joined and "INSTALL OS UPDATES" in joined
    pg.close()


def test_swedish(browser, server):
    pg = open_sys(browser, server, "mock=1&os=waiting", sv=True)
    assert names(pg) == ["LJUDINSTÄLLNINGAR", "UTGÅNGAR", "SKÄRM & VILA", "NÄTVERK", "UPPDATERA", "RUMSKORRIGERING", "ENHET"]
    assert "48 kHz" in pg.inner_text(".sysmenu")
    pg.locator(".sysmenu .row", has_text="UPPDATERA").click()
    pg.click("[data-act=check]")
    pg.wait_for_function("document.querySelector('[data-role=os-status]').textContent === '9 OS-UPPDATERINGAR VÄNTAR'")
    t = pg.inner_text(".updscreen")
    assert "OPERATIVSYSTEM" in t and "UPPDATERA AMBER" in t and "INSTALLERA OS-UPPDATERINGAR" in t
    pg.click("[data-act=os-install]")
    assert "INSTALLERA OS-UPPDATERINGAR?" in pg.inner_text(".confirm")
    pg.close()
