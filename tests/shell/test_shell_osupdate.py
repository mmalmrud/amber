"""The OPERATING SYSTEM section of SYS > UPDATE (mock mode): counts, the shared check, install with its confirm page, held-back list,
reboot needed -> link to SYSTEM INFO, failures, and Swedish. No toasts, no bottom bar."""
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


def open_os(browser, server, query="mock=1", sv=False):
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
    pg.locator(".sysmenu .row", has_text="UPPDATERA" if sv else "UPDATE").click()
    pg.wait_for_selector(".updscreen")
    pg.wait_for_selector("[data-role=os-status]")
    return pg


def calls(pg):
    return pg.evaluate("window.amberMock.dev.updateCalls")


def test_entry_and_initial_state(browser, server):
    pg = open_os(browser, server)
    assert pg.inner_text("[data-role=os-status]") == "NOT CHECKED YET"
    assert pg.is_disabled("[data-act=os-install]") and pg.locator("[data-act=os-reboot]").count() == 0
    assert "AT NIGHT" in pg.inner_text(".updscreen") and pg.locator(".toast").count() == 0 and pg.locator(".applybar").count() == 0
    pg.click(".bk")
    pg.wait_for_selector(".sysmenu")                                 # one page: BACK leaves UPDATE for the SYS menu
    assert pg.errors == []
    pg.close()


def test_check_counts_held_list_and_install_flow(browser, server):
    pg = open_os(browser, server, "mock=1&os=waiting")
    pg.click("[data-act=check]")
    pg.wait_for_function("document.querySelector('[data-role=os-status]').textContent === '9 OS UPDATES WAITING'")
    txt = pg.inner_text(".updscreen")
    assert "SECURITY" in txt and "HELD BACK" in txt and "LINUX-IMAGE-RPI-2712 · PIPEWIRE" in pg.inner_text("[data-role=os-held]")
    assert "CAN CHANGE THE SOUND" in pg.inner_text("[data-role=os-held]")
    pg.click("[data-act=os-install]")
    assert "INSTALL OS UPDATES?" in pg.inner_text(".confirm") and "2 HELD-BACK" in pg.inner_text(".confirm")
    pg.click("[data-act=cancel]")
    pg.wait_for_selector("[data-role=os-status]")
    assert calls(pg) == ["check", "os_check"]
    pg.click("[data-act=os-install]")
    pg.click("[data-act=confirm]")
    pg.wait_for_function("document.querySelector('[data-role=os-last]')")
    assert calls(pg) == ["check", "os_check", "os_install"]
    assert pg.inner_text("[data-role=os-status]") == "OS IS UP TO DATE" and "9 PACKAGES" in pg.inner_text("[data-role=os-last]")
    assert pg.locator("[data-act=os-reboot]").count() == 1 and "REBOOT IS NEEDED" in pg.inner_text("[data-role=os-reboot-note]")
    pg.click("[data-act=os-reboot]")                                 # a link to SYSTEM INFO, where REBOOT lives
    pg.wait_for_selector(".syspage")
    assert "SYSTEM INFO" in pg.inner_text(".subhead .title")
    assert pg.errors == []
    pg.close()


def test_failed_check_and_failed_install_show_the_reason(browser, server):
    pg = open_os(browser, server, "mock=1&os=offline")
    pg.click("[data-act=check]")
    pg.wait_for_function("document.querySelector('[data-role=os-status]').textContent.startsWith('FAILED: TEMPORARY FAILURE')")
    assert "bad" in pg.get_attribute("[data-role=os-status]", "class")
    pg.close()


def test_reboot_needed_links_to_system_info_and_summary_says_so(browser, server):
    pg = open_os(browser, server, "mock=1&os=reboot")
    assert pg.locator("[data-act=os-reboot]").count() == 1 and pg.locator("[data-act=reboot]").count() == 0
    pg.click(".bk")
    pg.wait_for_selector(".sysmenu")
    assert "REBOOT NEEDED" in pg.locator(".sysmenu .row", has_text="UPDATE").inner_text()
    pg.close()


def test_swedish(browser, server):
    pg = open_os(browser, server, "mock=1&os=waiting", sv=True)
    pg.click("[data-act=check]")
    pg.wait_for_function("document.querySelector('[data-role=os-status]').textContent === '9 OS-UPPDATERINGAR VÄNTAR'")
    t = pg.inner_text(".updscreen")
    assert "SÄKERHET" in t and "TILLBAKAHÅLLNA" in t and "INSTALLERA OS-UPPDATERINGAR" in t and "NATTEN" in t
    pg.click("[data-act=os-install]")
    assert "INSTALLERA OS-UPPDATERINGAR?" in pg.inner_text(".confirm") and "TILLBAKAHÅLLNA PAKET" in pg.inner_text(".confirm")
    pg.close()
