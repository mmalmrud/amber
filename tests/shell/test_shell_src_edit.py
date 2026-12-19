"""SRC rows with an EDIT button (NAS, SPOTIFY, BLUETOOTH): settings sub-screens of SRC, focus order, touch targets, slimmer SYS menu (mock mode)."""
import functools
import http.server
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
TITLES = {"NAS": "SRC / NAS SERVERS", "SPOTIFY": "SRC / SPOTIFY SETTINGS", "BLUETOOTH": "SRC / BLUETOOTH SETTINGS", "YOUTUBE": "SRC / YOUTUBE SETTINGS", "USB": "SRC / USB SETTINGS"}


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
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("console", lambda m: pg.errors.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1&source=bluetooth")
    pg.wait_for_selector(".now .title")
    pg.click("[data-tab=src]")
    pg.wait_for_selector(".srow")
    pg.wait_for_timeout(350)                                               # the tab wipe clips hit-testing while it runs
    yield pg
    pg.close()


def srow(pg, name):
    return pg.locator(".srow", has_text=name)


def test_edit_on_every_source(page):
    for name in TITLES:
        assert srow(page, name).locator(".edit").inner_text() == "SETTINGS", name
    assert page.locator(".srow").count() == 5 and page.locator(".edit").count() == 5


def test_edit_opens_settings_and_back_returns(page):
    for name, title in TITLES.items():
        srow(page, name).locator(".edit").click()
        page.wait_for_function(f"document.querySelector('.subhead .title')?.textContent === '{title}'")
        page.click(".subhead .btn")                                         # < BACK
        page.wait_for_selector(".srow")
        assert page.locator(".srow").count() == 5
    assert page.errors == []


def test_nas_edit_lists_servers_and_the_unconfigured_row_opens_the_wizard(page):
    srow(page, "NAS").locator(".edit").click()
    text = page.inner_text("#view")
    assert "NO NAS SERVERS YET" in text and "+ ADD NAS" in text
    page.click(".subhead .btn")
    srow(page, "NAS").locator(".row").click()                              # not configured: the row opens the ADD NAS wizard
    page.wait_for_selector(".subhead")
    assert "SRC / NAS" in page.inner_text(".subhead .title") and page.locator(".srow").count() == 0


def test_edit_keeps_the_active_source(page):
    srow(page, "SPOTIFY").locator(".edit").click()
    page.wait_for_selector("[data-row=account]")
    assert "SPOTIFY ENGINE" in page.inner_text("#view")
    page.click(".subhead .btn")
    assert srow(page, "BLUETOOTH").get_attribute("class").split().count("act") == 1     # still the active source


def test_encoder_long_press_and_backspace_return_to_the_src_list(page):
    srow(page, "BLUETOOTH").locator(".edit").click()
    page.wait_for_selector("[data-row=status]")
    page.keyboard.press("Backspace")
    page.wait_for_selector(".srow")
    srow(page, "SPOTIFY").locator(".edit").click()
    page.wait_for_selector("[data-row=account]")
    page.evaluate("window.amberMock.event('encoder_long')")
    page.wait_for_selector(".srow")
    assert page.locator(".srow").count() == 5 and page.locator("[data-tab=src].active").count() == 1


def test_settings_render_live(page):
    srow(page, "BLUETOOTH").locator(".edit").click()
    assert "CONNECTED: MOCK PHONE" in page.locator("[data-row=status]").inner_text()
    page.evaluate("() => { const m = window.amberMock; m.state.bluetooth.devices[0].connected = false; m.state.bluetooth.connected = false; m.push(); }")
    page.wait_for_function("document.querySelector('[data-row=status]').textContent.includes('NO PHONE CONNECTED')")
    page.click(".subhead .btn")
    srow(page, "SPOTIFY").locator(".edit").click()
    page.evaluate("() => { const m = window.amberMock; m.state.services.spotify = false; m.push(); }")
    page.wait_for_function("document.querySelector('[data-row=link]').textContent.includes('OFFLINE')")


def test_touch_targets_are_at_least_64px(page):
    for name in TITLES:
        box = srow(page, name).locator(".edit").bounding_box()
        assert box["height"] >= 64 and box["width"] >= 64, name
        assert abs(box["width"] - 176) < 1 and abs(box["height"] - 64) < 1
    for i in range(4):
        row = page.locator(".srow").nth(i).bounding_box()
        assert row["width"] > 800 and row["height"] >= 64


def test_edit_sits_inside_the_row_14px_from_the_right_edge(page):
    row, edit = srow(page, "SPOTIFY").bounding_box(), srow(page, "SPOTIFY").locator(".edit").bounding_box()
    assert abs((row["x"] + row["width"]) - (edit["x"] + edit["width"]) - 16) < 2        # 14 px margin + the 2 px row border
    assert row["y"] < edit["y"] and edit["y"] + edit["height"] < row["y"] + row["height"]


def test_active_row_is_marked_not_filled(page):
    on = srow(page, "BLUETOOTH")                                         # UX2-05: the active source is the '> ' marker plus a brighter border, never a fill
    assert "act" in on.get_attribute("class").split() and "on" not in on.get_attribute("class").split()
    assert on.evaluate("e => getComputedStyle(e).backgroundColor") == "rgba(0, 0, 0, 0)" and "> " in on.inner_text()
    assert on.evaluate("e => getComputedStyle(e).borderTopColor") != srow(page, "SPOTIFY").evaluate("e => getComputedStyle(e).borderTopColor")
    assert on.locator(".edit").evaluate("e => getComputedStyle(e).color") != "rgb(0, 0, 0)"


def test_row_and_edit_are_separate_focus_items_in_order(page):
    seen = []
    page.keyboard.press("Enter")                                            # a push enters NAV and shows the cursor
    page.keyboard.press("ArrowRight")                                       # past the SEARCH header button to the first source row
    page.keyboard.press("ArrowRight")                                       # past the home strip's SLEEP TIMER chip (no recent tiles on a fresh page)
    for _ in range(8):
        seen.append(page.evaluate("""() => { const f = document.querySelector('.focus'); if (!f) return null;
            const r = f.closest('.srow'); return [r.innerText.split('\\n')[0].trim().replace('> ', ''), f.classList.contains('edit') ? 'EDIT' : 'ROW']; }"""))
        page.keyboard.press("ArrowRight")
    assert seen == [["NAS LIBRARY", "ROW"], ["NAS LIBRARY", "EDIT"], ["SPOTIFY", "ROW"], ["SPOTIFY", "EDIT"],
                    ["BLUETOOTH", "ROW"], ["BLUETOOTH", "EDIT"], ["YOUTUBE", "ROW"], ["YOUTUBE", "EDIT"]]
    for _ in range(3):                                                      # the USB row and its EDIT sit after YOUTUBE: three back from there
        page.keyboard.press("ArrowLeft")
    page.keyboard.press("Enter")                                            # BLUETOOTH EDIT
    page.wait_for_function("document.querySelector('.subhead .title')?.textContent === 'SRC / BLUETOOTH SETTINGS'")


def test_sys_menu_no_longer_lists_spotify_or_bluetooth(page):
    page.click("[data-tab=sys]")
    page.wait_for_selector("#view .row")
    names = page.locator("#view .row > span:first-child").all_inner_texts()
    assert [n.replace("> ", "") for n in names] == ["AUDIO SETTINGS", "OUTPUTS", "DISPLAY & IDLE", "NETWORK", "UPDATE", "ROOM CORRECTION", "SYSTEM INFO"]
    assert "MOCK HOME" in page.inner_text("#view") and "NAS" not in page.inner_text("#view")
    assert "SPOTIFY" not in page.inner_text("#view") and "BLUETOOTH" not in page.inner_text("#view")
