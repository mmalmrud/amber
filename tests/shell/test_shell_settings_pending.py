"""Restart-level audio settings (bits, dither, resampler, limiter, volumes) get the sample-rate treatment: the RESTART NEEDED note follows
state.audio.pending, so it shows only while a value differs from the running one, goes when it is switched back, and its button restarts."""
import json
import functools
import http.server
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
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





def setv(pg, key, v):
    pg.evaluate(f"import('/js/controls.js').then(m => m.setValue('{key}', {json.dumps(v)}))")


SETTINGS = [("audio.output_bits", 16), ("audio.dither", "off"), ("audio.resampler", "fast"), ("audio.limiter_enabled", False),
            ("audio.limiter_db", -3), ("audio.max_volume_db", -12), ("audio.startup_volume_db", -50)]


@pytest.mark.parametrize("key,other", SETTINGS)
def test_switch_and_switch_back_clears_the_note(page, key, other):
    run = page.evaluate(f"window.amberMock.settings.values.{key}")
    assert page.query_selector(".applybar") is None
    setv(page, key, other)
    page.wait_for_selector(".applybar[data-need=restart]")
    assert "RESTART NEEDED" in page.inner_text(".applybar")
    setv(page, key, run)
    page.wait_for_selector(".applybar", state="detached")


def test_the_note_stays_until_every_changed_setting_is_back(page):
    setv(page, "audio.output_bits", 16)
    setv(page, "audio.limiter_db", -3)
    page.wait_for_selector(".applybar[data-need=restart]")
    setv(page, "audio.output_bits", 24)
    page.wait_for_timeout(200)
    assert page.query_selector(".applybar[data-need=restart]") is not None
    setv(page, "audio.limiter_db", -1)
    page.wait_for_selector(".applybar", state="detached")


def test_apply_confirms_then_restarts_and_cancel_sends_nothing(page):
    setv(page, "audio.output_bits", 16)
    page.click("[data-act=apply-restart]")
    page.click("[data-act=apply-cancel]")
    page.wait_for_selector("[data-sheet=apply]", state="detached")
    assert (page.evaluate("window.amberMock.dev.sysCalls") or []) == [] and page.query_selector(".applybar") is not None
    page.click("[data-act=apply-restart]")
    page.click("[data-act=apply-confirm]")
    page.wait_for_selector("#nolink:not([hidden])")
    assert page.inner_text("#nolink b") == "RESTARTING…"
    assert page.evaluate("window.amberMock.dev.sysCalls") == ["restart"]


def test_rate_and_bits_together_show_the_restart_note_first(page):
    setv(page, "audio.sample_rate", 96000)
    page.wait_for_selector(".applybar[data-need=install]")
    setv(page, "audio.output_bits", 16)
    page.wait_for_selector(".applybar[data-need=restart]")
    setv(page, "audio.output_bits", 24)
    page.wait_for_selector(".applybar[data-need=install]")


def test_swedish(page):
    setv(page, "audio.output_bits", 16)
    page.wait_for_selector(".applybar[data-need=restart]")
    page.evaluate("import('/js/i18n.js').then(m => m.setLang('sv'))")
    assert "KRÄVS" in page.inner_text(".applybar span")


def test_restart_and_install_notes_clear_independently_and_restart_apply_starts_no_install(page):
    setv(page, "audio.sample_rate", 96000)
    page.wait_for_selector(".applybar[data-need=install]")
    setv(page, "audio.output_bits", 16)
    page.wait_for_selector(".applybar[data-need=restart]")
    page.click("[data-act=apply-restart]")
    page.click("[data-act=apply-confirm]")
    page.wait_for_selector("#nolink:not([hidden])")
    assert page.evaluate("window.amberMock.dev.sysCalls") == ["restart"]
    assert page.evaluate("window.amberMock.dev.updateCalls") in ([], None) or "install" not in str(page.evaluate("window.amberMock.dev.updateCalls"))
    page.evaluate("() => { window.amberMock.state.audio.pending = {}; window.amberMock.state.audio.rate_pending = null; }")
    page.wait_for_selector(".applybar", state="detached")
