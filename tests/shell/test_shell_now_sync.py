"""NOW: a track change shows when its sound starts (old track stays until the audio lag has passed), text and cover swap together
(old cover kept until the new one is loaded, or 1.5 s), and the volume swipe highlights the volume box, not the fill inside it."""
import functools
import http.server
import os
import threading
import time
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
SVG = b"<svg xmlns='http://www.w3.org/2000/svg' width='300' height='300'><rect width='300' height='300' fill='#c33'/><circle cx='150' cy='150' r='90' fill='#fff'/></svg>"


@pytest.fixture(scope="module")
def server():
    class H(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a, **k):
            pass

        def do_GET(self):                                       # /slowcover.svg answers after 1.0 s, /deadcover.svg after 4.0 s (a slow CDN)
            if self.path.startswith(("/slowcover", "/deadcover")):
                time.sleep(1.0 if self.path.startswith("/slow") else 4.0)
                try:
                    self.send_response(200); self.send_header("Content-Type", "image/svg+xml"); self.send_header("Content-Length", str(len(SVG))); self.end_headers()
                    self.wfile.write(SVG)
                except OSError:
                    pass
                return
            super().do_GET()

    handler = functools.partial(H, directory=str(SHELL))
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

    def make(query="source=spotify", lang=None):
        pg = browser.new_page(viewport={"width": 960, "height": 544})
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.set_default_timeout(6000)
        pg.goto(f"{server}/index.html?mock=1&{query}")
        pg.wait_for_selector(".now .title")
        pg.wait_for_timeout(700)
        pages.append(pg)
        return pg

    yield make
    for pg in pages:
        assert pg.errors == []
        pg.close()


def title(pg):
    return pg.locator(".now .title").inner_text().strip()


def shot(pg, name):
    d = os.environ.get("AMBER_SHOTS")
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(Path(d) / f"{name}.png"))


def new_track(pg, name, cover=None):
    """What the backend sends when the player has loaded a new track: new text, position 0, playing."""
    pg.evaluate("([t, c]) => { const m = window.amberMock; Object.assign(m.state.now, { title: t, artist: 'NEW ARTIST', album: 'NEW ALBUM', duration: 200, position: 0, playing: true, cover_url: c || m.state.now.cover_url, updated_at: Date.now() / 1000 }); m.push(); }", [name, cover])


def canvas_sig(pg):
    return pg.evaluate("() => { const c = document.querySelector('.now canvas'); const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let h = 0; for (let i = 0; i < d.length; i += 97) h = (h * 31 + d[i]) | 0; return h; }")


def test_track_change_waits_for_the_audio(open_now):
    pg = open_now("source=spotify")
    old = title(pg)
    new_track(pg, "AFTER THE SKIP")
    pg.wait_for_timeout(500)
    assert title(pg) == old                                     # the new track is loaded but nothing is audible yet
    pg.wait_for_timeout(2200)
    assert title(pg) == "AFTER THE SKIP"


def test_skip_via_next_keeps_the_old_track_until_the_sound(open_now):
    pg = open_now("source=spotify")
    old = title(pg)
    pg.click("button[aria-label=next]")
    pg.wait_for_timeout(400)
    assert title(pg) == old
    pg.wait_for_timeout(2500)
    assert title(pg) != old


def test_nas_holds_until_the_player_reports_progress(open_now):
    pg = open_now("source=nas")
    old = title(pg)
    pg.evaluate("() => { const m = window.amberMock; m.state.now.position = 50; m.state.now.playing = false; m.push(); }")
    pg.wait_for_timeout(300)
    assert title(pg) == old and pg.locator(".now .glyph").inner_text() == "[||]"      # a pause or seek is not a track change
    pg.evaluate("() => { const m = window.amberMock; Object.assign(m.state.now, { playing: true, title: 'NAS NEXT', position: 0 }); m.push(); }")
    pg.wait_for_timeout(2500)
    assert title(pg) == old                                     # MPD reported the new song at position 0 but nothing is audible yet (measured: up to 10 s)
    pg.evaluate("() => { const m = window.amberMock; m.state.now.position = 1.0; m.push(); }")
    pg.wait_for_function("() => document.querySelector('.now .title').innerText.trim() === 'NAS NEXT'", timeout=2000)


def test_pausing_during_the_wait_swaps_at_once(open_now):
    pg = open_now("source=nas")
    new_track(pg, "PAUSED NEXT")
    pg.wait_for_timeout(300)
    pg.evaluate("() => { const m = window.amberMock; m.state.now.playing = false; m.push(); }")
    pg.wait_for_function("() => document.querySelector('.now .title').innerText.trim() === 'PAUSED NEXT'", timeout=2000)


def test_text_and_cover_swap_together_when_the_cover_is_slow(open_now):
    pg = open_now("source=spotify")
    old, sig0 = title(pg), canvas_sig(pg)
    new_track(pg, "SLOW COVER TRACK", "/slowcover.svg?a=1")
    pg.wait_for_timeout(700)
    assert title(pg) == old and canvas_sig(pg) == sig0          # lag has passed (0.5 s of 1.2 s is not; cover still loading): all old
    pg.wait_for_function("() => document.querySelector('.now .title').innerText.trim() === 'SLOW COVER TRACK'", timeout=4000)
    pg.wait_for_timeout(100)
    assert canvas_sig(pg) != sig0                               # the cover came with the text, not seconds later


def test_a_cover_that_never_arrives_does_not_hold_the_text_forever(open_now):
    pg = open_now("source=spotify")
    old = title(pg)
    t0 = time.time()
    new_track(pg, "DEAD COVER TRACK", "/deadcover.svg?a=1")
    pg.wait_for_function("() => document.querySelector('.now .title').innerText.trim() === 'DEAD COVER TRACK'", timeout=4000)
    assert old != "DEAD COVER TRACK" and 1.3 < time.time() - t0 < 2.6


def test_volume_swipe_highlights_the_volume_box(open_now):
    pg = open_now("source=spotify")
    b = pg.locator(".volbox").bounding_box()
    pg.mouse.move(b["x"] + b["width"] * 0.3, b["y"] + 30)
    pg.mouse.down()
    pg.mouse.move(b["x"] + b["width"] * 0.7, b["y"] + 30, steps=4)
    st = pg.evaluate("""() => ({ box: document.querySelector('.volbox').classList.contains('pressed'),
        inner: !!document.querySelector('.volbox i.pressed, .volbox span.pressed'),
        border: getComputedStyle(document.querySelector('.volbox')).borderTopColor,
        amber: getComputedStyle(document.documentElement).getPropertyValue('--a').trim() })""")
    shot(pg, "volume-pressed-after-en")
    pg.mouse.up()
    assert st["box"] and not st["inner"], st
    pg.wait_for_timeout(100)
    assert not pg.evaluate("() => document.querySelector('.volbox').classList.contains('pressed')")


def test_no_progress_hold_cap_is_above_the_measured_gap_and_applies(open_now):
    pg = open_now("source=nas")
    assert pg.evaluate("async () => (await import('/js/screens/now.js')).TIMING.maxHoldMs") >= 15000     # measured: sound up to ~15 s after the skip
    pg.evaluate("async () => { (await import('/js/screens/now.js')).TIMING.maxHoldMs = 2500; }")
    old = title(pg)
    new_track(pg, "NO PROGRESS")
    pg.wait_for_timeout(2000)
    assert title(pg) == old
    assert pg.evaluate("() => document.querySelector('.now').classList.contains('loading')")        # a wait longer than 1.5 s says so
    assert "LOADING" in pg.locator(".now .lbl").inner_text()
    pg.wait_for_function("() => document.querySelector('.now .title').innerText.trim() === 'NO PROGRESS'", timeout=2500)
    pg.wait_for_timeout(300)
    assert not pg.evaluate("() => document.querySelector('.now').classList.contains('loading')")


@pytest.mark.parametrize("source", ["usb", "bluetooth", "youtube"])
def test_sources_without_a_position_signal_update_at_once(open_now, source):
    pg = open_now("source=spotify")
    pg.evaluate("(src) => { const m = window.amberMock; Object.assign(m.state.now, { source: src, title: 'FIRST ' + src, position: 0, playing: true }); m.push(); }", source)
    pg.wait_for_timeout(400)
    pg.evaluate("(src) => { const m = window.amberMock; Object.assign(m.state.now, { title: 'SECOND ' + src, position: 0, playing: true }); m.push(); }", source)
    pg.wait_for_function("(t) => document.querySelector('.now .title').innerText.trim() === t", arg="SECOND " + source.upper(), timeout=1200)   # well before any hold (spotify/nas wait >= 1.5 s)
    assert not pg.evaluate("() => document.querySelector('.now').classList.contains('loading')")


# impl-seek (UX2-40): the position counts from the backend's anchor (position at updated_at), also when that anchor is older than a minute
# and an unrelated state push (volume, wifi, ...) arrives: it must not restart the count from the anchor.
def times(pg):
    return pg.locator(".now .times span").all_inner_texts()


def mmss_to_s(s):
    m, sec = s.split(":")
    return int(m) * 60 + int(sec)


def test_old_anchor_keeps_counting_across_unrelated_pushes(open_now):
    pg = open_now("source=spotify")
    pg.evaluate("() => { const m = window.amberMock; Object.assign(m.state.now, { duration: 300, position: 5, playing: true, updated_at: Date.now() / 1000 - 100 }); m.push(); }")
    pg.wait_for_timeout(500)
    first = mmss_to_s(times(pg)[0])
    assert 104 <= first <= 108, first                          # (also true for the old code only if the anchor age is counted)
    for _ in range(3):                                          # unrelated pushes, same anchor
        pg.wait_for_timeout(700)
        pg.evaluate("() => { window.amberMock.push(); }")
    pg.wait_for_timeout(300)
    assert mmss_to_s(times(pg)[0]) >= first + 2


def test_skewed_clock_falls_back_to_the_push_time(open_now):
    pg = open_now("source=spotify")
    pg.evaluate("() => { const m = window.amberMock; Object.assign(m.state.now, { duration: 300, position: 20, playing: true, updated_at: Date.now() / 1000 - 5000 }); m.push(); }")
    pg.wait_for_timeout(1200)
    p = mmss_to_s(times(pg)[0])
    assert 20 <= p <= 23, p                                     # a backend clock far from ours: count from when the push arrived


def test_unknown_duration_old_anchor_keeps_counting(open_now):      # pushed straight into the store: the mock would auto-advance a track of duration 0
    pg = open_now("source=spotify")
    push = "async (fresh) => { const { store } = await import('/js/store.js'); const s = structuredClone(store.state); if (fresh) Object.assign(s.now, { duration: 0, position: 5, playing: true, updated_at: Date.now() / 1000 - 100 }); else Object.assign(s.now, window.__seek); window.__seek = { duration: 0, position: 5, playing: true, updated_at: s.now.updated_at }; store.setState(s); }"
    pg.evaluate(push, True)
    pg.wait_for_timeout(500)
    first = mmss_to_s(times(pg)[0])
    assert 104 <= first <= 108, first
    for _ in range(2):
        pg.wait_for_timeout(700)
        pg.evaluate(push, False)
    pg.wait_for_timeout(300)
    assert mmss_to_s(times(pg)[0]) >= first + 1
