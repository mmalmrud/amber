"""YouTube source in mock mode: SRC row opens the search, results with thumbnail + duration, action sheet, play, queue, EDIT settings."""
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


@pytest.fixture()
def page(browser, server):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    pg.click("[data-tab=src]")
    pg.wait_for_selector(".srow")
    pg.wait_for_timeout(350)
    yield pg
    assert pg.errors == []
    pg.close()


def search(pg, q="jazz"):
    pg.locator(".srow", has_text="YOUTUBE").locator(".row").click()          # selects the source and opens the search
    pg.wait_for_selector(".sfield")
    pg.fill(".sfield", q)
    pg.wait_for_selector(".brow")


def test_src_row_opens_youtube_search_without_switching_source(page):
    before = page.evaluate("window.amberMock.state.now.source")
    search(page)
    assert page.evaluate("window.amberMock.state.now.source") == before
    assert page.locator(".stog.on").inner_text() == "YOUTUBE"
    assert [b.inner_text() for b in page.locator(".stog").all()] == ["SPOTIFY", "+ NAS", "YOUTUBE"]   # unset NAS is an action: "+ NAS"
    assert page.locator(".sfield").bounding_box()["width"] > 150               # three switches still leave room to type


def test_results_show_thumbnail_and_duration_and_more_pages(page):
    search(page)
    assert page.locator(".bsec").first.inner_text() == "VIDEOS"
    first = page.locator(".brow").first
    assert first.locator("canvas.cv").count() == 1 and "JAZZ VIDEO 0" in first.inner_text() and "3:00" in first.inner_text()
    assert page.locator(".brow.br-t").count() == 10
    page.get_by_text("MORE").click()
    page.wait_for_function("document.querySelectorAll('.brow.br-t').length == 20")
    assert page.evaluate("window.amberMock.dev.searches.at(-1)") == {"q": "jazz", "source": "youtube", "types": ["video"], "offset": 10}


def test_action_sheet_offers_play_audio_only_next_and_queue(page):
    search(page)
    page.locator(".brow").first.click()
    page.wait_for_selector(".sheet")
    assert page.locator(".sbtn").all_inner_texts() == ["PLAY", "PLAY AUDIO ONLY", "PLAY NEXT", "ADD TO QUEUE"]


def test_play_audio_only_sends_the_flag_and_opens_now(page):
    search(page)
    page.locator(".brow").nth(1).click()
    page.get_by_text("PLAY AUDIO ONLY").click()
    page.wait_for_selector(".now .title")
    assert page.evaluate("window.amberMock.dev.plays.at(-1)") == {"uri": "youtube:video:mockvid0001", "action": "now", "audio": True}
    assert page.evaluate("window.amberMock.state.now.title") == "JAZZ VIDEO 1"


def test_play_video_then_queue_next_and_add(page):
    search(page)
    page.locator(".brow").first.click()
    page.get_by_text("PLAY", exact=True).click()
    page.wait_for_selector(".now .title")
    assert page.evaluate("window.amberMock.dev.plays.at(-1).audio") is False
    page.click("[data-tab=src]")
    page.wait_for_timeout(400)
    page.locator(".srow", has_text="YOUTUBE").locator(".row").click()          # resumes the search where it was left
    page.wait_for_selector(".brow")
    page.locator(".brow").nth(2).click()
    page.get_by_text("PLAY NEXT").click()
    page.click(".sheet .sx")                                                   # the sheet stays open after an add: close it
    page.wait_for_selector(".sheet", state="detached")
    page.locator(".brow").nth(3).click()
    page.get_by_text("ADD TO QUEUE").click()
    page.click(".sheet .sx")
    q = page.evaluate("window.amberMock.queue.youtube.list.map(t => t.name)")
    assert q == ["JAZZ VIDEO 0", "JAZZ VIDEO 2", "JAZZ VIDEO 3"]


def test_edit_opens_settings_with_mode_and_resolution(page):
    page.locator(".srow", has_text="YOUTUBE").locator(".edit").click()
    page.wait_for_function("document.querySelector('.subhead .title')?.textContent === 'SRC > YOUTUBE > SETTINGS'")
    assert page.locator("[data-key='youtube.default_mode'] .btn.on").inner_text() == "VIDEO"
    assert page.locator("[data-key='youtube.max_height'] .btn").all_inner_texts() == ["480P", "540P", "720P"]
    page.locator("[data-key='youtube.max_height'] .btn", has_text="540P").click()
    page.wait_for_function("document.querySelector(\"[data-key='youtube.max_height'] .btn.on\")?.textContent === '540P'")
    page.locator("[data-key='youtube.default_mode'] .btn", has_text="AUDIO").click()
    page.wait_for_function("document.querySelector(\"[data-key='youtube.default_mode'] .btn.on\")?.textContent === 'AUDIO'")


def test_show_video_button_only_while_the_video_is_hidden(page):
    search(page)
    page.locator(".brow").first.click()
    page.get_by_text("PLAY", exact=True).click()
    page.wait_for_selector(".now .title")
    assert not page.locator(".vidbtn").is_visible()
    page.evaluate("() => { window.amberMock.state.youtube.video_hidden = true; window.amberMock.push(); }")
    page.wait_for_selector(".vidbtn", state="visible")
    box, tr = page.locator(".vidbtn").bounding_box(), page.locator(".transport").bounding_box()
    assert box["height"] >= 64 and box["y"] >= tr["y"] and box["y"] + box["height"] <= tr["y"] + tr["height"] and box["x"] + box["width"] <= 960      # inside the transport row
    page.click(".vidbtn")
    page.wait_for_selector(".vidbtn", state="hidden")
    assert page.evaluate("window.amberMock.state.youtube.video_hidden") is False
