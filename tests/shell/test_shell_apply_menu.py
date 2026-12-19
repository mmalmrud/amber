"""Every setting with an apply level other than live (restart, install, reboot) opens its own sub-menu: the choices (the running value marked),
a text saying what applying does, APPLY and RETURN. Choosing changes nothing (no settings.set); APPLY saves and applies (restart: the existing
backend restart, install: update.install, reboot: the existing reboot) behind the RESTARTING shield. No "restart needed" bar exists any more."""
import functools
import http.server
import json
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


def new_page(browser, server, query="?mock=1"):
    pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(8000)
    pg.goto(server + "/index.html" + query)
    pg.wait_for_selector(".now .title")
    return pg


@pytest.fixture()
def page(browser, server):
    pg = new_page(browser, server)
    yield pg
    assert pg.errors == []
    pg.context.close()


def audio_page(pg):
    pg.click("[data-tab=sys]")
    pg.click(".row.menu:nth-child(1)")
    pg.wait_for_selector("[data-key='audio.sample_rate']")


def open_key(pg, key):
    audio_page(pg)
    pg.click(f"[data-key='{key}']")
    pg.wait_for_selector(".applymenu")


def mock(pg, js):
    return pg.evaluate(f"window.amberMock.{js}")


def sets(pg):
    return mock(pg, "dev.sets")


def no_bar(pg):
    return pg.query_selector(".applybar") is None and pg.query_selector("[data-act^=apply-]:not([data-act=apply-go]):not([data-act=apply-return])") is None


NON_LIVE = [("audio.sample_rate", 96000, "install"), ("audio.output_bits", 16, "restart"), ("audio.dither", "off", "restart"),
            ("audio.resampler", "fast", "restart"), ("audio.limiter_enabled", False, "restart"), ("audio.limiter_db", -3, "restart"),
            ("audio.max_volume_db", -12, "restart"), ("audio.startup_volume_db", -50, "restart")]


@pytest.mark.parametrize("key,other,level", NON_LIVE)
def test_every_non_live_setting_opens_a_submenu_and_choosing_changes_nothing(page, key, other, level):
    open_key(page, key)
    assert page.inner_text("[data-act=apply-return]") == "RETURN" and page.inner_text("[data-act=apply-go]") == "APPLY"
    assert page.inner_text("[data-role=apply-text]").startswith("APPLYING SAVES")
    if isinstance(other, bool):
        page.click("[data-role=choices] .btn:nth-child(2)")
    elif page.query_selector("[data-role=choices] [data-val]"):
        page.click(f"[data-role=choices] [data-val='{json.dumps(other) if not isinstance(other, str) else other}']")
    else:
        page.click("[data-role=choices] .arr:first-child")
    assert sets(page) == [] and mock(page, "dev.updateCalls") == [] and (mock(page, "dev.sysCalls") or []) == []
    assert no_bar(page)
    page.click("[data-act=apply-return]")                                           # back on the SYS audio page, nothing written
    page.wait_for_selector("[data-key='audio.sample_rate']")
    assert sets(page) == [] and no_bar(page)


def test_running_value_is_marked_and_apply_is_disabled_until_something_differs(page):
    open_key(page, "audio.sample_rate")
    assert "●" not in page.inner_text("[data-role=choices]")                          # one marker only: the filled button (impl-pages); the running value is the flat RUNNING NOW line
    assert "on" in page.get_attribute("[data-val='48000']", "class").split() and "48" in page.inner_text("[data-role=running]")
    assert "dis" in page.get_attribute("[data-act=apply-go]", "class")
    page.click("[data-act=apply-go]")
    assert mock(page, "dev.updateCalls") == [] and sets(page) == []
    page.click("[data-val='96000']")
    assert "dis" not in page.get_attribute("[data-act=apply-go]", "class")
    assert "on" in page.get_attribute("[data-val='96000']", "class").split()


def test_install_apply_saves_installs_and_the_running_rate_follows(page):
    open_key(page, "audio.sample_rate")
    page.click("[data-val='96000']")
    page.click("[data-act=apply-go]")
    assert sets(page) == [{"key": "audio.sample_rate", "value": 96000}]
    page.wait_for_function("window.amberMock.dev.updateCalls.length === 1")
    assert mock(page, "dev.updateCalls") == ["install"]
    # the install finished without restarting the backend: the shield goes, the page returns, the running value is the new one
    page.wait_for_selector("[data-key='audio.sample_rate']")
    assert page.evaluate(f"{STORE}.state.audio.running['audio.sample_rate'])") == 96000
    assert page.evaluate("document.body.classList.contains('restarting')") is False
    open_key(page, "audio.sample_rate")
    assert "96" in page.inner_text("[data-role=running]") and "on" in page.get_attribute("[data-val='96000']", "class").split()


def test_restart_apply_saves_then_restarts_and_shows_restarting(page):
    open_key(page, "audio.output_bits")
    page.click("[data-val='16']")
    page.click("[data-act=apply-go]")
    assert sets(page) == [{"key": "audio.output_bits", "value": 16}]
    page.wait_for_function("(window.amberMock.dev.sysCalls || []).length === 1")
    assert mock(page, "dev.sysCalls") == ["restart"] and mock(page, "dev.updateCalls") == []
    assert page.evaluate(f"{STORE}.restarting)") is True
    assert page.evaluate(f"{STORE}.state.audio.running['audio.output_bits'])") == 16
    page.evaluate(f"{STORE}.setRestarting(false))")                               # (the mock does not drop the link: the new state ends it in real life)


def test_reboot_apply_uses_the_reboot_path(browser, server):
    pg = new_page(browser, server)
    try:
        pg.evaluate("""async () => { const m = await import('/js/screens/apply.js'); const { store } = await import('/js/store.js');
            store.settings.schema['hardware.dac_overlay'] = { type: 'string', label: 'DAC overlay', ui: true, apply: 'reboot' }; store.settings.values.hardware = { dac_overlay: 'x' };
            window.__amber.go('sys', 'audio'); m.openApply('hardware.dac_overlay'); }""")
        pg.wait_for_selector(".applymenu")
        assert "REBOOTS THE PI" in pg.inner_text("[data-role=apply-text]")
    finally:
        assert pg.errors == []
        pg.context.close()


def test_return_while_nothing_applied_and_no_choice_write(page):
    open_key(page, "audio.dither")
    page.click("[data-val='off']")
    page.click("[data-act=apply-return]")
    page.wait_for_selector("[data-key='audio.dither']")
    assert sets(page) == []
    page.click("[data-key='audio.dither']")                                          # re-opening starts from the saved value again
    assert "on" in page.get_attribute("[data-val='tpdf']", "class").split()


def test_a_failed_install_clears_the_shield_and_shows_the_error(browser, server):
    pg = new_page(browser, server, "?mock=1&update=fail")
    try:
        open_key(pg, "audio.sample_rate")
        pg.click("[data-val='96000']")
        pg.click("[data-act=apply-go]")
        pg.wait_for_selector("[data-role=apply-error]")
        assert "INSTALL FAILED" in pg.inner_text("[data-role=apply-error]") and "EXIT 1" in pg.inner_text("[data-role=apply-error]")
        assert pg.evaluate(f"{STORE}.restarting)") is False
        assert pg.is_visible("[data-act=apply-go]")                                  # it can be tried again
    finally:
        assert pg.errors == []
        pg.context.close()


def test_a_refused_apply_clears_the_shield(page):
    open_key(page, "audio.sample_rate")
    page.click("[data-val='96000']")
    page.evaluate("window.amberMock.state.update.status = 'applying'")               # the mock refuses a second install
    page.click("[data-act=apply-go]")
    page.wait_for_timeout(300)
    assert page.evaluate(f"{STORE}.restarting)") is False


def test_no_bar_anywhere_for_a_changed_setting(page):
    audio_page(page)
    assert no_bar(page) and "applybar" not in page.content()
    page.evaluate("import('/js/controls.js').then(m => m.setValue('audio.output_bits', 16))")   # even a direct write raises no bar
    page.wait_for_timeout(300)
    assert page.query_selector(".applybar") is None


def test_swedish(page):
    page.evaluate("import('/js/controls.js').then(m => m.setValue('display.language', 'sv'))")
    page.wait_for_timeout(400)
    open_key(page, "audio.sample_rate")
    assert page.inner_text("[data-act=apply-go]") == "TILLÄMPA" and page.inner_text("[data-act=apply-return]") == "TILLBAKA"
    assert "KORT LJUDBORTFALL" in page.inner_text("[data-role=apply-text]")


def inject(pg, key, sc, value):
    pg.evaluate("""async ([key, sc, value]) => { const m = await import('/js/screens/apply.js'); const { store } = await import('/js/store.js');
        store.settings.schema[key] = sc; store.setLocal(key, value); window.__amber.go('sys', 'audio'); m.openApply(key); }""", [key, sc, value])
    pg.wait_for_selector(".applymenu")


def test_string_setting_gets_a_text_field_and_the_draft_is_never_nan(page):
    inject(page, "services.mpd_host", {"type": "string", "label": "MPD host", "ui": True, "apply": "restart", "min_len": 1, "max_len": 40}, "127.0.0.1")
    assert page.input_value(".applymenu input") == "127.0.0.1"
    page.fill(".applymenu input", "10.10.30.17")
    assert sets(page) == []
    page.click("[data-act=apply-return]")
    assert sets(page) == []
    inject(page, "services.mpd_host", {"type": "string", "label": "MPD host", "ui": True, "apply": "restart", "min_len": 1, "max_len": 40}, "127.0.0.1")
    page.fill(".applymenu input", "10.10.30.17")
    page.click("[data-act=apply-go]")
    page.wait_for_function("window.amberMock.dev.sets.length === 1")
    assert sets(page) == [{"key": "services.mpd_host", "value": "10.10.30.17"}]
    page.evaluate(f"{STORE}.setRestarting(false))")


def test_empty_string_cannot_be_applied(page):
    inject(page, "services.mpd_host", {"type": "string", "label": "MPD host", "ui": True, "apply": "restart", "min_len": 1, "max_len": 40}, "127.0.0.1")
    page.fill(".applymenu input", "")
    assert "dis" in page.get_attribute("[data-act=apply-go]", "class")
    page.click("[data-act=apply-go]")
    assert sets(page) == []


def test_int_setting_nudges_a_number_and_return_writes_nothing(page):
    inject(page, "services.mpd_port", {"type": "int", "label": "MPD port", "ui": True, "apply": "restart", "min": 1, "max": 65535, "step": 1}, 6600)
    page.click("[data-role=choices] .arr:last-child")
    assert "6601" in page.inner_text("[data-role=choices]") and "NaN" not in page.inner_text(".applymenu")
    page.click("[data-act=apply-return]")
    assert sets(page) == []
