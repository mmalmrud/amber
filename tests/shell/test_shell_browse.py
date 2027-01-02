"""Browse + search screens in mock mode (S3): drill-down, infinite scroll, action sheet, encoder, search, empty states."""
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


def enter_spotify(pg):
    pg.click("[data-tab=src]")
    pg.get_by_text("SPOTIFY").first.click()
    pg.wait_for_selector(".brow")
    pg.wait_for_timeout(350)                                            # the tab wipe clips hit-testing while it runs


def open_chill(pg):
    enter_spotify(pg)
    pg.get_by_text("SEE ALL PLAYLISTS").click()
    pg.locator(".tile", has_text="Chill").first.click()
    pg.wait_for_selector(".bdetail")


def plays(pg):
    return pg.evaluate("window.amberMock.dev.plays")


def test_nas_entry_reads_as_an_action_and_opens_the_add_wizard(page):
    page.click("[data-tab=src]")
    nas = page.locator(".src .row.nas")
    assert "SET UP NAS" in nas.inner_text() and "ADD >" in nas.inner_text()      # impl-states: not greyed, it is an action
    nas.click()
    page.wait_for_timeout(300)
    assert page.locator(".brow").count() == 0 and "SRC > NAS" in page.inner_text(".subhead .title")      # the ADD NAS wizard, not a note
    assert page.evaluate("window.amberMock.state.now.source") == "nas"          # the source was not changed either
    assert page.errors == []


def test_home_sections_drill_down_and_breadcrumb(page):
    enter_spotify(page)
    assert page.evaluate("document.querySelector('.brow').offsetHeight") == 72
    assert page.evaluate("document.querySelector('.bk').offsetHeight") >= 64
    text = page.inner_text(".blist")
    assert "RECENTLY PLAYED" in text and "Kind of Blue" in text
    page.locator(".blist").evaluate("e => e.scrollTop = e.scrollHeight")
    text = page.inner_text(".blist")
    assert "SEE ALL SAVED ALBUMS" in text and "LIKED SONGS" in text and "FOLLOWED ARTISTS" in text
    page.get_by_text("SEE ALL PLAYLISTS").click()
    page.locator(".tile", has_text="Chill").first.click()
    page.wait_for_selector(".bdetail")
    assert page.inner_text(".crumb") == "SRC > SPOTIFY > PLAYLISTS > Chill"
    assert "PLAY" in page.inner_text(".bdetail") and "SHUFFLE" in page.inner_text(".bdetail")
    page.click(".bk")                                                     # BACK, one level
    page.wait_for_selector(".tile")
    assert page.inner_text(".crumb") == "SRC > SPOTIFY > PLAYLISTS"
    page.click(".bk")
    page.click(".bk")                                                     # from the root: SRC
    assert page.locator(".src").count() == 1
    assert page.errors == []


def test_infinite_scroll_loads_next_page_and_covers_are_lazy(page):
    open_chill(page)
    assert page.locator(".brow.br-t").count() == 50
    painted = page.evaluate("[...document.querySelectorAll('.brow .cv')].filter(c => c.getContext('2d').getImageData(0, 0, 56, 56).data.some(v => v)).length")
    assert 0 < painted < 50                                               # only the visible rows were dithered
    page.locator(".blist").evaluate("e => e.scrollTop = e.scrollHeight")
    page.wait_for_function("document.querySelectorAll('.brow.br-t').length === 60")
    page.locator(".blist").evaluate("e => e.scrollTop = e.scrollHeight")
    page.wait_for_timeout(300)
    assert page.locator(".brow.br-t").count() == 60
    assert page.errors == []


def open_more(pg, n):
    pg.locator(".brow.br-t").nth(n).locator(".more").click()
    pg.wait_for_selector(".sheet")


def test_track_tap_plays_from_here_and_plus_queues_and_more_opens_the_sheet(page):
    """UX2-14: row tap = PLAY FROM HERE (one tap), '+' = ADD TO QUEUE with the QUEUED feedback, '...' = the full sheet."""
    open_chill(page)
    row = page.locator(".brow.br-t").nth(2)
    assert page.evaluate("Math.min(...[...document.querySelectorAll('.brow.br-t:nth-child(-n+4) .plus, .brow.br-t:nth-child(-n+4) .more')].map(b => Math.min(b.offsetHeight, b.offsetWidth)))") >= 64
    assert row.locator(".plus").inner_text() == "+" and row.locator(".more").inner_text() == "..."
    row.locator(".plus").click()                                           # '+' queues straight away: no sheet
    page.wait_for_selector(".brow.br-t .qdone")
    assert page.locator(".sheet").count() == 0
    assert plays(page)[-1] == {"uri": "spotify:track:t2", "action": "queue"}
    assert row.locator(".qdone").inner_text() == "QUEUED" and row.locator(".plus.done").count() == 1
    assert page.locator("#toast").count() == 0
    open_more(page, 2)                                                     # '...' opens the sheet, the button reads IN QUEUE (1)
    assert page.locator(".sbtn").all_inner_texts() == ["PLAY FROM HERE", "ONLY THIS TRACK", "PLAY NEXT", "IN QUEUE (1)"]
    assert page.evaluate("Math.min(...[...document.querySelectorAll('.sbtn')].map(b => b.offsetHeight))") >= 64
    assert page.evaluate("parseFloat(getComputedStyle(document.querySelector('.stitle .nm')).fontSize)") >= 26
    page.get_by_text("PLAY NEXT").click()
    page.wait_for_function("document.querySelectorAll('.sbtn.done').length === 2")
    page.click(".sheet .sx")
    page.wait_for_selector(".sheet", state="detached")
    assert plays(page)[-1] == {"uri": "spotify:track:t2", "action": "next"}
    n = len(plays(page))
    page.locator(".brow.br-t").nth(4).click(position={"x": 120, "y": 30})  # tap on the row: plays from here, to NOW, no sheet
    page.wait_for_selector("text=NOW PLAYING")
    assert len(plays(page)) == n + 1
    assert plays(page)[-1] == {"path": "spotify:playlist:chill", "action": "from_here", "from_item_id": "spotify:track:t4", "index": 4,
                              "following": plays(page)[-1]["following"]}
    assert plays(page)[-1]["following"][:2] == ["spotify:track:t5", "spotify:track:t6"] and len(plays(page)[-1]["following"]) == 45
    assert page.errors == []


def test_sv_row_tap_plus_and_sheet_labels(page):
    """UX2-14 in Swedish: same behaviour, SV sheet order and wording, QUEUED feedback."""
    page.evaluate("import('/js/i18n.js').then(m => m.setLang('sv'))")
    page.wait_for_timeout(200)
    page.click("[data-tab=src]")
    page.get_by_text("SPOTIFY").first.click()
    page.wait_for_selector(".brow")
    page.get_by_text("VISA ALLA SPELLISTOR").click()
    page.locator(".tile", has_text="Chill").first.click()
    page.wait_for_selector(".brow.br-t")
    row = page.locator(".brow.br-t").nth(2)
    row.locator(".plus").click()
    page.wait_for_selector(".brow.br-t .qdone")
    assert plays(page)[-1] == {"uri": "spotify:track:t2", "action": "queue"} and page.locator(".sheet").count() == 0
    assert row.locator(".qdone").inner_text() == "I KÖN"
    row.locator(".more").click()
    page.wait_for_selector(".sheet")
    assert page.locator(".sbtn").all_inner_texts() == ["SPELA FRÅN HÄR", "BARA DEN HÄR LÅTEN", "SPELA NÄSTA", "I KÖN (1)"]
    page.click(".sheet .sx")
    page.wait_for_selector(".sheet", state="detached")
    page.locator(".brow.br-t").nth(4).click(position={"x": 120, "y": 30})
    page.wait_for_function("window.amberMock.dev.plays.at(-1).action === 'from_here'")
    assert page.errors == []


def test_track_long_press_opens_sheet_and_only_this_track_plays_one(page):
    open_chill(page)
    box = page.locator(".brow.br-t").nth(2).bounding_box()
    page.mouse.move(box["x"] + 200, box["y"] + 30)
    page.mouse.down()
    page.wait_for_timeout(650)
    page.mouse.up()
    page.wait_for_selector(".sheet")
    assert not any(p.get("action") == "from_here" for p in plays(page))     # the long press did not also play
    page.get_by_text("ONLY THIS TRACK").click()
    assert plays(page)[-1] == {"uri": "spotify:track:t2", "action": "now"}
    page.wait_for_selector("text=NOW PLAYING")
    assert page.errors == []


def test_track_and_collection_sheets_share_order_and_the_encoder_reaches_it(page):
    open_chill(page)
    page.wait_for_function("window.amberMock.grabbed() && document.querySelectorAll('.brow.br-t').length > 3")
    for _ in range(6):
        page.keyboard.press("ArrowDown")
        if page.locator(".brow.br-t.focus").count():
            break
    focused(page, ".brow.br-t")
    page.keyboard.press("Enter")                                           # the encoder opens the full sheet (one push), first button focused
    page.wait_for_selector(".sheet")
    focused(page, ".sheet .sbtn")
    track = page.locator(".sbtn").all_inner_texts()
    page.keyboard.press("ArrowDown")                                       # reach ONLY THIS TRACK, then PLAY NEXT, then ADD TO QUEUE
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    page.wait_for_timeout(300)                                             # (two pushes closer than 250 ms are a double push = BACK)
    page.keyboard.press("Enter")
    page.wait_for_selector(".sbtn.done")
    assert plays(page)[-1]["action"] == "queue" and page.locator(".sbtn.done").inner_text() == "IN QUEUE (1)"
    page.click(".sheet .sx")
    page.wait_for_selector(".sheet", state="detached")
    assert track == ["PLAY FROM HERE", "ONLY THIS TRACK", "PLAY NEXT", "ADD TO QUEUE"]
    assert page.errors == []


def test_long_press_on_album_row_opens_sheet_and_tap_does_not(page):
    enter_spotify(page)
    row = page.locator(".brow", has_text="Kind of Blue").first
    box = row.bounding_box()
    page.mouse.move(box["x"] + 200, box["y"] + 30)
    page.mouse.down()
    page.wait_for_timeout(650)
    page.mouse.up()
    page.wait_for_selector(".sheet")
    assert page.locator(".sbtn").all_inner_texts() == ["PLAY NOW", "SHUFFLE", "PLAY NEXT", "ADD TO QUEUE"]
    page.get_by_text("ADD TO QUEUE").click()
    assert plays(page)[-1] == {"uri": "spotify:album:al0", "action": "queue"}
    assert page.locator(".sbtn.done").inner_text() == "IN QUEUE (1)"
    assert page.locator(".bdetail").count() == 0                           # the long-press did not also drill in
    page.click(".sheet .sx")
    page.wait_for_selector(".sheet", state="detached")
    page.locator(".brow", has_text="Chill").first.click(position={"x": 100, "y": 30})   # a short tap on a browsable row drills in
    page.wait_for_selector(".bdetail")
    page.get_by_role("button", name="SHUFFLE").click()
    assert plays(page)[-1] == {"uri": "spotify:playlist:chill", "action": "now", "shuffle": True}
    assert page.errors == []


def test_collection_rows_have_more_not_plus_and_the_same_sheet_order(page):
    enter_spotify(page)
    row = page.locator(".brow", has_text="Kind of Blue").first
    assert row.locator(".plus").count() == 0
    row.locator(".more").click()
    page.wait_for_selector(".sheet")
    assert page.locator(".sbtn").all_inner_texts() == ["PLAY NOW", "SHUFFLE", "PLAY NEXT", "ADD TO QUEUE"]    # play, play, next, queue as on tracks
    assert page.locator(".bdetail").count() == 0
    assert page.errors == []


def test_playlist_queue_cap_message(page):
    enter_spotify(page)
    page.get_by_text("SEE ALL PLAYLISTS").click()
    row = page.locator(".tile", has_text="Chill").first
    box = row.bounding_box()
    page.mouse.move(box["x"] + 200, box["y"] + 30)
    page.mouse.down()
    page.wait_for_timeout(650)
    page.mouse.up()
    page.get_by_text("PLAY NEXT").click()
    assert page.locator(".sbtn.done").inner_text() == "IN QUEUE (1)"


def focused(pg, selector):
    """Wait for a condition instead of a delay: the element matching `selector` is the highlighted one."""
    pg.wait_for_function("s => document.querySelector(s + '.focus') !== null", arg=selector)


def long_back(page):
    """UX2-16: in a long list the first hold is the letter jump and the second goes back; in a short one the first goes back."""
    page.evaluate("window.amberMock.event('encoder_long', {})")
    page.wait_for_timeout(150)
    if page.locator(".letterjump:visible").count():
        page.evaluate("window.amberMock.event('encoder_long', {})")


def test_encoder_rotates_highlight_pushes_and_long_press_goes_back(page):
    """Deterministic: every step waits for the state it needs (grabbed encoder, loaded page, visible cursor), never for time.
    The old version raced a requestAnimationFrame in the browse screen that reset the cursor after the first key presses."""
    enter_spotify(page)
    page.wait_for_function("window.amberMock.grabbed()")
    page.keyboard.press("ArrowDown")                                       # the first press enters NAV and shows the cursor
    page.wait_for_function("document.querySelector('.brow.focus')?.dataset.uri === 'spotify:album:al0'")
    page.keyboard.press("ArrowDown")                                       # UX2-04: a collection row's PLAY is its own stop right after it
    page.wait_for_function("document.querySelector('.rplay.focus')?.closest('.brow').dataset.uri === 'spotify:album:al0'")
    page.keyboard.press("ArrowDown")
    page.wait_for_function("document.querySelector('.brow.focus')?.dataset.uri === 'spotify:playlist:chill'")
    for _ in range(6):
        page.keyboard.press("ArrowDown")
    assert page.evaluate("(() => { const f = document.querySelector('.brow.focus, .rplay.focus'), l = document.querySelector('.blist').getBoundingClientRect(), r = f.getBoundingClientRect(); return r.top >= l.top && r.bottom <= l.bottom; })()")
    for _ in range(40):                                                    # back to the first row (one more would reach the tabs)
        if page.evaluate("document.querySelector('.brow.focus')?.dataset.uri === 'spotify:album:al0'"):
            break
        page.keyboard.press("ArrowUp")
        page.wait_for_timeout(30)
    page.wait_for_function("document.querySelector('.brow.focus')?.dataset.uri === 'spotify:album:al0'")
    page.keyboard.press("Enter")                                           # push on a browsable row drills in
    page.wait_for_selector(".bdetail")
    page.wait_for_function("window.amberMock.grabbed() && document.querySelectorAll('.brow.br-t').length > 3")
    page.keyboard.press("ArrowDown")                                       # first turn reveals the cursor on PLAY ...
    page.keyboard.press("ArrowDown")                                       # ... SHUFFLE ...
    page.keyboard.press("ArrowDown")                                       # ... first track
    focused(page, ".brow.br-t")
    page.wait_for_timeout(300)                                             # (two pushes closer than 250 ms are a double push = BACK)
    page.keyboard.press("Enter")                                           # push on a track opens the sheet
    page.wait_for_selector(".sheet")
    focused(page, ".sheet .sbtn")
    page.evaluate("window.amberMock.event('encoder_long', {})")           # long-press closes the sheet first ...
    page.wait_for_selector(".sheet", state="detached")
    long_back(page)                                                        # ... then goes back one level
    page.wait_for_function("document.querySelector('.crumb')?.textContent === 'SRC > SPOTIFY' && !document.querySelector('.bdetail')")
    long_back(page)                                                        # at the root: home
    page.wait_for_selector(".now .title")
    assert page.errors == []


def test_search_debounce_groups_more_and_recent_queries(page):
    enter_spotify(page)
    page.click("text=SEARCH")
    page.wait_for_selector(".sfield")
    page.wait_for_function("document.activeElement.classList.contains('sfield')")   # focus on entry: squeekboard pops up
    assert "TYPE TO SEARCH" in page.inner_text(".blist")
    assert page.locator(".stog.d").inner_text() == "+ NAS"
    page.locator(".stog.d").click()                                       # an unset source leads to its setup (the SRC list), no note
    page.wait_for_selector(".src")
    assert page.locator("#note").is_hidden() and page.locator(".stog").count() == 0
    page.click("text=SEARCH")
    page.wait_for_selector(".sfield")
    assert page.locator(".stog.on").inner_text() == "SPOTIFY"
    page.click(".sfield")
    page.keyboard.type("miles", delay=40)                                  # typing must not trigger back/home keys
    page.wait_for_timeout(250)
    assert page.evaluate("window.amberMock.dev.searches.length") == 0     # debounced: nothing sent yet
    page.wait_for_selector(".bsec")
    sent = page.evaluate("window.amberMock.dev.searches")
    assert len(sent) == 1 and sent[0]["q"] == "miles" and sent[0]["source"] == "spotify"
    heads = page.locator(".bsec").all_inner_texts()
    assert heads == ["TRACKS", "ALBUMS", "ARTISTS", "PLAYLISTS"]
    assert page.locator(".brow.br-t").count() == 10
    page.locator(".brow.all", has_text="MORE").first.click()               # MORE under TRACKS: next 10 for that type only
    page.wait_for_function("document.querySelectorAll('.brow.br-t').length === 20")
    assert page.evaluate("window.amberMock.dev.searches.at(-1)") == {"q": "miles", "source": "spotify", "types": ["track"], "offset": 10}
    page.keyboard.press("Enter")
    page.locator(".brow.br-b").first.click()                               # tapping a result remembers the query and drills in
    page.wait_for_selector(".bdetail")
    page.click(".bk")
    page.wait_for_selector(".sfield")
    page.fill(".sfield", "")
    page.wait_for_function("document.querySelector('.blist').innerText.includes('RECENT SEARCHES')")
    assert page.locator(".schips .schip").all_inner_texts()[0].strip() == "MILES"
    assert page.evaluate("window.amberMock.dev.recent") == ["miles"]
    page.fill(".sfield", "zzz")
    page.wait_for_selector("text=NO RESULTS")
    assert page.errors == []


def test_not_signed_in_and_error_retry_and_unavailable_section(browser, server):
    pg = open_page(browser, server, "mock=1&signed=0")
    enter_spotify_signed_out(pg)
    assert "NOT SIGNED IN" in pg.inner_text(".blist")
    pg.click(".signin")                                                    # spotify.login -> signed in -> the page loads by itself
    pg.wait_for_selector(".brow")
    assert pg.inner_text(".crumb") == "SRC > SPOTIFY"
    pg.close()

    pg = open_page(browser, server)
    pg.evaluate("window.amberMock.dev.fail = 'Spotify API home failed (500)'")
    pg.click("[data-tab=src]")
    pg.get_by_text("SPOTIFY").first.click()
    pg.wait_for_selector(".neterr .retry")
    assert "COULD NOT LOAD" in pg.inner_text(".blist")
    pg.click(".neterr .retry")                                                # the retry row works
    pg.wait_for_selector(".brow.br-b")
    pg.close()

    pg = open_page(browser, server)
    pg.evaluate("window.amberMock.dev.unavailable = ['saved_albums']")
    enter_spotify(pg)
    assert "SAVED ALBUMS" not in pg.inner_text(".blist")                   # the unavailable section is hidden
    assert pg.errors == []
    pg.close()


def enter_spotify_signed_out(pg):
    pg.click("[data-tab=src]")
    pg.get_by_text("SPOTIFY").first.click()
    pg.wait_for_selector(".signin")


def test_short_viewport_is_not_scaled_and_search_stays_visible(browser, server):
    pg = open_page(browser, server)
    try:
        enter_spotify(pg)
        pg.click("text=SEARCH")
        pg.wait_for_selector(".sfield")
        pg.set_viewport_size({"width": 960, "height": 272})                 # squeekboard's exclusive zone halves the window
        pg.wait_for_timeout(200)
        assert pg.evaluate("getComputedStyle(document.getElementById('stage')).transform") in ("matrix(1, 0, 0, 1, 0, 0)", "none")
        assert pg.evaluate("document.documentElement.classList.contains('short')")
        assert pg.evaluate("document.getElementById('app').getBoundingClientRect().width") == 960
        box = pg.locator(".sfield").bounding_box()
        assert box["y"] >= 0 and box["y"] + box["height"] <= 272 and box["width"] > 100      # 1:1: the field keeps its 64 px height
        assert box["height"] > 60
        pg.click(".sfield")
        pg.set_viewport_size({"width": 960, "height": 544})                 # keyboard hidden: normal layout again
        pg.wait_for_timeout(200)
        assert not pg.evaluate("document.documentElement.classList.contains('short')")
        assert pg.evaluate("document.getElementById('app').getBoundingClientRect().height") == 544
    finally:
        pg.close()


def test_now_transport_is_anchored_to_the_bottom(browser, server):
    pg = open_page(browser, server)
    try:
        bottoms = []
        for title in ("A", "A VERY LONG TITLE " * 6):
            pg.evaluate("t => { document.querySelector('.title span').textContent = t; document.querySelector('.album').style.display = t.length > 1 ? 'none' : ''; }", title)
            bottoms.append(pg.evaluate("document.querySelector('.transport').getBoundingClientRect().bottom"))
        assert bottoms[0] == bottoms[1] and 544 - bottoms[0] <= 32
        assert pg.evaluate("document.querySelector('.transport').getBoundingClientRect().top") > pg.evaluate("document.querySelector('.cover').getBoundingClientRect().bottom")
    finally:
        pg.close()


def test_cursor_is_not_reset_by_a_late_frame_after_drilling_in(page):
    """Regression for the flaky encoder test: opening a page used to restore scroll/cursor in a requestAnimationFrame, which could run
    after the first encoder turns and snap the cursor back to the first item. Turns made in the same task as the navigation (before any
    frame) must survive the next two frames."""
    enter_spotify(page)
    page.evaluate("""async () => {
      const key = k => window.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true }));
      document.querySelector('.brow[data-uri="spotify:playlist:chill"]').click();           // drill in (no frame can run before the keys)
      for (let i = 0; i < 20 && !document.querySelector('.bdetail'); i++) await Promise.resolve();
      key('ArrowDown'); key('ArrowDown');                                                  // reveal the cursor, then PLAY -> SHUFFLE
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    }""")
    assert page.locator(".bdetail .focus").inner_text() == "SHUFFLE"
    assert page.errors == []


def test_new_folder_and_new_search_start_at_the_top(page):
    enter_spotify(page)
    page.locator(".blist").evaluate("e => e.scrollTop = e.scrollHeight")
    page.get_by_text("SEE ALL PLAYLISTS").click()                          # a new folder: top, whatever the list above was scrolled to
    page.wait_for_selector(".tile")
    page.wait_for_timeout(150)
    assert page.evaluate("document.querySelector('.blist').scrollTop") == 0
    page.click(".bk")
    page.wait_for_selector(".crumb")
    page.click("text=SEARCH")
    page.wait_for_selector(".sfield")
    page.click(".sfield")
    page.keyboard.type("miles", delay=30)
    page.wait_for_selector(".bsec")
    page.locator(".blist").evaluate("e => e.scrollTop = e.scrollHeight")
    page.fill(".sfield", "davis")                                          # a new search replaces the results: top again
    page.wait_for_function("window.amberMock.dev.searches.at(-1)?.q === 'davis'")
    page.wait_for_timeout(300)
    assert page.evaluate("document.querySelector('.blist').scrollTop") == 0
    assert page.errors == []


def test_contextmenu_is_blocked_and_long_press_still_opens_the_sheet(page):
    assert page.evaluate("document.body.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true})) === false")
    assert page.evaluate("getComputedStyle(document.body).userSelect") == "none"
    open_chill(page)
    box = page.locator(".brow.br-t").nth(2).bounding_box()
    page.mouse.move(box["x"] + 200, box["y"] + 30)
    page.mouse.down()
    page.wait_for_timeout(650)
    assert page.evaluate("document.querySelector('.brow.br-t').dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true})) === false")
    page.mouse.up()
    page.wait_for_selector(".sheet")
    assert page.errors == []


def test_adding_a_whole_playlist_to_the_queue_shows_progress_not_an_error(page):
    """The backend replies at once (tracks are queued in the background, notices follow): no timeout or error in the shell."""
    enter_spotify(page)
    row = page.locator(".brow", has_text="Chill").first
    box = row.bounding_box()
    page.mouse.move(box["x"] + 200, box["y"] + 30)
    page.mouse.down()
    page.wait_for_timeout(650)
    page.mouse.up()
    page.wait_for_selector(".sheet")
    page.get_by_text("ADD TO QUEUE").click()
    page.wait_for_selector(".sbtn.done")
    page.click(".sheet .sx")
    page.wait_for_selector(".sheet", state="detached")
    assert plays(page)[-1] == {"uri": "spotify:playlist:chill", "action": "queue"}
    body = page.inner_text("body").upper()
    assert "TIMEOUT" not in body and "ERR " not in body
    page.wait_for_timeout(300)
    assert page.errors == []


def test_play_from_here_follows_the_reversed_order_on_screen(page):
    open_chill(page)
    page.locator("[data-act=reverse]").click()
    page.wait_for_function("document.querySelectorAll('.brow.br-t').length === 60")
    page.locator(".brow.br-t").nth(1).click(position={"x": 120, "y": 30})   # the second row on screen = the second last of the playlist; a tap plays from here
    p = plays(page)[-1]
    assert p["from_item_id"] == "spotify:track:t58" and p["index"] == 58 and p["order"] == "reverse"
    assert p["following"][:3] == ["spotify:track:t57", "spotify:track:t56", "spotify:track:t55"] and len(p["following"]) == 50
    assert page.errors == []
