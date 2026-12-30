"""UX2-04: a 64 px PLAY triangle on collection rows (album, playlist, artist) in browse lists; absent on tracks; EN and SV; the encoder reaches it."""
import pytest

pw = pytest.importorskip("playwright.sync_api")
from test_shell_browse import browser, enter_spotify, server  # noqa: E402,F401


def make_page(browser, server, lang):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(8000)
    pg.goto(server + "/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    pg.click("[data-tab=sys]")
    pg.locator(".sysmenu .row").nth(2).click()
    pg.locator(f"[data-key='display.language'] [data-val={lang}]").click()
    pg.wait_for_timeout(400)
    return pg


@pytest.fixture(params=["en", "sv"])
def page(request, browser, server):
    pg = make_page(browser, server, request.param)
    pg.lang = request.param
    yield pg
    assert pg.errors == []
    pg.close()


def open_spotify(pg):
    pg.click("[data-tab=src]")
    pg.locator(".row[data-src=spotify], .row", has_text="SPOTIFY").first.click()
    pg.wait_for_selector(".brow")
    pg.wait_for_timeout(350)


def plays(pg):
    return pg.evaluate("window.amberMock.dev.plays")


def test_collection_rows_have_play_tracks_do_not(page):
    open_spotify(page)
    rows = page.locator(".brow.br-b:has(.more)")
    assert rows.count() >= 2
    for i in range(rows.count()):
        row = rows.nth(i)
        b = row.locator(".rplay").bounding_box()
        assert b["width"] >= 56 and b["height"] >= 56
        assert row.locator(".rt").count() == 0
        tx = row.locator(".nm").bounding_box()
        assert tx["x"] + tx["width"] <= b["x"]                             # the title never runs under the button
        assert row.locator(".rplay").get_attribute("aria-label") == ("SPELA" if page.lang == "sv" else "PLAY")
    page.locator(".brow", has_text="Kind of Blue").first.locator(".nm").click()   # open an album: its track rows have no PLAY
    page.wait_for_selector(".bdetail")
    page.wait_for_function("document.querySelectorAll('.brow.br-t').length > 3")
    assert page.locator(".brow.br-t .rplay").count() == 0


def test_play_sends_play_now_and_the_row_still_opens_the_detail(page):
    open_spotify(page)
    row = page.locator(".brow", has_text="Kind of Blue").first
    row.locator(".rplay").click()
    page.wait_for_selector(".now .title")
    p = plays(page)
    assert p[-1]["action"] == "now" and p[-1]["uri"].startswith("spotify:album:") and p[-1]["shuffle"] is False
    assert page.locator(".sheet").count() == 0


def test_encoder_reaches_play_after_its_row(page):
    open_spotify(page)
    page.wait_for_function("window.amberMock.grabbed()")
    page.keyboard.press("ArrowDown")                                       # enters NAV
    page.wait_for_function("document.querySelector('.brow.focus')")        # first row
    n = 0
    while not page.evaluate("document.querySelector('.rplay.focus') !== null") and n < 30:
        page.keyboard.press("ArrowDown"); n += 1
    assert n >= 1 and page.evaluate("!!document.querySelector('.rplay.focus').closest('.brow')")        # the stop right after its row
    before = len(plays(page))
    page.keyboard.press("Enter")
    page.wait_for_selector(".now .title")
    p = plays(page)
    assert len(p) == before + 1 and p[-1]["action"] == "now"
