"""The RESTARTING state: one banner element shared with NO LINK. A confirmed RESTART / REBOOT, or a socket the server closed (going away) or that
was lost after being up, puts a full-screen shield over the panel (presses are swallowed, not lost silently); it ends by itself when the new
backend's state has arrived. A link that stays down for a minute falls back to the plain NO LINK banner."""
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


def test_restarting_is_a_full_screen_shield_that_swallows_presses(page):
    store(page, "setRestarting(true)")
    page.wait_for_selector("#nolink:not([hidden])")
    box = page.locator("#nolink").bounding_box()
    assert box["width"] == 960 and box["height"] == 544                     # over the tab bar too
    assert page.inner_text("#nolink b") == "RESTARTING…"
    tab_box = page.locator("[data-tab=sys]").bounding_box()
    assert page.evaluate("([x, y]) => document.elementFromPoint(x, y).closest('#nolink') !== null", [tab_box["x"] + 10, tab_box["y"] + 10])
    page.mouse.click(tab_box["x"] + 10, tab_box["y"] + 10)                  # a press on SYS goes nowhere ...
    assert "tapped" in (page.get_attribute("#nolink", "class") or "")        # ... but the shield shows that it was heard
    page.wait_for_timeout(400)
    assert page.evaluate("document.querySelector('.tab.active').dataset.tab") == "now"
    assert "tapped" not in (page.get_attribute("#nolink", "class") or "")


def test_it_returns_to_normal_when_the_new_backends_state_arrives(page):
    store(page, "setRestarting(true)")
    store(page, "setConnected(false)")                                       # the old backend is gone
    page.wait_for_selector("#nolink:not([hidden])")
    assert page.inner_text("#nolink b") == "RESTARTING…"                    # one state, not NO LINK on top
    store(page, "setConnected(true)")
    page.wait_for_timeout(200)
    assert page.is_visible("#nolink")                                        # connected, but no state yet from the new backend
    page.evaluate("window.amberMock.push()")                                 # the state of the restarted backend
    page.wait_for_selector("#nolink", state="hidden")
    page.click("[data-tab=sys]")
    page.wait_for_function("document.querySelector('.tab.active').dataset.tab === 'sys'")


def test_state_pushes_before_the_drop_do_not_end_it(page):
    store(page, "setRestarting(true)")
    page.evaluate("window.amberMock.push()")                                 # the old backend still talks for a moment
    page.wait_for_timeout(200)
    assert page.is_visible("#nolink")


def test_a_restart_that_never_happens_is_forgotten_after_a_minute(page):
    store(page, "setRestarting(true)")
    page.evaluate(f"{STORE}.restartAt -= 61000)")
    page.evaluate(f"{STORE}.notify('link'))")
    page.wait_for_selector("#nolink", state="hidden")


def test_a_link_down_for_a_minute_becomes_plain_no_link(page):
    store(page, "setRestarting(true)")
    store(page, "setConnected(false)")
    page.evaluate(f"{STORE}.restartAt -= 61000)")
    page.evaluate(f"{STORE}.notify('link'))")
    page.wait_for_function("document.getElementById('nolink').textContent.startsWith('NO LINK')")
    box = page.locator("#nolink").bounding_box()
    assert box["height"] == 28                                               # the banner, not the shield


def test_swedish(page):
    page.evaluate("import('/js/i18n.js').then(m => m.setLang('sv'))")
    store(page, "setRestarting(true)")
    page.wait_for_selector("#nolink:not([hidden])")
    assert page.inner_text("#nolink b") == "STARTAR OM…"
    assert page.inner_text("#nolink span") == "TRYCK PAUSAS TILLS AMBER ÄR TILLBAKA"
    fits = "(() => { const e = document.getElementById('nolink'); return [...e.children].every(c => c.scrollWidth <= e.clientWidth); })()"
    assert page.evaluate(fits)


def test_confirming_restart_backend_shows_it_at_once_and_a_failed_command_clears_it(page):
    page.evaluate("() => { window.amberMock.handlers['system.restart'] = () => { throw new Error('nope'); }; }")
    page.click("[data-tab=sys]")
    page.wait_for_timeout(400)
    page.locator(".sysmenu .row", has_text="SYSTEM INFO").first.click()      # RESTART PLAYER lives on SYSTEM INFO
    page.click("[data-act=restart]")
    page.click("[data-act=confirm]")
    page.wait_for_function("document.getElementById('nolink').hidden === true", timeout=3000)   # refused: no shield left behind
    assert page.is_visible("#note")


def test_confirming_restart_shows_the_shield_until_the_state_after_the_drop(page):
    page.click("[data-tab=sys]")
    page.wait_for_timeout(400)
    page.locator(".sysmenu .row", has_text="SYSTEM INFO").first.click()      # RESTART PLAYER lives on SYSTEM INFO
    page.click("[data-act=restart]")
    page.click("[data-act=confirm]")
    page.wait_for_selector("#nolink:not([hidden])")
    assert page.evaluate("window.amberMock.dev.systemCalls") == ["restart"]
    store(page, "setConnected(false)")
    store(page, "setConnected(true)")
    page.evaluate("window.amberMock.push()")
    page.wait_for_selector("#nolink", state="hidden")


def test_a_socket_closed_by_the_server_shows_restarting_and_recovers(browser, server):
    snap = json.loads(FIXTURE.read_text())
    from amber import settings
    payload = {"schema": settings.load_schema(), "values": settings.load_defaults()}
    opened = []

    def on_ws(ws):
        opened.append(1)
        ws.send(json.dumps({"type": "state", "data": snap}))
        ws.send(json.dumps({"type": "settings", "data": payload}))
        ws.on_message(lambda m: ws.send(json.dumps({"type": "reply", "id": json.loads(m)["id"], "ok": True, "result": None})))
        if len(opened) == 1:
            ws.close(code=1001, reason="restarting")
    pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
    pg.set_default_timeout(15000)
    pg.route_web_socket("**/ws", on_ws)
    pg.goto(f"{server}/index.html?wake=0")
    pg.wait_for_function("window.__amberReady === true")
    pg.wait_for_function("document.getElementById('nolink').dataset.v === ''")      # the reconnect (500 ms backoff) brought the state back
    assert len(opened) >= 2
    pg.context.close()


def test_pressing_restart_twice_keeps_one_shield_and_one_clock(page):
    store(page, "setRestarting(true)")
    at = page.evaluate(f"{STORE}.restartAt)")
    page.wait_for_timeout(50)
    store(page, "setRestarting(true)")
    assert page.evaluate(f"{STORE}.restartAt)") == at and page.locator("#nolink").count() == 1


def test_an_open_sheet_does_not_keep_the_shield_up_or_get_in_its_way(page):
    page.click("[data-tab=sys]")
    page.wait_for_timeout(400)
    page.evaluate("() => { const s = document.createElement('div'); s.className = 'sheetwrap'; s.id = 'fakesheet'; document.getElementById('content').append(s); }")
    store(page, "setRestarting(true)")
    store(page, "setConnected(false)")
    box = page.locator("#nolink").bounding_box()
    assert box["height"] == 544 and page.evaluate("document.elementFromPoint(480, 300).closest('#nolink') !== null")
    store(page, "setConnected(true)")
    page.evaluate("window.amberMock.push()")
    page.wait_for_selector("#nolink", state="hidden")                       # the modal underneath does not stop it ending
    assert page.locator("#fakesheet").count() == 1
