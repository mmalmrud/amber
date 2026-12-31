"""NOW screen in mock mode: hero text sizes and fit, volume hold-to-repeat / bar / MUTE, tap-to-seek, the YouTube error and SHOW VIDEO
layout, the empty state (CHOOSE A SOURCE), shuffle/repeat state. Screenshots go to $AMBER_SHOTS (default: not saved)."""
import functools
import http.server
import os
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
def open_now(browser, server):
    pages = []

    def make(query="source=spotify"):
        pg = browser.new_page(viewport={"width": 960, "height": 544})
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.set_default_timeout(6000)
        pg.goto(f"{server}/index.html?mock=1&{query}")
        pg.wait_for_selector(".now .title")
        pg.wait_for_timeout(500)
        pages.append(pg)
        return pg

    yield make
    for pg in pages:
        assert pg.errors == []
        pg.close()


def shot(pg, name):
    d = os.environ.get("AMBER_SHOTS")
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(Path(d) / f"{name}.png"))


def mock(pg, js):
    return pg.evaluate("() => { const m = window.amberMock; " + js + " }")


def set_track(pg, title, artist="ARTIST", album="ALBUM", **extra):
    pg.evaluate("([t, a, b, x]) => { const m = window.amberMock; Object.assign(m.state.now, { title: t, artist: a, album: b, duration: 200, position: 30, playing: true }, x); m.push(); }",
                [title, artist, album, extra])
    pg.wait_for_timeout(400)


def box(pg, sel):
    return pg.locator(sel).bounding_box()


def test_hero_text_sizes_and_fit(open_now):
    pg = open_now()
    fs = lambda sel: float(pg.evaluate("s => parseFloat(getComputedStyle(document.querySelector(s)).fontSize)", sel))
    assert (fs(".now .title"), fs(".now .artist"), fs(".now .album"), fs(".volbox")) == (72, 44, 32, 44)
    set_track(pg, "A VERY LONG TITLE THAT SCROLLS ACROSS THE WHOLE INFO COLUMN FOR SURE", "AN EQUALLY LONG ARTIST NAME THAT MUST SCROLL ACROSS", "AN ALBUM NAME " * 5)
    pg.wait_for_function("document.querySelectorAll('.now .mq.go').length === 2", timeout=8000)      # title and artist wander when they do not fit; the album line wraps (UX2-21)
    for sel in (".artist",):
        assert pg.locator(sel).evaluate("e => e.classList.contains('go') && !!e.querySelector('span')")
    assert pg.locator(".album").evaluate("e => !e.classList.contains('go') && !e.querySelector('span') && e.scrollWidth <= e.clientWidth + 1")
    # the info column keeps everything inside the screen and above the transport row
    info, tr, pgb, times = box(pg, ".info"), box(pg, ".transport"), box(pg, ".pg"), box(pg, ".times")
    assert times["y"] + times["height"] <= tr["y"] and pgb["height"] == 48 and info["x"] + info["width"] <= 960
    shot(pg, "now-long-en")


def test_transport_fits_in_the_row_and_buttons_are_64(open_now):
    pg = open_now("source=youtube")
    pg.evaluate("() => { const m = window.amberMock; m.state.now.source = 'youtube'; m.state.now.title = 'X'; m.state.youtube.video_hidden = true; m.push(); }")
    pg.wait_for_selector(".vidbtn", state="visible")
    for b in pg.locator(".transport .btn").all():
        bb = b.bounding_box()
        assert bb["height"] >= 64 and bb["width"] >= 64 and 0 <= bb["x"] and bb["x"] + bb["width"] <= 960, b.inner_text()
    assert box(pg, ".volbox")["height"] >= 64
    right = pg.evaluate("() => Math.max(...[...document.querySelectorAll('.transport .btn')].filter(e => e.getBoundingClientRect().width).map(e => e.getBoundingClientRect().right))")
    assert right <= 944.5, right                                        # the band fills to the 16 px inset (UX2-21); allow sub-pixel rounding on the Pi


def test_volume_hold_repeats_and_accelerates(open_now):
    pg = open_now()
    mock(pg, "m.state.volume.db = -40; m.dev.volCalls.length = 0; m.push();")
    pg.wait_for_timeout(300)
    b = box(pg, "[aria-label='volume up']")
    pg.mouse.move(b["x"] + 30, b["y"] + 30)
    pg.mouse.down()
    # wait on the commands, not on a clock: held long enough, the repeats come and the step doubles
    pg.wait_for_function("window.amberMock.dev.volCalls.filter(c => c.cmd === 'step' && Math.abs(c.steps) === 2).length >= 1", timeout=15000)
    pg.mouse.up()
    steps = pg.evaluate("window.amberMock.dev.volCalls.filter(c => c.cmd === 'step').map(c => c.steps)")
    n = len(steps)
    assert n >= 5, n                                                         # 1 at once, the first repeat after 450 ms, then every <= 280 ms
    assert 2 in [abs(x) for x in steps]                                      # after 1.5 s the step doubles
    pg.wait_for_timeout(500)
    assert pg.evaluate("window.amberMock.dev.volCalls.filter(c => c.cmd === 'step').length") == n         # released: it stops
    # a plain tap steps once (the pointer press, not a second step from the click)
    mock(pg, "m.dev.volCalls.length = 0;")
    pg.locator("[aria-label='volume down']").click()
    pg.wait_for_timeout(300)
    assert pg.evaluate("window.amberMock.dev.volCalls.filter(c => c.cmd === 'step')") == [{"cmd": "step", "steps": -1}]
    # a click without a pointer press (the push button) steps once as well
    mock(pg, "m.dev.volCalls.length = 0;")
    pg.evaluate("document.querySelector(\"[aria-label='volume up']\").click()")
    pg.wait_for_timeout(200)
    assert pg.evaluate("window.amberMock.dev.volCalls.filter(c => c.cmd === 'step')") == [{"cmd": "step", "steps": 1}]


def test_volume_bar_tap_and_drag_set_the_level(open_now):
    pg = open_now()
    st = pg.evaluate("({lo: window.amberMock.state.volume.min_db, hi: window.amberMock.state.volume.max_db})")
    b = box(pg, ".volbox")
    pg.mouse.move(b["x"] + b["width"] * 0.5, b["y"] + 30)
    pg.mouse.down()
    pg.mouse.move(b["x"] + b["width"] * 0.9, b["y"] + 30, steps=5)
    pg.mouse.up()
    pg.wait_for_timeout(400)
    db = pg.evaluate("window.amberMock.state.volume.db")
    want = st["lo"] + 0.9 * (st["hi"] - st["lo"])
    assert abs(db - want) <= (st["hi"] - st["lo"]) * 0.05, (db, want)
    assert pg.locator(".volbox span").inner_text() == f"{round(db * 2) / 2:g} dB"


def test_mute_button_toggles(open_now):
    pg = open_now()
    assert pg.locator(".mutebtn").inner_text() == "MUTE" and "is-on" not in (pg.locator(".mutebtn").get_attribute("class") or "").split()
    pg.click(".mutebtn")
    pg.wait_for_function("window.amberMock.state.volume.muted === true")
    assert "is-on" in pg.locator(".mutebtn").get_attribute("class").split() and "on" not in pg.locator(".mutebtn").get_attribute("class").split() and pg.locator(".mutebtn").inner_text() == "[X] MUTE" and pg.locator(".volbox span").inner_text() == "MUTE"
    pg.click(".mutebtn")
    pg.wait_for_function("window.amberMock.state.volume.muted === false")


def test_seek_on_spotify_and_not_on_bluetooth(open_now):
    pg = open_now()
    set_track(pg, "SONG")
    b = box(pg, ".pg")
    assert b["height"] >= 32
    pg.mouse.click(b["x"] + b["width"] * 0.5, b["y"] + 16)
    pg.wait_for_timeout(300)
    calls = pg.evaluate("window.amberMock.dev.seekCalls")
    assert len(calls) == 1 and abs(calls[0] - 100) <= 4, calls
    bt = open_now("source=bluetooth")
    assert bt.locator(".pg").evaluate("e => e.classList.contains('ro')")
    b = box(bt, ".pg")
    bt.mouse.click(b["x"] + 40, b["y"] + 16)
    bt.wait_for_timeout(200)
    assert bt.evaluate("window.amberMock.dev.seekCalls") == []


def test_seek_on_nas_but_not_on_usb(open_now):
    nas = open_now("source=nas")
    set_track(nas, "SONG", source="nas")
    assert not nas.locator(".pg").evaluate("e => e.classList.contains('ro')")
    b = box(nas, ".pg")
    nas.mouse.click(b["x"] + b["width"] * 0.25, b["y"] + 16)
    nas.wait_for_timeout(300)
    calls = nas.evaluate("window.amberMock.dev.seekCalls")
    assert len(calls) == 1 and abs(calls[0] - 50) <= 4, calls
    usb = open_now("source=usb")
    set_track(usb, "LINE IN", source="usb")
    assert usb.locator(".pg").evaluate("e => e.classList.contains('ro')")
    b = box(usb, ".pg")
    usb.mouse.click(b["x"] + 40, b["y"] + 16)
    usb.wait_for_timeout(200)
    assert usb.evaluate("window.amberMock.dev.seekCalls") == []


def test_youtube_error_does_not_overlap_and_replaces_the_album(open_now):
    pg = open_now("source=youtube")
    set_track(pg, "A VIDEO", "CHANNEL", "THE ALBUM", source="youtube")
    mock(pg, "m.state.youtube.video_hidden = true; m.state.youtube.error = 'STREAM STALLED'; m.push();")
    pg.wait_for_selector(".errline", state="visible")
    assert not pg.locator(".album").is_visible()                              # the error takes the album's place
    err, bar, vid, tr = box(pg, ".errline"), box(pg, ".pg"), box(pg, ".vidbtn"), box(pg, ".transport")
    assert err["y"] + err["height"] <= bar["y"]
    assert vid["y"] >= tr["y"] and vid["y"] + vid["height"] <= tr["y"] + tr["height"] and vid["height"] >= 64      # SHOW VIDEO sits in the transport row
    mock(pg, "m.state.youtube.error = ''; m.push();")
    pg.wait_for_selector(".errline", state="hidden")
    assert pg.locator(".album").is_visible()
    shot(pg, "now-youtube-en")


def test_empty_now_offers_choose_a_source(open_now):
    pg = open_now("")
    set_track(pg, "", "", "", playing=False)                                   # nothing queued: NOTHING PLAYING
    pg.wait_for_function("document.querySelector('.now .title').textContent === 'NOTHING PLAYING'")
    assert not pg.locator(".pg").is_visible() or pg.locator(".pg").evaluate("e => getComputedStyle(e).visibility") == "hidden"
    for sel in ("[aria-label='previous']", "[aria-label='play/pause']", "[aria-label='next']", ".qbtn"):
        assert pg.locator(sel).evaluate("e => getComputedStyle(e).visibility") == "hidden"
    assert pg.locator("[aria-label='volume up']").is_visible() and pg.locator(".mutebtn").is_visible()
    assert box(pg, ".choose")["height"] >= 64
    shot(pg, "now-empty-en")
    pg.click(".choose")
    pg.wait_for_selector(".srow")
    assert pg.locator("[data-tab=src]").evaluate("e => e.classList.contains('active')")


def test_shuffle_repeat_state_shows_for_nas(open_now):
    pg = open_now("")
    mock(pg, "m.state.now.source = 'nas'; m.state.now.title = 'T'; m.state.now.duration = 100; m.queue.nas.random = true; m.queue.nas.repeat = 'all'; m.pushQueue('nas'); m.push();")
    pg.wait_for_function("document.querySelector('.modes').textContent.includes('SHUFFLE')")
    assert "REPEAT ALL" in pg.locator(".modes").inner_text()
    mock(pg, "m.queue.nas.random = false; m.queue.nas.repeat = 'off'; m.pushQueue('nas'); m.push();")
    pg.wait_for_function("document.querySelector('.modes').textContent === ''")


def test_swedish_fits(open_now):
    pg = open_now("")
    set_track(pg, "", "", "", playing=False)
    mock(pg, "m.settings.values.display.language = 'sv'; m.pushSettings();")
    pg.wait_for_timeout(500)
    assert pg.locator(".choose").inner_text() == "VÄLJ KÄLLA" and pg.locator(".mutebtn").inner_text() == "TYST"
    shot(pg, "now-empty-sv")
    set_track(pg, "EN LÅNG TITEL SOM SKROLLAR", "KONSTNÄR", "ALBUM", source="spotify")
    mock(pg, "m.state.youtube.error = ''; m.push();")
    for b in pg.locator(".transport .btn").all():
        bb = b.bounding_box()
        assert bb is None or (bb["height"] >= 64 and bb["x"] + bb["width"] <= 960)
    shot(pg, "now-playing-sv")


def test_focus_items_follow_the_visible_buttons(open_now):
    pg = open_now()
    set_track(pg, "SONG")
    names = lambda: pg.evaluate("[...document.querySelectorAll('.now .btn')].filter(b => b.offsetParent && getComputedStyle(b).visibility !== 'hidden').map(b => b.getAttribute('aria-label') || b.textContent)")
    assert names()[:3] == ["previous", "play/pause", "next"] and names()[3].startswith("QUEUE")
    set_track(pg, "", "", "", playing=False)
    assert "previous" not in names() and "CHOOSE A SOURCE" in names()


def test_one_mute_indicator_on_now(open_now):
    """UX2-21: on NOW muting shows the [X] MUTE button and MUTE in the level bar, not a third chip in the top bar."""
    for lang, word in (("en", "MUTE"), ("sv", "TYST")):
        pg = open_now()
        if lang == "sv":
            mock(pg, "m.settings.values.display.language = 'sv'; m.pushSettings();")
            pg.wait_for_timeout(500)
        pg.click(".mutebtn")
        pg.wait_for_function("window.amberMock.state.volume.muted === true")
        pg.wait_for_timeout(300)
        assert pg.locator(".mutebtn").inner_text() == f"[X] {word}" and pg.locator(".volbox span").inner_text() == word
        assert pg.locator("#st-mute").is_hidden()
        pg.click("[data-tab=src]")                                         # elsewhere the chip is the only cue, so it shows
        pg.wait_for_function("!document.getElementById('st-mute').hidden")
        pg.click("[data-tab=now]")
        pg.wait_for_function("document.getElementById('st-mute').hidden")


def test_control_band_is_evenly_spaced_and_fits(open_now):
    for lang in ("en", "sv"):
        pg = open_now()
        if lang == "sv":
            mock(pg, "m.settings.values.display.language = 'sv'; m.pushSettings();")
            pg.wait_for_timeout(500)
        for muted in (False, True):
            mock(pg, f"m.state.volume.muted = {str(muted).lower()}; m.push();")
            pg.wait_for_timeout(300)
            bs = sorted((b.bounding_box() for b in pg.locator(".transport .btn, .transport .volbox").all() if b.bounding_box()), key=lambda b: b["x"])
            assert len(bs) == 9 and all(b["height"] >= 64 and b["width"] >= 64 for b in bs)
            gaps = [round(b["x"] - (a["x"] + a["width"]), 1) for a, b in zip(bs, bs[1:])]
            assert all(abs(g - 8) <= 1 for g in gaps), (lang, muted, gaps)        # one band: no wide gap anywhere
            assert bs[0]["x"] >= 24 and bs[-1]["x"] + bs[-1]["width"] <= 944
            assert pg.locator(".transport .mutebtn").evaluate("e => e.scrollWidth <= e.clientWidth")
            shot(pg, f"now-band-{lang}-{'muted' if muted else 'on'}")


def test_metadata_line_is_not_clipped(open_now):
    for lang in ("en", "sv"):
        pg = open_now()
        if lang == "sv":
            mock(pg, "m.settings.values.display.language = 'sv'; m.pushSettings();")
            pg.wait_for_timeout(500)
        set_track(pg, "BLUE IN GREEN", "MILES DAVIS", "Kind of Blue · Columbia Records · New York · Recorded 1959")
        pg.wait_for_timeout(600)
        alb = pg.locator(".album")
        assert alb.evaluate("e => !e.classList.contains('go') && !e.querySelector('span') && e.scrollHeight <= e.clientHeight + 1")            # wraps, nothing cut (the 3-line cap only bites on a huge tag)
        assert alb.evaluate("e => { const a = e.getBoundingClientRect(), i = e.closest('.info').getBoundingClientRect(); return e.scrollWidth <= e.clientWidth + 1 && a.left >= i.left - 2 && a.right <= i.right + 1 && a.bottom <= i.bottom; }")      # everything is visible, inside the info column
        assert alb.bounding_box()["height"] >= 60                                # it wrapped to two lines
        assert "RECORDED 1959" in alb.inner_text()
        badge = pg.locator(".srcbadge")
        assert badge.inner_text() == "SPOTIFY" and float(badge.evaluate("e => parseFloat(getComputedStyle(e).borderTopWidth)")) >= 2
        box_ = lambda sel: pg.locator(sel).bounding_box()
        assert box_(".album")["y"] + box_(".album")["height"] <= box_(".pg")["y"] and box_(".pg")["height"] == 48
        shot(pg, f"now-meta-{lang}")


def test_very_long_album_stays_within_three_lines(open_now):
    for lang in ("en", "sv"):
        pg = open_now()
        if lang == "sv":
            mock(pg, "m.settings.values.display.language = 'sv'; m.pushSettings();")
            pg.wait_for_timeout(500)
        set_track(pg, "BLUE IN GREEN", "MILES DAVIS", "Kind of Blue · Columbia Records · New York · Recorded 1959 · Remastered 2009 · Legacy Edition · Mono Mix")
        pg.wait_for_timeout(600)
        a, g, t = box(pg, ".album"), box(pg, ".pg"), box(pg, ".transport")
        lh = float(pg.locator(".album").evaluate("e => parseFloat(getComputedStyle(e).lineHeight)"))
        assert a["height"] <= 3 * lh + 2, (a["height"], lh)                  # at most 3 lines, no scrolling
        assert a["y"] + a["height"] <= g["y"] and g["y"] + g["height"] <= t["y"]
        assert pg.locator(".album").evaluate("e => !e.classList.contains('go') && !e.querySelector('span')")
        shot(pg, f"now-album-long-{lang}")
