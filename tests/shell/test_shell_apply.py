"""APPLY for a setting at apply level `install` (the sample rate): the note and its button show only while a rate is pending, the button asks
first (a short dropout, the panel restarts), then sends update.install and shows the RESTARTING shield until the new backend's state
arrives; a refused or failed install clears the shield, keeps the note and shows the error."""
import functools
import http.server
import json
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "pi_boot_snapshot.json"
STORE = "import('/js/store.js').then(m => m.store"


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
    pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(8000)
    pg.goto(server + "/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    yield pg
    assert pg.errors == []
    pg.context.close()


def store(pg, js):
    return pg.evaluate(f"{STORE}.{js})")


def set_rate(pg, v):
    pg.evaluate(f"import('/js/controls.js').then(m => m.setValue('audio.sample_rate', {v}))")


def calls(pg):
    return pg.evaluate("window.amberMock.dev.updateCalls")


def test_no_note_and_no_button_without_a_pending_rate(page):
    assert page.query_selector(".applybar") is None


def test_the_note_has_an_apply_button_only_while_a_rate_is_pending(page):
    set_rate(page, 96000)
    page.wait_for_selector(".applybar[data-need=install] [data-act=apply-install]")
    assert "NEEDS INSTALL" in page.inner_text(".applybar span") and page.inner_text("[data-act=apply-install]") == "APPLY"
    set_rate(page, 48000)                                                   # back to the running value: both go, as before
    page.wait_for_selector(".applybar", state="detached")
    assert calls(page) == []


def test_apply_asks_first_and_cancel_sends_nothing(page):
    set_rate(page, 96000)
    page.click("[data-act=apply-install]")
    page.wait_for_selector("[data-sheet=apply]")
    assert "APPLY SAMPLE RATE?" in page.inner_text("[data-sheet=apply] .stitle")
    assert "SHORT DROPOUT" in page.inner_text("[data-role=apply-text]")
    assert calls(page) == []
    page.click("[data-act=apply-cancel]")
    page.wait_for_selector("[data-sheet=apply]", state="detached")
    assert calls(page) == [] and page.is_visible(".applybar [data-act=apply-install]")
    assert page.is_hidden("#nolink")


def test_confirm_installs_shows_restarting_until_the_new_backend_and_the_note_goes(page):
    set_rate(page, 96000)
    page.click("[data-act=apply-install]")
    page.click("[data-act=apply-confirm]")
    page.wait_for_selector("#nolink:not([hidden])")
    assert page.inner_text("#nolink b") == "RESTARTING…"
    assert calls(page) == ["install"]
    store(page, "setConnected(false)")                                      # the installer restarts the backend
    page.evaluate("() => { window.amberMock.state.update.status = 'up_to_date'; window.amberMock.state.audio.rate_pending = null; }")
    store(page, "setConnected(true)")
    page.evaluate("window.amberMock.push()")
    page.wait_for_selector("#nolink", state="hidden")
    page.wait_for_selector(".applybar", state="detached")


def test_a_failed_install_clears_the_shield_keeps_the_note_and_shows_the_error(browser, server):
    pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
    pg.set_default_timeout(8000)
    pg.goto(server + "/index.html?mock=1&update=fail")
    pg.wait_for_selector(".now .title")
    set_rate(pg, 96000)
    pg.click("[data-act=apply-install]")
    pg.click("[data-act=apply-confirm]")
    pg.wait_for_selector(".applybar.bad")
    assert pg.is_hidden("#nolink")
    assert "INSTALL FAILED" in pg.inner_text(".applybar span") and "EXIT 1" in pg.inner_text(".applybar span")
    assert pg.is_visible("[data-act=apply-install]")                         # the note stays, and APPLY can be tried again
    pg.context.close()


def test_a_refused_install_clears_the_shield(page):
    page.evaluate("() => { window.amberMock.handlers['update.install'] = () => { throw new Error('an update is already being installed'); }; }")
    set_rate(page, 96000)
    page.click("[data-act=apply-install]")
    page.click("[data-act=apply-confirm]")
    page.wait_for_function("document.getElementById('nolink').hidden === true", timeout=3000)
    assert page.is_visible(".applybar [data-act=apply-install]")


def test_swedish(page):
    set_rate(page, 96000)
    page.wait_for_selector(".applybar [data-act=apply-install]")
    page.evaluate("import('/js/i18n.js').then(m => m.setLang('sv'))")          # the open note follows the language
    assert page.inner_text("[data-act=apply-install]") == "TILLÄMPA"
    assert "INSTALLATION" in page.inner_text(".applybar span")
    page.click("[data-act=apply-install]")
    assert page.inner_text("[data-sheet=apply] .stitle") == "TILLÄMPA SAMPLINGSFREKVENS?"
    assert "KORT LJUDBORTFALL" in page.inner_text("[data-role=apply-text]")
    page.click("[data-act=apply-confirm]")
    page.wait_for_selector("#nolink:not([hidden])")
    assert page.inner_text("#nolink b") == "STARTAR OM…"
