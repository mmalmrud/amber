"""UX2-23: Spotify library rows (LIKED SONGS, FOLLOWED ARTISTS; saved albums stay a section with SEE ALL) under the recents, and YouTube's persisted RECENT SEARCHES list; EN and SV."""
import pytest

pw = pytest.importorskip("playwright.sync_api")
from test_shell_browse import browser, server  # noqa: E402,F401
from test_shell_rowplay import make_page, open_spotify  # noqa: E402

SHOTS = None  # set LIB_SHOTS=dir to save screenshots


@pytest.fixture(params=["en", "sv"])
def page(request, browser, server):
    pg = make_page(browser, server, request.param)
    pg.lang = request.param
    yield pg
    assert pg.errors == []
    pg.close()


def shot(pg, name):
    import os
    d = os.environ.get("LIB_SHOTS")
    if d:
        os.makedirs(d, exist_ok=True)
        pg.screenshot(path=f"{d}/{pg.lang}-{name}.png")


def L(pg, en, sv):
    return en if pg.lang == "en" else sv


def test_spotify_library_rows_sit_under_recents_and_open_lists(page):
    open_spotify(page)
    names = page.locator(".blist .bsec, .blist .brow .nm").all_inner_texts()
    shot(page, "spotify-root")
    page.locator(".bsec", has_text=L(page, "LIBRARY", "BIBLIOTEK")).scroll_into_view_if_needed()
    page.locator(".blist").evaluate("e => { const s = [...e.querySelectorAll('.bsec')].find(x => /LIBRARY|BIBLIOTEK/.test(x.textContent)); e.scrollTop = s.offsetTop - 8; }")
    page.wait_for_timeout(300)
    shot(page, "spotify-library")
    page.locator(".blist").evaluate("e => e.scrollTop = 0")
    liked, artists = L(page, "LIKED SONGS", "GILLADE LÅTAR"), L(page, "FOLLOWED ARTISTS", "FÖLJDA ARTISTER")
    for n in (liked, artists):
        assert any(x.strip() == n for x in names), (n, names)
    recent = L(page, "RECENTLY PLAYED", "SENAST SPELADE")
    lib = L(page, "LIBRARY", "BIBLIOTEK")
    flat = [x.strip() for x in names]
    assert flat.index(recent) < flat.index(lib) < flat.index(L(page, "YOUR PLAYLISTS", "DINA SPELLISTOR"))
    page.locator(".brow", has_text=L(page, "SEE ALL SAVED ALBUMS", "VISA ALLA SPARADE ALBUM")).first.click()
    page.wait_for_selector(".brow")
    page.wait_for_timeout(300)
    assert page.locator(".brow.br-b:has(.rplay)").count() >= 2         # album rows inside keep the UX2-04 PLAY
    page.locator(".brow.br-b .rplay").first.click()
    page.wait_for_timeout(300)
    assert len(page.evaluate("window.amberMock.dev.plays")) >= 1
    shot(page, "spotify-albums")


def test_spotify_library_rows_reachable_by_encoder(page):
    open_spotify(page)
    liked = L(page, "LIKED SONGS", "GILLADE LÅTAR")
    for _ in range(30):
        page.keyboard.press("ArrowDown")
        if page.locator(".brow.focus .nm").count() and page.locator(".brow.focus .nm").first.inner_text().strip() == liked:
            break
    assert page.locator(".brow.focus .nm").first.inner_text().strip() == liked
    assert page.locator(".brow.focus .rplay").count() == 0            # a folder root: chevron, no PLAY
    page.keyboard.press("Enter")
    page.wait_for_selector(".brow")
    page.wait_for_timeout(400)
    assert page.inner_text(".crumb").endswith(liked)


def test_artists_list_rows_have_play(page):
    open_spotify(page)
    page.locator(".brow", has_text=L(page, "FOLLOWED ARTISTS", "FÖLJDA ARTISTER")).first.click()
    page.wait_for_selector(".brow.br-b")
    page.wait_for_timeout(300)
    assert page.locator(".brow.br-b:has(.rplay)").count() >= 1


def open_youtube(pg):
    pg.click("[data-tab=src]")
    pg.locator(".srow", has_text="YOUTUBE").locator(".row").click()
    pg.wait_for_selector(".sfield")
    pg.wait_for_timeout(350)


def search(pg, q):
    pg.fill(".sfield", q)
    pg.press(".sfield", "Enter")
    pg.wait_for_selector(".brow")
    pg.wait_for_timeout(300)


def test_youtube_recent_searches_update_persist_and_rerun(page):
    open_youtube(page)
    shot(page, "youtube-empty")
    assert page.locator(".brow.recentq").count() == 0
    search(page, "miles")
    search(page, "bach")
    assert page.evaluate("window.amberMock.dev.recentYt") == ["bach", "miles"]
    assert page.evaluate("window.amberMock.dev.recent") == []          # not mixed into the shared list
    page.click(".bk")                                                   # leave, then open YouTube again: its search resumes
    open_youtube(page)
    page.fill(".sfield", "")
    page.wait_for_timeout(600)
    rows = page.locator(".brow.recentq")
    assert rows.all_inner_texts()[0].startswith("BACH") and rows.count() == 2
    assert L(page, "RECENT SEARCHES", "SENASTE SÖKNINGAR") in page.inner_text(".blist")
    shot(page, "youtube-recent")
    rows.nth(1).click()                                                # rerun "miles"
    page.wait_for_selector(".brow")
    page.wait_for_timeout(300)
    assert "MILES" in page.inner_text(".blist")
    assert page.evaluate("window.amberMock.dev.recentYt") == ["miles", "bach"]


def test_youtube_recents_capped_at_20(page):
    open_youtube(page)
    page.evaluate("for (let i = 0; i < 25; i++) amberMock.handlers['browse.recent_queries']({ add: 'q' + i + 'x', source: 'youtube' })")
    assert page.evaluate("window.amberMock.dev.recentYt.length") == 20
