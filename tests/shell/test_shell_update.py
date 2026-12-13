"""SYS > UPDATE: version / last check / status, the automatic-updates toggle, CHECK FOR UPDATES, UPDATE NOW with its confirm page,
and REBOOT / RESTART BACKEND confirm pages (mock mode)."""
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


def open_update(browser, server, query="mock=1"):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?{query}")
    pg.wait_for_selector(".now .title")
    pg.click("[data-tab=sys]")
    pg.locator(".sysmenu .row", has_text="UPDATE").click()
    pg.wait_for_selector(".updscreen")
    return pg


def calls(pg, key="updateCalls"):
    return pg.evaluate(f"window.amberMock.dev.{key}")


def test_update_row_in_the_sys_menu_and_screen_content(browser, server):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.goto(f"{server}/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    pg.click("[data-tab=sys]")
    assert "UPDATE" in pg.inner_text(".sysmenu")
    pg.close()
    pg = open_update(browser, server)
    text = pg.inner_text(".updscreen")
    assert "A44826F" in text and "2026-12-09" in text and "LAST CHECK" in text and "NEVER" in text and "NOT CHECKED YET" in text
    assert "AUTOMATIC UPDATES" in text and "[ ] OFF" in text and "REBOOT" in text and "RESTART BACKEND" in text
    assert pg.is_disabled("[data-act=update-now]")                  # nothing to install yet
    assert pg.errors == []
    pg.close()


def test_automatic_updates_toggle_sets_the_setting(browser, server):
    pg = open_update(browser, server)
    pg.click("[data-key='system.auto_update']")
    pg.wait_for_function("window.amberMock.settings.values.system.auto_update === true")
    assert "[X] ON" in pg.inner_text("[data-key='system.auto_update']")
    pg.close()


def test_check_up_to_date(browser, server):
    pg = open_update(browser, server)
    pg.click("[data-act=check]")
    pg.wait_for_function("document.querySelector('[data-role=status]').textContent === 'UP TO DATE'")
    assert calls(pg) == ["check"] and "TODAY" in pg.inner_text(".updscreen")
    assert pg.is_disabled("[data-act=update-now]")
    pg.close()


def test_check_finds_update_then_update_now_needs_confirm(browser, server):
    pg = open_update(browser, server, "mock=1&update=available")
    pg.click("[data-act=check]")
    pg.wait_for_function("document.querySelector('[data-role=status]').textContent.startsWith('UPDATE AVAILABLE: B123456')")
    assert not pg.is_disabled("[data-act=update-now]")
    pg.click("[data-act=update-now]")
    box = pg.inner_text(".confirm")
    assert "UPDATE NOW?" in box and "PLAYBACK STOPS" in box and "RELOADS" in box
    assert calls(pg) == ["check"]
    pg.click("[data-act=cancel]")                                   # cancel: back on the screen, nothing started
    pg.wait_for_selector(".updscreen")
    assert calls(pg) == ["check"]
    pg.click("[data-act=update-now]")
    pg.click("[data-act=confirm]")
    pg.wait_for_function("window.amberMock.state.update.status === 'applying'")
    assert calls(pg) == ["check", "apply"]
    pg.wait_for_function("document.querySelector('[data-role=status]').textContent.startsWith('INSTALLING')")
    assert pg.is_disabled("[data-act=check]") and pg.is_disabled("[data-act=update-now]")
    pg.close()


def test_offline_check_and_failed_update_show_the_reason(browser, server):
    pg = open_update(browser, server, "mock=1&update=offline")
    pg.click("[data-act=check]")
    pg.wait_for_function("document.querySelector('[data-role=status]').textContent.startsWith('FAILED: CANNOT REACH')")
    assert "bad" in pg.get_attribute("[data-role=status]", "class")
    pg.close()
    pg = open_update(browser, server, "mock=1&update=fail")
    pg.evaluate("window.amberMock.state.update.status = 'available'; window.amberMock.state.update.available = 'b123456'; window.amberMock.state.update.behind = 1; window.amberMock.push()")
    pg.click("[data-act=update-now]")
    pg.click("[data-act=confirm]")
    pg.wait_for_function("document.querySelector('[data-role=status]').textContent.includes('JOURNALCTL -U AMBER-UPDATE.SERVICE')")
    pg.close()


@pytest.mark.parametrize("act,title,cmd", [("reboot", "REBOOT?", "reboot"), ("restart", "RESTART BACKEND?", "restart")])
def test_reboot_and_restart_need_confirm(browser, server, act, title, cmd):
    pg = open_update(browser, server)
    pg.click(f"[data-act={act}]")
    assert title in pg.inner_text(".confirm") and calls(pg, "systemCalls") == []
    pg.click("[data-act=cancel]")
    pg.wait_for_selector(".updscreen")
    assert calls(pg, "systemCalls") == []
    pg.click(f"[data-act={act}]")
    pg.click("[data-act=confirm]")
    pg.wait_for_selector(".updscreen")
    assert calls(pg, "systemCalls") == [cmd]
    pg.close()



def test_changelog_line_shows_the_new_commit_subjects_and_reboot_asks_first(browser, server):
    pg = open_update(browser, server, "mock=1&update=available")
    assert pg.locator("[data-role=changelog]").count() == 0                  # nothing known before a check
    pg.click("[data-act=check]")
    pg.wait_for_selector("[data-role=changelog]")
    assert pg.inner_text("[data-role=changelog]") == "NEW: FIX THE NAS ADD FLOW · BIGGER NOW TEXT"
    h = pg.evaluate("() => { const e = document.querySelector('.updscreen'); return e.scrollHeight <= e.clientHeight + 1; }")
    assert h
    pg.click("[data-act=reboot]")                                            # REBOOT goes through a confirmation page, nothing is sent yet
    assert "REBOOT?" in pg.inner_text(".confirm") and calls(pg, "systemCalls") == []
    pg.click("[data-act=cancel]")
    pg.wait_for_selector(".updscreen")
    assert calls(pg, "systemCalls") == []
    pg.close()
