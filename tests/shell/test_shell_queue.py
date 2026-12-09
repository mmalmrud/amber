"""QUEUE screen in mock mode (S4): tab bar fit, groups, action sheet, encoder, empty states, VIEW QUEUE toast.
Set AMBER_S4_SHOTS=<dir> to keep 960x544 screenshots."""
import functools
import http.server
import os
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
SHOTS = os.environ.get("AMBER_S4_SHOTS")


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


def open_page(browser, server, query="mock=1&source=spotify"):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("console", lambda m: pg.errors.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?{query}")
    pg.wait_for_selector(".now .title")
    return pg


@pytest.fixture()
def page(browser, server):
    pg = open_page(browser, server)
    yield pg
    pg.close()


def shot(pg, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        pg.wait_for_timeout(300)
        pg.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def open_queue(pg):
    pg.click("[data-tab=que]")
    pg.wait_for_selector(".qcur")
    pg.wait_for_timeout(350)                                            # the tab wipe clips hit-testing while it runs


def encoder(pg, name, **data):
    pg.evaluate("([n, d]) => window.amberMock.event(n, d)", [name, data])


def test_five_tabs_fit_with_status_and_keyboard_button(page):
    page.evaluate("""() => { const m = window.amberMock; m.setHeadphones(true); m.state.volume.db = -45; m.push();
      document.getElementById('st-clip').hidden = false; }""")
    page.wait_for_timeout(100)
    box = lambda sel: page.locator(sel).bounding_box()
    tabs = [box(f"[data-tab={t}]") for t in ("now", "src", "que", "dsp", "sys")]
    assert all(t["width"] >= 64 for t in tabs) and all(t["height"] >= 56 for t in tabs)
    # touch target: the tab's hit area reaches the header's full 72 px (an overlay pseudo-element), so a press at the edge still lands on it
    assert page.evaluate("() => { const r = document.querySelector('[data-tab=que]').getBoundingClientRect(); return document.elementFromPoint(r.x + 50, r.y - 6).dataset.tab; }") == "que"
    for a, b in zip(tabs, tabs[1:]):
        assert b["x"] >= a["x"] + a["width"]                                # no overlap between tabs
    status, kbd = box("#status"), box("#kbd")
    assert status["x"] >= tabs[-1]["x"] + tabs[-1]["width"] + 8             # the longest status line still clears the last tab
    assert status["x"] + status["width"] <= kbd["x"] and kbd["x"] + kbd["width"] <= 960
    shot(page, "tabs-5")
    page.click("[data-tab=que]")
    page.wait_for_function("() => Math.abs(document.getElementById('tabhl').getBoundingClientRect().x - document.querySelector('[data-tab=que]').getBoundingClientRect().x) < 2")
    hl = page.locator("#tabhl").bounding_box()
    assert abs(hl["x"] - tabs[2]["x"]) < 2 and abs(hl["width"] - tabs[2]["width"]) < 2      # the sliding highlight sits on QUE
    assert page.errors == []


def test_queue_groups_rows_and_labels(page):
    open_queue(page)
    assert page.locator(".qcur .qtag").inner_text() == "NOW"
    assert "BLUE IN GREEN" in page.locator(".qcur .nm").inner_text().upper()
    assert page.locator(".qsrc").inner_text() == "SPOTIFY QUEUE · SHARED WITH YOUR PHONE"
    assert page.locator(".bsec").all_inner_texts() == ["QUEUED BY YOU", "NEXT FROM KIND OF BLUE", "AUTOPLAY"]
    assert [page.locator(f".qrow[data-origin={o}]").count() for o in ("queue", "context", "autoplay")] == [3, 6, 2]
    assert page.evaluate("[...new Set([...document.querySelectorAll('.qrow')].map(r => r.offsetHeight))]") == [72]
    shot(page, "queue")
    assert page.errors == []


def test_tap_context_row_offers_only_jump_and_queued_row_offers_nothing(page):
    open_queue(page)
    page.locator(".qrow[data-origin=queue]").first.click()
    page.wait_for_timeout(150)
    assert page.locator(".sheet").count() == 0 and "SPOTIFY APP" in page.inner_text("#toast")
    page.locator(".qrow[data-origin=autoplay]").first.click()
    assert page.locator(".sheet").count() == 0
    row = page.locator(".qrow[data-origin=context]").nth(1)
    name = row.locator(".nm").inner_text()
    row.click()
    page.wait_for_selector(".sheet")
    assert page.locator(".sbtn").all_inner_texts() == ["JUMP HERE"]       # no remove / move / clear on Spotify
    assert page.evaluate("Math.min(...[...document.querySelectorAll('.sbtn')].map(b => b.offsetHeight))") >= 64
    shot(page, "queue-sheet")
    page.get_by_text("JUMP HERE").click()
    page.wait_for_selector("text=NOW PLAYING")
    assert page.evaluate("window.amberMock.dev.queueCalls")[-1]["cmd"] == "jump"
    assert page.evaluate("window.amberMock.state.now.title").upper() == name.upper()
    open_queue(page)                                                       # the rows before the jumped-to track are gone
    assert page.locator(".qrow[data-origin=context]").count() == 4
    assert page.errors == []


def test_encoder_rotates_pushes_and_long_press_goes_back(page):
    page.click("[data-tab=src]")
    page.wait_for_timeout(300)
    open_queue(page)
    for _ in range(4):                                                     # first turn reveals the cursor, then 3 rows down = first context row
        encoder(page, "encoder", delta=1)
    assert page.locator(".qrow.focus").get_attribute("data-origin") == "context"
    encoder(page, "encoder_push")
    page.wait_for_selector(".sheet")
    assert page.locator(".sbtn.focus").inner_text() == "JUMP HERE"
    encoder(page, "encoder_long")                                          # long-press closes the sheet first ...
    page.wait_for_selector(".sheet", state="detached")
    assert page.locator(".qrow").count() == 11
    encoder(page, "encoder_long")                                          # ... then goes back to where QUE was opened from (SRC)
    page.wait_for_selector(".src")
    assert page.errors == []


def test_empty_state_has_browse_button(browser, server):
    pg = open_page(browser, server, "mock=1&source=spotify&queue=empty")
    open_queue(pg)
    assert "QUEUE IS EMPTY" in pg.locator(".qempty").inner_text() and "BROWSE TO ADD MUSIC" in pg.locator(".qempty").inner_text()
    assert pg.locator(".qrow").count() == 0
    assert pg.locator(".qbrowse").evaluate("b => b.offsetHeight") >= 64
    shot(pg, "queue-empty")
    pg.locator(".qbrowse").click()
    pg.wait_for_selector(".brow")                                          # the Spotify browser
    assert pg.locator(".crumb").inner_text().startswith("SPOTIFY")
    assert pg.errors == []
    pg.close()


def test_nas_queue_is_the_stub(browser, server):
    pg = open_page(browser, server, "mock=1")                              # mock source is NAS
    open_queue(pg)
    assert pg.locator(".qsrc").inner_text() == "NAS QUEUE"
    assert "QUEUE IS EMPTY" in pg.locator(".qempty").inner_text() and "MPD" in pg.locator(".qnote").inner_text()
    pg.close()


def test_source_without_queue(page):
    page.click("[data-tab=src]")
    page.get_by_text("BLUETOOTH").first.click()
    open_queue(page)
    assert "NO QUEUE FOR THIS SOURCE" in page.locator(".qempty").inner_text() and page.locator(".qbrowse").count() == 0


def test_view_queue_toast_after_browse_action(page):
    page.click("[data-tab=src]")
    page.get_by_text("SPOTIFY").first.click()
    page.wait_for_selector(".brow")
    page.wait_for_timeout(350)
    page.get_by_text("SEE ALL PLAYLISTS").click()
    page.locator(".brow", has_text="Chill").first.click()
    page.wait_for_selector(".bdetail")
    page.locator(".brow.br-t").nth(2).click()
    page.get_by_text("PLAY NEXT").click()
    page.wait_for_selector("#toast.show")
    assert page.inner_text("#toast").startswith("PLAYING NEXT")
    assert page.locator("#toast .tbtn").evaluate("b => b.offsetHeight") >= 64
    shot(page, "toast-view-queue")
    page.get_by_text("VIEW QUEUE").click()
    page.wait_for_selector(".qcur")
    page.wait_for_timeout(350)
    assert page.locator(".qrow[data-origin=queue]").count() == 4            # the new track is under QUEUED BY YOU
    page.locator(".qrow[data-origin=queue]").last.locator(".nm").inner_text()
    encoder(page, "encoder_long")                                          # back to the browser where we came from
    page.wait_for_selector(".bdetail")
    page.locator(".brow.br-t").nth(3).click()
    page.get_by_text("ADD TO QUEUE").click()
    assert "ADDED TO QUEUE" in page.inner_text("#toast") and page.locator("#toast .tbtn").inner_text() == "VIEW QUEUE"
    assert page.errors == []
