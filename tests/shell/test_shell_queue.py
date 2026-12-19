"""QUEUE screen in mock mode (S4/S5): a sub-screen of NOW (QUEUE button, BACK, NOW tab stays lit), groups, action sheet, encoder, empty states, VIEW QUEUE.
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
    """Queue via the QUEUE button on NOW (the queue is not a tab)."""
    if not pg.locator(".qbtn").count():
        pg.click("[data-tab=now]")
        pg.wait_for_selector(".qbtn")
        pg.wait_for_timeout(350)
    pg.click(".qbtn")
    pg.wait_for_selector(".qcur")
    pg.wait_for_timeout(350)                                            # the wipe clips hit-testing while it runs


def encoder(pg, name, **data):
    pg.evaluate("([n, d]) => window.amberMock.event(n, d)", [name, data])


def test_four_tabs_at_132_px_and_the_status_line_fits(page):
    page.evaluate("""() => { const m = window.amberMock; m.setHeadphones(true); m.state.volume.db = -45; m.push();
      document.getElementById('st-clip').hidden = false; }""")
    page.wait_for_timeout(100)
    box = lambda sel: page.locator(sel).bounding_box()
    assert page.locator(".tab").count() == 4 and page.locator("[data-tab=que]").count() == 0
    tabs = [box(f"[data-tab={t}]") for t in ("now", "src", "dsp", "sys")]
    assert [t["width"] for t in tabs] == [132] * 4 and all(t["height"] == 56 for t in tabs)
    assert [t["x"] for t in tabs] == [12, 152, 292, 432]                   # 8 px gaps; one fixed width (UX2-26)
    status = box("#status")
    assert status["x"] >= tabs[-1]["x"] + tabs[-1]["width"] + 8
    assert page.locator("#kbd").is_hidden() and status["x"] + status["width"] <= 960        # no text field: the status area has the corner (UX2-29)
    fits = "() => { const e = document.getElementById('status'); return e.scrollWidth <= e.clientWidth; }"
    assert page.evaluate(fits)                                              # headphones + volume + CLIP
    page.evaluate("async () => (await import('/js/store.js')).store.setConnected(false)")
    page.wait_for_selector("#nolink:not([hidden])")
    assert page.evaluate(fits) and page.locator("#st-out").is_hidden()      # no link: the banner shows and the (stale) status text is hidden
    page.evaluate("() => { const m = window.amberMock; m.state.services.camilladsp = false; m.push(); }")
    page.wait_for_selector("#st-dsp:not([hidden])")
    assert page.evaluate(fits) and page.locator("#st-dsp").is_visible()     # NO LINK banner, CLIP and DSP OFFLINE at once
    shot(page, "tabs-4")
    page.evaluate("async () => (await import('/js/store.js')).store.setConnected(true)")
    page.evaluate("""() => { const m = window.amberMock; m.state.services.camilladsp = true; m.state.dsp.clipped = true;
      m.state.bluetooth.devices = [{ addr: 'AA', name: 'Living Room Bluetooth Speaker With A Long Name', connected: true }]; m.push(); }""")
    page.wait_for_function("() => !document.getElementById('st-bt').hidden && !document.getElementById('st-clip').hidden")
    assert page.evaluate(fits)                                              # a long device name + CLIP: nothing spills
    bt, play, clip, st = box("#st-bt"), box("#st-play"), box("#st-clip"), box("#status")
    assert play["x"] + play["width"] <= st["x"] + st["width"] + 0.5         # the play state is whole and inside the status area
    assert clip["x"] + clip["width"] <= st["x"] + st["width"] + 0.5
    assert page.evaluate("() => { const e = document.getElementById('st-bt'); return e.scrollWidth > e.clientWidth; }")  # the device name gave way
    shot(page, "tabs-long-device")
    page.click("[data-tab=sys]")
    page.wait_for_function("() => Math.abs(document.getElementById('tabhl').getBoundingClientRect().x - document.querySelector('[data-tab=sys]').getBoundingClientRect().x) < 2")
    hl = page.locator("#tabhl").bounding_box()
    assert abs(hl["x"] - tabs[3]["x"]) < 2 and abs(hl["width"] - 132) < 2     # the sliding highlight sits on SYS
    assert page.errors == []


def test_now_control_band_is_anchored_and_every_button_is_a_touch_target(page):
    box = lambda el: el.bounding_box()
    band = page.locator(".transport")
    shot(page, "now")
    bottom = box(band)["y"] + box(band)["height"]
    assert bottom == 520                                                    # view bottom (544) - 16 padding - 8 margin, whatever the content
    btns = [bb for bb in (box(b) for b in page.locator(".transport button").all()) if bb]      # SHOW VIDEO is hidden here
    assert len(btns) == 8 and page.locator(".transport .qbtn").inner_text().startswith("QUEUE")
    assert all(b["width"] >= 64 and b["height"] >= 64 for b in btns)
    assert all(b["y"] + b["height"] <= 544 and b["x"] >= 24 and b["x"] + b["width"] <= 936 for b in btns)
    xs = sorted(btns, key=lambda b: b["x"])
    assert all(b["x"] >= a["x"] + a["width"] + 8 for a, b in zip(xs, xs[1:]))          # no overlaps, gaps of at least 8 px
    vol = box(page.locator(".volbox"))
    assert xs[6]["x"] + xs[6]["width"] <= vol["x"] and vol["x"] + vol["width"] <= xs[7]["x"]    # "-" bar "+" in that order (MUTE before them)
    page.evaluate("() => { const m = window.amberMock; m.loadTrack(1); }")     # a very long title does not move the band
    page.wait_for_timeout(300)
    assert box(page.locator(".transport"))["y"] + box(page.locator(".transport"))["height"] == bottom
    assert page.errors == []


def test_queue_is_a_sub_screen_of_now_with_a_back_button(page):
    page.click(".qbtn")
    page.wait_for_selector(".qcur")
    page.wait_for_timeout(350)
    assert page.locator(".tab.active").all_inner_texts() == ["NOW"]
    hl, now = page.locator("#tabhl").bounding_box(), page.locator("[data-tab=now]").bounding_box()
    assert abs(hl["x"] - now["x"]) < 2
    back = page.locator(".qback")
    assert back.inner_text() == "< BACK" and back.evaluate("b => [b.offsetWidth, b.offsetHeight]")[0] >= 64 and back.evaluate("b => b.offsetHeight") >= 64
    shot(page, "queue-sub-screen")
    back.click()
    page.wait_for_selector(".now .title")
    assert page.locator(".tab.active").all_inner_texts() == ["NOW"] and page.errors == []
    page.click(".qbtn")                                                    # the NOW tab also leaves the queue
    page.wait_for_selector(".qcur")
    page.wait_for_timeout(350)
    page.click("[data-tab=now]")
    page.wait_for_selector(".now .title")
    assert page.errors == []


def test_queue_groups_rows_and_labels(page):
    open_queue(page)
    assert page.locator(".qcur .qtag").inner_text() == "NOW"
    assert "BLUE IN GREEN" in page.locator(".qcur .nm").inner_text().upper()
    assert page.locator(".qlab").inner_text() == "NOW > SPOTIFY QUEUE" and page.locator(".qshare").inner_text() == "SHARED WITH YOUR PHONE"
    assert page.locator(".bsec").all_inner_texts() == ["QUEUED BY YOU", "NEXT FROM KIND OF BLUE", "AUTOPLAY"]
    assert [page.locator(f".qrow[data-origin={o}]").count() for o in ("queue", "context", "autoplay")] == [3, 6, 2]
    assert page.evaluate("[...new Set([...document.querySelectorAll('.qrow')].map(r => r.offsetHeight))]") == [72]
    shot(page, "queue")
    assert page.errors == []


def test_tap_any_upcoming_row_offers_only_jump(page):
    open_queue(page)
    page.locator(".qrow[data-origin=queue]").first.click()                 # user-queued rows can be jumped to too (skip_next in Soloist)
    page.wait_for_selector(".sheet")
    assert page.locator(".sbtn").all_inner_texts() == ["JUMP HERE"]
    page.locator(".scrim").click(position={"x": 5, "y": 5})
    page.wait_for_selector(".sheet", state="detached")
    page.locator(".qrow[data-origin=autoplay]").first.click()
    page.wait_for_selector(".sheet")
    page.locator(".scrim").click(position={"x": 5, "y": 5})
    page.wait_for_selector(".sheet", state="detached")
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
    open_queue(page)
    encoder(page, "encoder_push")                                          # a push enters NAV and shows the cursor, then 3 rows down = first context row
    for _ in range(3):
        encoder(page, "encoder", delta=1)
    assert page.locator(".qrow.focus").get_attribute("data-origin") == "context"
    encoder(page, "encoder_push")
    page.wait_for_selector(".sheet")
    assert page.locator(".sbtn.focus").inner_text() == "JUMP HERE"
    encoder(page, "encoder_long")                                          # long-press closes the sheet first ...
    page.wait_for_selector(".sheet", state="detached")
    assert page.locator(".qrow").count() == 11
    encoder(page, "encoder_long")                                          # ... then goes back to where the queue was opened from (NOW)
    page.wait_for_selector(".now .title")
    assert page.locator(".tab.active").all_inner_texts() == ["NOW"]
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
    assert pg.locator(".crumb").inner_text().startswith("SRC > SPOTIFY")
    assert pg.errors == []
    pg.close()


def test_nas_queue_empty_state(browser, server):
    pg = open_page(browser, server, "mock=1")                              # mock source is NAS
    open_queue(pg)
    assert pg.locator(".qlab").inner_text() == "NOW > NAS QUEUE"
    assert "QUEUE IS EMPTY" in pg.locator(".qempty").inner_text()
    pg.close()


def test_youtube_queue_empty_state(page):
    page.click("[data-tab=src]")
    page.get_by_text("YOUTUBE").first.click()                       # opens its search (the source switches when something plays)
    page.wait_for_selector(".sfield")
    page.evaluate("window.amberMock.handlers['source.select']({source: 'youtube'})")
    page.click("[data-tab=now]")
    page.wait_for_timeout(350)
    open_queue(page)
    assert page.locator(".qlab").inner_text() == "NOW > YOUTUBE"
    assert "QUEUE IS EMPTY" in page.locator(".qempty").inner_text()


def test_queue_note_after_browse_action_and_queue_via_now(page):
    page.click("[data-tab=src]")
    page.get_by_text("SPOTIFY").first.click()
    page.wait_for_selector(".brow")
    page.wait_for_timeout(350)
    page.get_by_text("SEE ALL PLAYLISTS").click()
    page.locator(".tile", has_text="Chill").first.click()
    page.wait_for_selector(".bdetail")
    page.locator(".brow.br-t").nth(2).locator(".more").click()
    page.get_by_text("PLAY NEXT").click()
    page.wait_for_selector(".sbtn.done")                                # in-place cue on the pressed button, no toast, no top-bar note
    assert page.locator(".sbtn.done").inner_text() == "IN QUEUE (1)" and page.locator("#toast").count() == 0 and page.locator("#note").is_hidden()
    page.click(".sheet .sx")
    page.wait_for_selector(".sheet", state="detached")
    shot(page, "note-after-browse")
    page.locator(".brow.br-t").nth(3).locator(".more").click()
    page.get_by_text("ADD TO QUEUE").click()
    page.wait_for_selector(".sbtn.done")
    page.click(".sheet .sx")
    page.wait_for_selector(".sheet", state="detached")
    page.click("[data-tab=now]")
    page.locator(".qbtn").click()
    page.wait_for_selector(".qcur")
    page.wait_for_timeout(350)
    assert page.locator(".tab.active").all_inner_texts() == ["NOW"]       # the queue belongs to NOW, from any tab
    assert page.locator(".qrow[data-origin=queue]").count() == 5            # the new tracks is under QUEUED BY YOU
    page.locator(".qrow[data-origin=queue]").last.locator(".nm").inner_text()
    page.locator(".qback").click()                                         # opened from NOW: BACK returns to NOW
    page.wait_for_selector(".now")
    assert page.locator(".tab.active").all_inner_texts() == ["NOW"]
    assert page.errors == []


def test_an_older_queue_payload_never_replaces_a_newer_one(page):
    res = page.evaluate("""async () => {
      const { store } = await import('/js/store.js');
      const mk = (rev, name) => ({ source: 'spotify', rev, current: null, previous: [], upcoming: [{ id: name, name, origin: 'queue', index: 0 }], capabilities: {} });
      store.setQueue(mk(5, 'new'));
      store.setQueue(mk(4, 'late reply'));                  // computed earlier, arrived later
      const kept = store.queues.spotify.upcoming[0].name;
      store.setQueue({ ...mk(0, 'unversioned'), rev: undefined });   // payloads without rev (older backends) still apply
      return [kept, store.queues.spotify.upcoming[0].name];
    }""")
    assert res == ["new", "unversioned"] and page.errors == []
