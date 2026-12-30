"""UX2-19: one confirmation vocabulary in two patterns, EN and SV. Dangerous actions (POWER DOWN, REBOOT, RESTART PLAYER, UPDATE AMBER, INSTALL OS
UPDATES, the BT passkey) open the centred confirm page; light ones (FORGET, DSP DELETE, network DISCONNECT) a sheet. Both: CANCEL left and focused,
outlined; the action verb right, solid; CANCEL sends nothing; the action sends its command. SAVE AS stays a sheet with the same order."""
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
    pg.wait_for_selector(".now .title")
    if lang == "sv":
        pg.evaluate("import('/js/controls.js').then(m => m.setValue('display.language', 'sv'))")
        pg.wait_for_function("document.documentElement.lang === 'sv'")
    return pg


def sysinfo(pg):
    pg.click("[data-tab=sys]")
    pg.wait_for_selector(".sysmenu")
    pg.locator(".sysmenu .row").nth(6).click()
    pg.wait_for_selector(".syspage")
    pg.wait_for_timeout(300)


def updpage(pg, kind):
    pg.click("[data-tab=sys]")
    pg.locator(".sysmenu .row", has_text="UPPDATERA" if pg.evaluate("document.documentElement.lang") == "sv" else "UPDATE").click()
    pg.wait_for_selector(".updscreen")
    pg.wait_for_selector("[data-role=os-status]")
    pg.click("[data-act=check]")
    pg.wait_for_function(f"!document.querySelector('[data-act={kind}]').disabled")


def sysc(pg):
    return pg.evaluate("window.amberMock.dev.systemCalls")


def updc(pg):
    return pg.evaluate("window.amberMock.dev.updateCalls")


def to_bt_forget(pg):
    pg.click("[data-tab=src]")
    pg.get_by_text("BLUETOOTH").first.click()
    pg.wait_for_selector(".btscreen")
    pg.click(".btforget[data-addr='AA:BB:CC:33:44:55']")


def btc(pg):
    return pg.evaluate("window.amberMock.dev.btCalls.filter(c => c.cmd === 'forget').length")


def dsp_delete(pg):
    pg.click("[data-tab=dsp]")
    pg.wait_for_selector(".dsp")
    pg.evaluate("() => { const m = window.amberMock, s = m.state; m.settings.values.dsp.presets['MINE'] = structuredClone(m.settings.values.dsp.presets.flat); s.dsp.user_presets = ['MINE']; s.dsp.preset = 'MINE'; m.pushSettings(); m.push(); }")
    pg.wait_for_function("() => document.querySelector('.chip.on').dataset.preset === 'MINE'")
    pg.click("[data-act=delete]")


def dspc(pg):
    return len(pg.evaluate("() => window.amberMock.dev.dspCalls"))


def net_disconnect(pg):
    pg.click("[data-tab=sys]")
    pg.get_by_text("NETWORK").or_(pg.get_by_text("NÄTVERK")).first.click()
    pg.wait_for_selector(".netscreen")
    pg.click("[data-act=wifi-disconnect]")


def netc(pg):
    return len(pg.evaluate("window.amberMock.dev.netCalls.filter(c => c.cmd === 'disconnect')"))


def bt_prompt(pg):
    pg.evaluate("window.amberMock.btPrompt('Pixel 8', '042517')")


def btpc(pg):
    return len(pg.evaluate("window.amberMock.dev.btCalls.filter(c => c.cmd === 'pair_confirm')"))


# name, open (ends with the confirm showing), count of commands sent, container selector, cancel act, action act, extra query
CASES = [
    ("poweroff", lambda pg: (sysinfo(pg), pg.click("[data-act=poweroff]")), lambda pg: pg.evaluate("document.body.dataset.power === 'off'") and 1 or 0, "page", "confirm", ""),
    ("reboot", lambda pg: (sysinfo(pg), pg.click("[data-act=reboot]")), lambda pg: len(sysc(pg)), "page", "confirm", ""),
    ("restart", lambda pg: (sysinfo(pg), pg.click("[data-act=restart]")), lambda pg: len(sysc(pg)), "page", "confirm", ""),
    ("update", lambda pg: (updpage(pg, "update-now"), pg.click("[data-act=update-now]")), lambda pg: len(updc(pg)), "page", "confirm", "mock=1&update=available"),
    ("osinstall", lambda pg: (updpage(pg, "os-install"), pg.click("[data-act=os-install]")), lambda pg: len(updc(pg)), "page", "confirm", "mock=1&os=waiting"),
    ("forget", lambda pg: to_bt_forget(pg), btc, "sheet", "confirm", "mock=1&source=bluetooth"),
    ("dspdelete", dsp_delete, dspc, "sheet", "confirm-delete", ""),
    ("netdisconnect", net_disconnect, netc, "sheet", "confirm", ""),
]


def wake(pg):
    """A touch leaves the cursor hidden (page confirms); the first push only reveals it, on the first button."""
    if pg.locator(".confirm .focus, .sheet .focus").count() == 0:
        pg.evaluate("window.amberMock.event('encoder_push', {})")           # on a list screen a push enters NAV
        pg.wait_for_timeout(120)


def geometry(pg, box, ok_act):
    wake(pg)
    cancel = pg.locator(f"{box} [data-act=cancel]")
    ok = pg.locator(f"{box} [data-act={ok_act}]")
    cb, ob = cancel.bounding_box(), ok.bounding_box()
    assert cb["x"] < ob["x"], "CANCEL left, action right"
    assert abs(cb["y"] - ob["y"]) < 2
    assert "focus" in cancel.get_attribute("class").split(), "CANCEL holds the focus first"
    assert "on" not in cancel.get_attribute("class").split() and "on" in ok.get_attribute("class").split()
    return cancel, ok


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_pattern_order_focus_cancel_and_action(browser, server, lang, case):
    name, opener, sent, kind, ok_act, query = case
    pg = open_app(browser, server, lang, query or "mock=1")
    opener(pg)
    box = ".confirm" if kind == "page" else ".sheet"
    pg.wait_for_selector(box)
    if kind == "page":
        assert pg.locator(".sheet").count() == 0
        bb = pg.locator(".confirm .box").bounding_box()
        assert abs((bb["x"] + bb["width"] / 2) - 480) < 40, "the page is centred"
    else:
        assert pg.locator(".confirm").count() == 0
    n0 = sent(pg)
    cancel, ok = geometry(pg, box, ok_act)
    assert cancel.inner_text().strip() == ("AVBRYT" if lang == "sv" else "CANCEL")
    cancel.click()
    pg.wait_for_timeout(400)
    assert pg.locator(box).count() == 0 and sent(pg) == n0, "CANCEL sends nothing"
    opener2 = opener
    if kind == "page":
        # the page route went back to its parent: reopen the confirm from there
        pg.click(f"[data-act={ {'poweroff': 'poweroff', 'reboot': 'reboot', 'restart': 'restart', 'update': 'update-now', 'osinstall': 'os-install'}[name] }]")
    else:
        opener2 = {"forget": lambda p: p.click(".btforget[data-addr='AA:BB:CC:33:44:55']"), "dspdelete": lambda p: p.click("[data-act=delete]"),
                   "netdisconnect": lambda p: p.click("[data-act=wifi-disconnect]")}[name]
        opener2(pg)
    pg.wait_for_selector(box)
    pg.click(f"{box} [data-act={ok_act}]")
    pg.wait_for_function("() => true")
    pg.wait_for_timeout(1800 if name == 'poweroff' else 600)           # the mock powers off 1.2 s after the command
    assert sent(pg) > n0, "the action sends its command"
    assert pg.errors == []
    pg.close()


@pytest.mark.parametrize("lang", LANGS)
def test_encoder_reaches_cancel_then_action(browser, server, lang):
    pg = open_app(browser, server, lang)
    sysinfo(pg)
    pg.click("[data-act=reboot]")
    pg.wait_for_selector(".confirm")
    wake(pg)
    assert "focus" in pg.get_attribute(".confirm [data-act=cancel]", "class").split()
    pg.evaluate("window.amberMock.event('encoder', {delta: 1})")
    pg.wait_for_timeout(100)
    assert "focus" in pg.get_attribute(".confirm [data-act=confirm]", "class").split()
    pg.evaluate("window.amberMock.event('encoder', {delta: -1})")
    pg.evaluate("window.amberMock.event('encoder_push', {})")
    pg.wait_for_timeout(400)
    assert pg.locator(".confirm").count() == 0 and sysc(pg) == []
    pg.close()


@pytest.mark.parametrize("lang", LANGS)
def test_poweroff_button_is_the_verb(browser, server, lang):
    pg = open_app(browser, server, lang)
    sysinfo(pg)
    pg.click("[data-act=poweroff]")
    pg.wait_for_selector(".confirm")
    want = "STÄNG AV" if lang == "sv" else "POWER DOWN"
    assert pg.inner_text(".confirm [data-act=confirm]").strip() in (want, "STÄNG AV", "STÄNGA AV")
    pg.close()


@pytest.mark.parametrize("lang", LANGS)
def test_btpasskey_keeps_layout_and_same_order_and_fills(browser, server, lang):
    pg = open_app(browser, server, lang)
    bt_prompt(pg)
    pg.wait_for_selector(".btconfirm")
    no = pg.locator(".btconfirm [data-act=reject]")
    ok = pg.locator(".btconfirm [data-act=confirm]")
    assert no.bounding_box()["x"] < ok.bounding_box()["x"]
    assert "focus" in no.get_attribute("class").split() and "on" not in no.get_attribute("class").split() and "on" in ok.get_attribute("class").split()
    assert btpc(pg) == 0
    ok.click()
    pg.wait_for_timeout(300)
    assert btpc(pg) == 1
    pg.close()


@pytest.mark.parametrize("lang", LANGS)
def test_save_as_stays_a_sheet_with_the_same_order(browser, server, lang):
    pg = open_app(browser, server, lang)
    pg.click("[data-tab=dsp]")
    pg.wait_for_selector("[data-act=save]")
    pg.click("[data-act=save]")
    pg.wait_for_selector(".sheet.top")
    cancel = pg.locator(".sheet.top .sgrid .sbtn").nth(0)
    ok = pg.locator(".sheet.top [data-act=confirm-save]")
    assert cancel.bounding_box()["x"] < ok.bounding_box()["x"]
    assert "on" in ok.get_attribute("class").split() and "on" not in cancel.get_attribute("class").split()
    assert pg.locator(".confirm").count() == 0
    pg.close()
