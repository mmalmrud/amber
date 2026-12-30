"""UX2 follow-ups: REMOVE sheets use the shared confirm pair, room-correction cancel confirm, long SV BT names, SEARCH header label, NOW album cap (mock mode, EN and SV)."""
import functools
import http.server
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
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


def open_app(browser, server, lang, query="mock=1"):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?{query}")
    pg.wait_for_selector(".now .title", timeout=20000)
    if lang == "sv":
        pg.evaluate("import('/js/controls.js').then(m => m.setValue('display.language', 'sv'))")
        pg.wait_for_function("document.documentElement.lang === 'sv'")
    return pg


def wake(pg):
    if pg.locator(".confirm .focus, .sheet .focus").count() == 0:
        pg.evaluate("window.amberMock.event('encoder_push', {})")
        pg.wait_for_timeout(120)


def check_pair(pg, box, no_act, ok_act, lang):
    """CANCEL left and focused, outlined; the verb right and solid; same row; encoder reaches both."""
    wake(pg)
    no, ok = pg.locator(f"{box} [data-act={no_act}]"), pg.locator(f"{box} [data-act={ok_act}]")
    nb, ob = no.bounding_box(), ok.bounding_box()
    assert nb["x"] < ob["x"] and abs(nb["y"] - ob["y"]) < 2
    assert "focus" in no.get_attribute("class").split()
    assert "on" not in no.get_attribute("class").split() and "on" in ok.get_attribute("class").split()
    pg.evaluate("window.amberMock.event('encoder', {delta: 1})")
    pg.wait_for_timeout(100)
    assert "focus" in ok.get_attribute("class").split()
    return no.inner_text().strip(), ok.inner_text().strip()


# ---------------------------------------------------------------- 1: REMOVE sheets
@pytest.mark.parametrize("lang", LANGS)
def test_outputs_remove_sheet_uses_the_confirm_pair(browser, server, lang):
    pg = open_app(browser, server, lang, "mock=1")
    pg.click("[data-tab=sys]")
    pg.evaluate("[...document.querySelectorAll('#view .row')].find(r => /OUTPUTS|UTG/.test(r.textContent)).click()")
    pg.wait_for_selector(".outs")
    pg.click("[data-dev='usb:08bb:2902@usb1/1-2']")
    pg.wait_for_selector(".osub")
    pg.click("[data-key=enabled]")
    pg.wait_for_selector("[data-out=behringer_codec]")
    pg.click("[data-key=enabled]")
    pg.wait_for_selector(".sheet")
    no, ok = check_pair(pg, ".sheet", "cancel-remove", "confirm-remove", lang)
    assert (no, ok) == (("AVBRYT", "TA BORT") if lang == "sv" else ("CANCEL", "REMOVE"))
    assert pg.locator(".sheet .btok").count() == 1
    assert pg.errors == []
    pg.close()


@pytest.mark.parametrize("lang", LANGS)
def test_nas_remove_sheet_uses_the_confirm_pair(browser, server, lang):
    pg = open_app(browser, server, lang, "mock=1&nas=1")
    pg.click("[data-tab=src]")
    pg.locator(".srow", has_text="NAS").locator(".edit").click()
    pg.locator("[data-server=minidlna] [data-act=remove]").click()
    pg.wait_for_selector(".sheet")
    no, ok = check_pair(pg, ".sheet", "cancel-remove", "confirm-remove", lang)
    assert (no, ok) == (("AVBRYT", "TA BORT") if lang == "sv" else ("CANCEL", "REMOVE"))
    assert pg.errors == []
    pg.close()


# ---------------------------------------------------------------- 2: room correction cancel confirm
@pytest.mark.parametrize("lang", LANGS)
def test_room_cancel_confirm_follows_the_pattern(browser, server, lang):
    pg = open_app(browser, server, lang)
    pg.click("[data-tab=sys]")
    pg.evaluate("[...document.querySelectorAll('.sysmenu .row')].find(r => /ROOM CORRECTION|RUMSKORR/.test(r.textContent)).click()")
    pg.wait_for_selector(".rcscreen")
    pg.click("[data-act=start]")
    pg.wait_for_function("document.querySelector('.rcscreen')?.dataset.step === 'setup'")
    pg.evaluate("window.amberMock.event('encoder_long', {})")
    pg.wait_for_selector(".confirm")
    no, ok = check_pair(pg, ".confirm", "cancel", "confirm", lang)
    assert (no, ok) == (("AVBRYT", "FÖRKASTA") if lang == "sv" else ("CANCEL", "DISCARD"))
    pg.evaluate("window.amberMock.event('encoder', {delta: -1})")
    pg.click(".confirm [data-act=cancel]")                                   # CANCEL keeps going: no rc.cancel sent
    pg.wait_for_function("document.querySelector('.rcscreen')?.dataset.step === 'setup'")
    assert "cancel" not in pg.evaluate("window.amberMock.dev.rcCalls")
    assert pg.errors == []
    pg.close()
