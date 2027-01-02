"""UX2-35 wake animation (shell/js/wake.js): plays at boot and on wake from standby (not from dim / blank), touch / encoder skip it and
are swallowed, reduced motion shows the still logo, the final frame is the logo (same geometry as dither.js)."""
import functools
import http.server
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
ANY_WAKE = "document.body.dataset.wake || ''"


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


def open_page(browser, server, query="mock=1&wake=1", wait="load", **ctx):
    pg = browser.new_context(viewport={"width": 960, "height": 544}, **ctx).new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(8000)
    pg.goto(f"{server}/index.html?{query}", wait_until=wait)
    return pg


def wake_anims(pg):
    return pg.evaluate("document.getAnimations().filter(a => a.effect.target.closest('#wake')).length")


def seek(pg, ms):
    pg.wait_for_function("document.querySelectorAll('#wake .wk-train').length && document.getAnimations().some(a => a.effect.target.closest('#wake'))")
    pg.evaluate("ms => document.getAnimations().filter(a => a.effect.target.closest('#wake')).forEach(a => { a.pause(); a.currentTime = ms; })", ms)


def skip_to_end(pg):
    pg.evaluate("document.getAnimations().filter(a => a.effect.target.closest('#wake') && a.effect.getTiming().duration === 5000).forEach(a => { a.finish(); })")


def standby(pg, on):
    pg.evaluate("on => { const m = window.amberMock; m.state.standby = on; m.state.display.power = on ? 'off' : 'on'; m.push(); }", on)


def test_boot_plays_then_shows_the_ui(browser, server):
    pg = open_page(browser, server)
    pg.wait_for_selector(".now .title", state="attached")
    assert pg.evaluate(ANY_WAKE) == "play" and pg.is_visible("#wake")
    pg.wait_for_function("document.getAnimations().filter(a => a.effect.target.closest('#wake')).length === 6")
    pg.wait_for_function("document.body.dataset.wake === ''", timeout=7000)
    pg.wait_for_selector("#wake", state="hidden")          # after its 200 ms fade
    assert wake_anims(pg) == 0
    assert pg.errors == []


def test_boot_total_time_within_five_seconds(browser, server):
    pg = open_page(browser, server)
    t0 = pg.evaluate("performance.now()")
    pg.wait_for_function("document.body.dataset.wake === ''", timeout=7000)
    assert pg.evaluate("performance.now()") - t0 < 5600


def test_off_without_the_param_in_mock_and_with_wake_0(browser, server):
    for q in ("mock=1", "mock=1&wake=0"):
        pg = open_page(browser, server, q)
        pg.wait_for_selector(".now .title")
        assert pg.evaluate(ANY_WAKE) == "" and pg.is_hidden("#wake")


def test_standby_wake_plays_but_dim_and_blank_wake_do_not(browser, server):
    pg = open_page(browser, server)
    pg.wait_for_function("document.body.dataset.wake === ''", timeout=7000)
    # dim and off (blank) and back on: no animation
    for p in ("dim", "off", "on"):
        pg.evaluate("p => { const m = window.amberMock; m.state.display.power = p; m.push(); }", p)
        pg.wait_for_timeout(150)
        assert pg.evaluate(ANY_WAKE) == "", p
    standby(pg, True)
    pg.wait_for_timeout(150)
    assert pg.evaluate(ANY_WAKE) == ""            # going into standby is not a wake
    standby(pg, False)
    pg.wait_for_function("document.body.dataset.wake === 'play'")
    assert pg.is_visible("#wake") and wake_anims(pg) == 0         # settling: the output may still be waking, the clock has not started
    pg.wait_for_function("document.getAnimations().filter(a => a.effect.target.closest('#wake')).length === 6")
    pg.wait_for_function("document.body.dataset.wake === ''", timeout=7000)


def test_boot_into_standby_shows_no_animation_until_wake(browser, server):
    pg = open_page(browser, server, "mock=1&wake=1")
    pg.wait_for_selector(".now .title", state="attached")
    pg.evaluate("() => { const m = window.amberMock; m.state.standby = true; m.state.display.power = 'off'; m.push(); }")
    pg.wait_for_function("document.body.dataset.wake === ''", timeout=7000)
    standby(pg, False)
    pg.wait_for_function("document.body.dataset.wake === 'play'")


def test_touch_skips_and_is_swallowed(browser, server):
    pg = open_page(browser, server)
    pg.wait_for_selector(".now .title", state="attached")
    pg.evaluate("window.__hits = 0; document.addEventListener('click', () => window.__hits++, true)")
    seek(pg, 1000)
    pg.mouse.click(60, 20)                         # where the SYS / SRC tab would be
    assert pg.evaluate(ANY_WAKE) == "" and pg.is_hidden("#wake")
    assert pg.evaluate("window.__hits") == 0       # neither the click nor its tab press reached the UI
    assert pg.evaluate("document.querySelector('.tab.active').dataset.tab") == "now"
    pg.click('[data-tab=src]')                     # the next touch works normally
    pg.wait_for_function("document.querySelector('.tab.active').dataset.tab === 'src'")


def test_encoder_skips_and_does_not_change_volume(browser, server):
    pg = open_page(browser, server)
    pg.wait_for_selector(".now .title", state="attached")
    before = pg.evaluate("window.amberMock.state.volume.db")
    seek(pg, 1000)
    pg.evaluate("window.amberMock.event('encoder', { delta: 3 })")
    assert pg.evaluate(ANY_WAKE) == ""
    assert pg.evaluate("window.amberMock.state.volume.db") == before and pg.evaluate("window.amberMock.dev.volCalls.length") == 0
    pg.evaluate("window.amberMock.event('encoder', { delta: 1 })")
    pg.wait_for_function("window.amberMock.dev.volCalls.length > 0")


def test_logo_held_until_the_shell_is_ready(browser, server):
    pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
    pg.set_default_timeout(9000)
    pg.route_web_socket("**/ws", lambda ws: None)           # backend never answers: no state, never ready
    pg.goto(f"{server}/index.html?wake=1&wakereveal=300")
    seek(pg, 4900)
    skip_to_end(pg)
    pg.wait_for_function("document.body.dataset.wake === 'hold'")
    pg.wait_for_timeout(500)
    assert pg.is_visible("#wake") and pg.evaluate(ANY_WAKE) == "hold"


def test_reduced_motion_still_logo(browser, server):
    pg = open_page(browser, server, wait="commit", reduced_motion="reduce")
    pg.wait_for_function("document.body.dataset.wake === 'play'")
    assert pg.is_visible("#wake")
    assert wake_anims(pg) == 0
    for sel, want in ((".wk-cab", "matrix(1, 0, 0, 1, -320, 0)"), (".wk-extL", "matrix(0, 0, 0, 1, 0, 0)")):
        assert pg.evaluate("s => getComputedStyle(document.querySelector('#wake ' + s)).transform", sel) == want
    pg.wait_for_function("document.body.dataset.wake === ''", timeout=4000)


def test_display_motion_reduced_still_plays_in_full_but_off_is_a_still_logo(browser, server):
    # user decision 2026-12-31: display.motion 'reduced' (trims UI movement) does not shorten the wake animation; only 'off' and the browser
    # preference give the still logo
    pg, held = real_boot(browser, server, hold_ready=False, query="wake=1", init="window.__m = 'reduced'")
    pg.wait_for_function("window.__amberReady === true")
    pg.evaluate("() => import('/js/store.js').then(m => { const v = m.store.settings.values; v.display.motion = 'reduced'; m.store.setSettings({ schema: m.store.settings.schema, values: v }); })")
    pg.wait_for_function("document.querySelectorAll('#wake .wk-train').length && document.getAnimations().filter(a => a.effect.target.closest('#wake')).length === 6")
    assert wake_clock(pg) is not None
    pg2, held2 = real_boot(browser, server, hold_ready=True, query="wake=1")
    pg2.wait_for_function("window.__amberReady === true")
    pg2.evaluate("() => import('/js/store.js').then(m => { const v = m.store.settings.values; v.display.motion = 'off'; m.store.setSettings({ schema: m.store.settings.schema, values: v }); })")
    for _ in range(50):
        if held2:
            break
        pg2.wait_for_timeout(100)
    held2[0]()
    pg2.wait_for_timeout(500)
    assert pg2.evaluate(ANY_WAKE) == "play" and wake_anims(pg2) == 0       # the still logo
    pg2.wait_for_function("document.body.dataset.wake === ''", timeout=4000)


def box(pg, sel):
    return pg.evaluate("s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; }", sel)


def test_final_frame_matches_the_logo_geometry(browser, server):
    pg = open_page(browser, server)
    seek(pg, 4999)                                 # frozen at the end (still inside the run)
    pg.evaluate("document.getAnimations().forEach(a => a.pause())")
    pg.wait_for_timeout(100)
    rects = pg.evaluate("[...document.querySelectorAll('#wake .wk-train > rect')].map(r => { const b = r.getBoundingClientRect(); return [b.x, b.y, b.width, b.height]; })")
    assert len(rects) == 5
    # viewBox -102 2 480 272 shown at 2x: x = (16 + 50 i + 102) * 2 = 236 + 100 i, y = (116 - 2) * 2 = 228, 44 units = 88 px
    for i, (x, y, w, h) in enumerate(rects):
        assert abs(x - (236 + 100 * i)) <= 1 and abs(y - 228) <= 1 and abs(w - 88) <= 1 and abs(h - 88) <= 1, (i, x, y, w, h)
    # rails are logo width (the extensions have collapsed) and the cab and streaks are gone
    ext = pg.evaluate("['.wk-extL', '.wk-extR'].map(s => document.querySelector('#wake ' + s).getBoundingClientRect().width)")
    assert max(ext) < 3
    assert pg.evaluate("getComputedStyle(document.querySelector('#wake .wk-streak')).opacity") == "0"
    cab = box(pg, "#wake .wk-cab")
    assert cab[0] + cab[2] < 0 or cab[0] > 960
    # same tile geometry as the NOW placeholder in dither.js
    src = (SHELL / "js" / "dither.js").read_text()
    assert "const x = 16 + i * 50" in src and "fillRect(x, 116, 44, 44)" in src


def test_cab_is_tile_height_and_attached_while_arriving(browser, server):
    pg = open_page(browser, server)
    seek(pg, 1000)
    pg.wait_for_timeout(50)
    cab, tile = box(pg, "#wake .wk-cab path"), box(pg, "#wake .wk-train > rect")
    assert abs((cab[1] + cab[3]) - (tile[1] + tile[3])) < 6            # same bottom line as the tiles
    assert cab[0] + cab[2] <= tile[0] + 40                              # the cab is left of (ahead of) the tiles


def test_hold_is_capped_and_a_touch_ends_it(browser, server):
    for end in ("cap", "touch"):
        pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
        pg.set_default_timeout(9000)
        pg.route_web_socket("**/ws", lambda ws: None)            # backend down: never ready
        pg.goto(f"{server}/index.html?wake=1&wakehold=1500&wakereveal=300")
        seek(pg, 4900)
        skip_to_end(pg)
        pg.wait_for_function("document.body.dataset.wake === 'hold'")
        if end == "cap":
            pg.wait_for_function("document.body.dataset.wake === ''", timeout=4000)    # dropped after the cap (1.5 s here, 10 s default)
        else:
            pg.mouse.click(60, 20)
            assert pg.evaluate(ANY_WAKE) == ""
        pg.wait_for_selector("#wake", state="hidden")


# ---- boot timing on the real kiosk: the window is invisible (sway opacity 0) until `shell.ready` is answered ----
def real_boot(browser, server, hold_ready, query="wake=1", init=None):
    """A fake backend: state + settings on connect, every command answered except `shell.ready`, which is answered when the test calls reply()."""
    import json
    from amber import settings
    snap = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "pi_boot_snapshot.json").read_text())
    snap["display"] = {"power": "on"}
    payload = {"schema": settings.load_schema(), "values": settings.load_defaults()}
    held = []

    def on_ws(ws):
        ws.send(json.dumps({"type": "state", "data": snap}))
        ws.send(json.dumps({"type": "settings", "data": payload}))

        def msg(m):
            d = json.loads(m)
            r = {"type": "reply", "id": d["id"], "ok": True, "result": None}
            if d.get("cmd") == "shell.ready" and hold_ready:
                held.append(lambda: ws.send(json.dumps(r)))
            else:
                ws.send(json.dumps(r))
        ws.on_message(msg)
    pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
    pg.set_default_timeout(9000)
    if init:
        pg.add_init_script(init)
    pg.route_web_socket("**/ws", on_ws)
    pg.goto(f"{server}/index.html?{query}")
    return pg, held


def wake_clock(pg):
    return pg.evaluate("(() => { const a = document.getAnimations().filter(a => a.effect.target.closest('#wake') && a.effect.getTiming().duration === 5000); return a.length ? a[0].currentTime : null; })()")


def test_boot_clock_starts_only_after_shell_ready_is_answered(browser, server):
    """Regression: the run used to start at module load, the window was still invisible, and the user saw the last 0.5 s of it."""
    pg, held = real_boot(browser, server, hold_ready=True)
    pg.wait_for_function("window.__amberReady === true")
    pg.wait_for_function("document.body.dataset.wake === 'play'")
    pg.wait_for_timeout(1500)                       # the window would be invisible all this time
    assert held and wake_clock(pg) is None          # nothing has started: no clock, the overlay is black with the logo hidden
    assert pg.evaluate("document.querySelector('#wake').classList.contains('pre')")
    held[0]()                                       # sway revealed the window
    pg.wait_for_function("document.getAnimations().some(a => a.effect.target.closest('#wake'))")
    assert wake_clock(pg) < 1000                    # it starts from the beginning, in full
    pg.wait_for_function("document.body.dataset.wake === ''", timeout=8000)


def test_standby_wake_begins_even_if_the_page_is_hidden_and_rAF_stalls(browser, server):
    """Regression (real kiosk, DPMS off): the visibility / rAF gates never fired after a standby wake, so nothing played. The Web
    Animations clock is frame driven by itself, so the run must start after the settle whatever visibilityState / rAF say."""
    pg = open_page(browser, server, "mock=1&wake=1&wakesettle=600")
    pg.wait_for_function("document.body.dataset.wake === ''", timeout=8000)
    pg.evaluate("""() => { Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
                           window.requestAnimationFrame = () => 0; }""")
    standby(pg, True)
    pg.wait_for_timeout(150)
    standby(pg, False)
    pg.wait_for_function("document.body.dataset.wake === 'play'")
    pg.wait_for_function("document.getAnimations().filter(a => a.effect.target.closest('#wake')).length === 6", timeout=3000)
    assert wake_clock(pg) is not None and wake_clock(pg) < 1500


def test_boot_covered_from_the_first_paint(browser, server):
    """Regression: a reload with the window already visible showed the static tab bar / empty UI until main.js ran. #wake is opaque in the
    HTML itself and covers everything while the module graph loads."""
    pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
    gate = threading_event()
    pg.route("**/js/main.js", lambda route: (gate.wait(5), route.continue_()))
    pg.goto(f"{server}/index.html?wake=1", wait_until="commit")
    pg.wait_for_selector("#tabs", state="attached")
    covered = pg.evaluate("""() => { const w = document.getElementById('wake'), cs = getComputedStyle(w), r = w.getBoundingClientRect();
      return [!w.hidden && cs.display !== 'none', cs.backgroundColor, r.width, r.height, document.elementFromPoint(60, 20) === w]; }""")
    gate.set()
    assert covered == [True, "rgb(0, 0, 0)", 960, 544, True], covered
    pg.wait_for_function("document.body.dataset.wake === 'play'")


def threading_event():
    import threading
    return threading.Event()


def test_no_overlay_in_the_html_when_the_wake_is_off(browser, server):
    for q in ("mock=1", "wake=0", "mock=1&wake=0"):
        pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
        pg.goto(f"{server}/index.html?{q}", wait_until="domcontentloaded")
        assert pg.evaluate("getComputedStyle(document.getElementById('wake')).display") == "none", q


def test_the_kiosk_reports_what_it_saw_to_the_journal(browser, server):
    import json as _json
    seen = []
    pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
    pg.route("**/api/log", lambda route: (seen.append(_json.loads(route.request.post_data)), route.fulfill(status=204)))
    pg.route_web_socket("**/ws", lambda ws: None)
    pg.goto(f"{server}/index.html?wake=1&wakereveal=200")
    pg.wait_for_function("document.body.dataset.wake === 'play'")
    pg.wait_for_timeout(600)
    kinds = [(d["kind"], d["what"]) for d in seen]
    assert ("wake", "play") in kinds and ("wake", "begin") in kinds, kinds


def test_overlay_is_hidden_even_if_the_fade_out_never_gets_frames(browser, server):
    pg = open_page(browser, server)
    seek(pg, 1000)
    pg.evaluate("document.getElementById('wake').animate = () => ({})")        # the fade-out animation never finishes (frames stalled)
    skip_to_end(pg)
    pg.wait_for_function("document.body.dataset.wake === ''", timeout=3000)
    pg.wait_for_selector("#wake", state="hidden", timeout=1500)


def test_taps_during_the_settle_never_cancel_the_wake(browser, server):
    """Regression (real Pi 13:55): play (delay 3500) and then nothing: the user tapped again on the black panel, which skipped the pending run."""
    pg = open_page(browser, server, "mock=1&wake=1&wakesettle=1200")
    pg.wait_for_function("document.body.dataset.wake === ''", timeout=8000)
    standby(pg, True)
    pg.wait_for_timeout(150)
    standby(pg, False)
    pg.wait_for_function("document.body.dataset.wake === 'play'")
    pg.evaluate("window.__hits = 0; document.addEventListener('click', () => window.__hits++, true)")
    pg.mouse.click(60, 20)                                 # touch, key and wheel during the settle
    pg.keyboard.press("Enter")
    pg.mouse.wheel(0, 100)
    pg.evaluate("window.amberMock.event('encoder', { delta: 2 }); window.amberMock.event('encoder_push', {})")
    assert pg.evaluate(ANY_WAKE) == "play" and pg.evaluate("window.__hits") == 0 and pg.is_visible("#wake")
    assert pg.evaluate("window.amberMock.dev.volCalls.length") == 0            # and none of it reached the UI
    pg.wait_for_function("document.getAnimations().filter(a => a.effect.target.closest('#wake')).length === 6", timeout=4000)   # the run began
    pg.wait_for_function("document.body.dataset.wake === ''", timeout=8000)


def test_no_encoder_cursor_or_pressed_box_after_boot_and_after_a_standby_wake(browser, server):
    pg = open_page(browser, server, "mock=1&wake=0")
    pg.wait_for_selector(".now .title")
    pg.click("[data-tab=src]")
    pg.wait_for_selector("#view .srow")
    pg.evaluate("window.amberMock.event('encoder_push', {})")               # a push on a list screen shows the cursor (NAV)
    pg.wait_for_selector("#view .focus")
    pg.evaluate("document.querySelector('#view .srow .row').classList.add('pressed')")          # a touch whose pointerup never came
    standby(pg, True)
    pg.wait_for_timeout(150)
    assert pg.evaluate("document.querySelectorAll('#view .focus, #view .pressed').length") == 0
    pg.wait_for_timeout(300)                                                # (two pushes closer than 250 ms are a double push = BACK)
    pg.evaluate("window.amberMock.event('encoder_push', {})")
    pg.wait_for_selector("#view .focus", state="attached")               # (the screen is hidden while off)
    standby(pg, False)
    pg.wait_for_timeout(300)
    assert pg.evaluate("document.querySelectorAll('#view .focus, #view .pressed, .tab.focus').length") == 0
    pg.evaluate("window.amberMock.event('encoder', { delta: 1 })")          # VOL mode: a turn is volume, and still no outline
    pg.wait_for_timeout(200)
    assert pg.evaluate("document.querySelectorAll('#view .focus').length") == 0
