"""Playlists as tiles (only the favourites) and the BROWSE > ADD picker, in mock mode."""
import functools
import http.server
import os
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
SHOTS = os.environ.get("AMBER_TILE_SHOTS")                  # a directory: save 960x544 screenshots there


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


def open_page(browser, server, query="mock=1"):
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


def enter_spotify(pg):
    pg.click("[data-tab=src]")
    pg.get_by_text("SPOTIFY").first.click()
    pg.wait_for_selector(".brow")
    pg.wait_for_timeout(350)                                            # the tab wipe clips hit-testing while it runs


def open_tiles(pg):
    enter_spotify(pg)
    pg.get_by_text("SEE ALL PLAYLISTS").click()
    pg.wait_for_selector(".tile")
    pg.wait_for_timeout(200)


def press(pg, key):
    pg.keyboard.press(key)
    pg.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")       # the encoder handler runs per frame


def names(pg):
    return pg.locator(".tile:not(.add) .tn").all_inner_texts()


def favs(pg):
    return pg.evaluate("window.amberMock.dev.favs")


def open_picker(pg):
    pg.locator(".tile.add").click()
    pg.wait_for_selector(".brow.pick")
    pg.wait_for_timeout(200)


def test_playlists_are_a_grid_of_four_with_an_add_tile_first(page):
    open_tiles(page)
    assert names(page)[:3] == ["Chill", "Evening Jazz", "Morning Run"] and len(names(page)) == 7
    assert page.locator(".tile").first.get_attribute("class") == "tile add"
    boxes = page.evaluate("[...document.querySelectorAll('.tile')].map(t => { const r = t.getBoundingClientRect(); return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)]; })")
    assert len({b[1] for b in boxes[:4]}) == 1 and len({b[0] for b in boxes[:4]}) == 4          # four columns in the first row
    assert boxes[4][1] > boxes[0][1] and boxes[4][0] == boxes[0][0]                              # then the next row
    assert all(b[2] >= 200 and b[3] >= 200 for b in boxes)                                       # finger-sized
    assert page.locator(".tile canvas.cv").count() == 7
    assert page.locator(".sbar").is_visible()                                                    # two rows overflow: the scroll bar shows
    assert page.inner_text(".crumb") == "SRC > SPOTIFY > PLAYLISTS"
    long = page.locator(".tile", has_text="A Playlist With").locator(".tn")
    assert long.evaluate("e => e.getBoundingClientRect().height") <= 54 and long.evaluate("e => e.scrollHeight > e.clientHeight")   # two lines, then cut
    shot(page, "1-tiles")
    assert page.errors == []


def test_tap_opens_the_playlist_and_back_returns_to_the_grid(page):
    open_tiles(page)
    page.locator(".tile", has_text="Chill").click()
    page.wait_for_selector(".bdetail")
    assert page.inner_text(".crumb") == "SRC > SPOTIFY > PLAYLISTS > Chill"
    page.click(".bk")
    page.wait_for_selector(".tile")
    assert len(names(page)) == 7


def test_encoder_moves_in_reading_order_and_push_opens(page):
    open_tiles(page)
    page.wait_for_function("window.amberMock.grabbed()")
    press(page, "ArrowDown")                                       # the first turn reveals the cursor (on the ADD tile)
    page.wait_for_function("document.querySelector('.tile.focus')?.classList.contains('add')")
    seen = []
    for _ in range(7):
        press(page, "ArrowDown")
        seen.append(page.evaluate("document.querySelector('.tile.focus .tn').textContent"))
    assert seen[:5] == ["Chill", "Evening Jazz", "Morning Run", "Deep Focus", "Road Trip"] and seen[5].startswith("A Playlist With") and seen[6] == "Kids Dance Party"
    assert page.evaluate("(() => { const f = document.querySelector('.tile.focus'), l = document.querySelector('.blist').getBoundingClientRect(), r = f.getBoundingClientRect(); return r.top >= l.top - 1 && r.bottom <= l.bottom + 1; })()")
    shot(page, "2-tiles-encoder-focus")
    press(page, "ArrowUp")
    press(page, "Enter")                                           # push opens the focused playlist
    page.wait_for_selector(".bdetail")
    assert page.inner_text(".dn") == seen[5]


def test_push_on_the_add_tile_opens_the_picker(page):
    open_tiles(page)
    page.wait_for_function("window.amberMock.grabbed()")
    press(page, "ArrowDown")
    press(page, "Enter")
    page.wait_for_selector(".brow.pick")
    assert page.inner_text(".crumb") == "SRC > SPOTIFY > PLAYLISTS > ADD PLAYLISTS"


def test_reverse_flips_the_tiles(page):
    page.evaluate("localStorage.setItem('amber.mock.favs', JSON.stringify(['chill', 'jazz', 'run', 'focus', 'road', 'long', 'kids', 'soul', 'rock', 'ambient'].map(x => 'spotify:playlist:' + x)))")
    page.reload(); page.wait_for_selector(".now .title")
    open_tiles(page)
    before = names(page)
    page.click("[data-act=reverse]")
    page.wait_for_function("document.querySelector('.tile:not(.add) .tn').textContent !== 'Chill'")
    assert names(page) == before[::-1]
    assert page.locator(".tile").first.get_attribute("class") == "tile add"
    page.click("[data-act=reverse]")
    assert names(page) == before


def test_add_flow_picker_is_paged_and_toggles_favourites(page):
    open_tiles(page)
    open_picker(page)
    page.wait_for_function("document.querySelectorAll('.brow.pick').length === 12")             # page 1 (8 rows) and the next page came in
    assert page.locator(".brow.pick .chk.on").count() == 7                  # the favourites are checked
    assert len(set(page.locator(".brow.pick").evaluate_all("els => els.map(e => e.dataset.uri)"))) == 12      # no row twice
    shot(page, "3-picker")
    soul = page.locator(".brow.pick", has_text="Sunday Soul")
    assert soul.locator(".chk.on").count() == 0
    soul.click()
    page.wait_for_function("window.amberMock.dev.favCalls.length === 1")
    call = page.evaluate("window.amberMock.dev.favCalls[0]")
    assert call["uri"] == "spotify:playlist:soul" and call["on"] is True and call["name"] == "Sunday Soul" and call["image"].startswith("data:")
    assert soul.locator(".chk.on").count() == 1
    shot(page, "4-picker-checked")
    page.click(".bk")
    page.wait_for_selector(".tile")
    page.wait_for_function("document.querySelectorAll('.tile:not(.add)').length === 8")
    assert names(page)[-1] == "Sunday Soul"


def test_picker_unchecks_a_favourite_and_works_with_the_encoder(page):
    open_tiles(page)
    open_picker(page)
    page.wait_for_function("window.amberMock.grabbed()")
    for _ in range(6):                                              # turn the encoder to the Chill row (where it starts depends on the header buttons shown)
        if page.locator(".brow.pick.focus", has_text="Chill").count():
            break
        press(page, "ArrowDown")
    press(page, "Enter")                                            # Chill is a favourite: push unchecks it
    page.wait_for_function("window.amberMock.dev.favCalls.length === 1")
    assert page.evaluate("window.amberMock.dev.favCalls[0].on") is False and "spotify:playlist:chill" not in favs(page)
    assert page.locator(".brow.pick").first.locator(".chk.on").count() == 0
    page.click(".bk")
    page.wait_for_function("document.querySelectorAll('.tile:not(.add)').length === 6")
    assert "Chill" not in names(page)


def test_long_press_a_tile_removes_it_from_the_favourites(page):
    open_tiles(page)
    box = page.locator(".tile", has_text="Evening Jazz").bounding_box()
    page.mouse.move(box["x"] + 100, box["y"] + 80)
    page.mouse.down()
    page.wait_for_timeout(650)
    page.mouse.up()
    page.wait_for_selector(".sheet")
    assert page.locator(".sbtn").all_inner_texts() == ["PLAY NOW", "SHUFFLE", "PLAY NEXT", "ADD TO QUEUE", "REMOVE FROM FAVOURITES"]
    assert page.locator(".bdetail").count() == 0                            # the long press did not also open it
    shot(page, "5-tile-sheet")
    page.get_by_text("REMOVE FROM FAVOURITES").click()
    page.wait_for_function("document.querySelectorAll('.tile:not(.add)').length === 6")
    assert "Evening Jazz" not in names(page) and "spotify:playlist:jazz" not in favs(page)
    assert page.locator(".sheet").count() == 0


def test_playlist_page_has_a_favourite_toggle_the_encoder_can_reach(page):
    open_tiles(page)
    page.locator(".tile", has_text="Chill").click()
    page.wait_for_selector(".bdetail")
    assert page.inner_text(".favb") == "[X] FAVOURITE"
    page.wait_for_function("window.amberMock.grabbed()")
    for _ in range(3):                                                       # reveal the cursor (PLAY), SHUFFLE, FAVOURITE
        press(page, "ArrowDown")
    assert page.locator(".bdetail .focus").inner_text() == "[X] FAVOURITE"
    press(page, "Enter")
    page.wait_for_function("document.querySelector('.favb').textContent === '[ ] FAVOURITE'")
    assert "spotify:playlist:chill" not in favs(page)
    shot(page, "6-playlist-favourite-toggle")
    page.click(".bk")
    page.wait_for_function("document.querySelectorAll('.tile:not(.add)').length === 6")
    assert "Chill" not in names(page)


def test_favourites_persist_across_a_reload(page):
    open_tiles(page)
    open_picker(page)
    page.locator(".brow.pick", has_text="Chill").click()                     # remove one
    page.wait_for_function("window.amberMock.dev.favCalls.length === 1")
    page.reload()
    page.wait_for_selector(".now .title")
    open_tiles(page)
    assert "Chill" not in names(page) and len(names(page)) == 6


def test_empty_state(browser, server):
    pg = open_page(browser, server, "mock=1&favs=none")
    try:
        enter_spotify(pg)
        assert "ADD FAVOURITE PLAYLISTS" in pg.inner_text(".blist")           # the home section points at the flow
        pg.get_by_text("SEE ALL PLAYLISTS").click()
        pg.wait_for_selector(".tile.add")
        assert pg.locator(".tile").count() == 1
        assert "NO FAVOURITE PLAYLISTS YET" in pg.inner_text(".blist")
        assert pg.locator("[data-act=reverse]").is_hidden()
        shot(pg, "7-empty")
        pg.locator(".tile.add").click()                                       # the first favourite
        pg.wait_for_selector(".brow.pick")
        assert pg.locator(".brow.pick .chk.on").count() == 0
        pg.locator(".brow.pick").nth(1).click()
        pg.wait_for_function("window.amberMock.dev.favs.length === 1")
        pg.click(".bk")
        pg.wait_for_selector(".tile:not(.add)")
        assert names(pg) == ["Evening Jazz"] and "NO FAVOURITE" not in pg.inner_text(".blist")
        assert pg.errors == []
    finally:
        pg.close()


def test_home_playlists_section_shows_only_favourites(page):
    open_tiles(page)
    open_picker(page)
    page.locator(".brow.pick", has_text="Evening Jazz").click()
    page.wait_for_function("window.amberMock.dev.favCalls.length === 1")
    page.click(".bk")
    page.click(".bk")                                                         # back to the Spotify home
    page.wait_for_function("!document.querySelector('.blist').textContent.includes('Evening Jazz')")
    assert "Morning Run" in page.inner_text(".blist")
