"""Error and empty states in mock mode (S5): Spotify account banners (browse, queue, SRC settings), engine offline / not paired hints, DSP OFFLINE,
network down (retry row, covers fall back to the placeholder), the Spotify engine row in SRC / SPOTIFY SETTINGS and the dismissable expiry warning."""
import functools
import re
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
    ctx = browser.new_context(viewport={"width": 960, "height": 544})
    pg = ctx.new_page()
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
    pg.context.close()


def mock(pg, js):
    """Change the fake backend's state (`s` = state) and push it."""
    pg.evaluate(f"() => {{ const m = window.amberMock, s = m.state; {js}; m.push(); }}")


def go_tab(pg, tab, wait=".row"):
    pg.click(f"[data-tab={tab}]")
    pg.wait_for_timeout(350)                                               # the tab wipe clips hit-testing while it runs


def open_browse(pg):
    go_tab(pg, "src")
    pg.get_by_text("SPOTIFY").first.click()
    pg.wait_for_selector(".brow")
    pg.wait_for_timeout(350)


# ------------------------------------------------------------------ Spotify account
@pytest.mark.parametrize("auth,text", [("reauth", "NEW SPOTIFY PERMISSION NEEDED"), ("refresh_failed", "SPOTIFY TOKEN REFRESH FAILED")])
def test_browse_banner_with_sign_in_button(page, auth, text):
    mock(page, f"s.spotify.auth = '{auth}'")
    open_browse(page)
    banner = page.locator(".abanner")
    assert banner.inner_text().startswith(text) and banner.get_attribute("data-auth") == auth
    btn = page.locator(".abtn")
    assert btn.inner_text() == "SIGN IN" and btn.evaluate("b => [b.offsetWidth, b.offsetHeight]") == [160, 64]
    assert page.locator(".brow").count() > 3                               # the library still loads below the banner
    btn.click()
    page.wait_for_selector(".abanner", state="detached")                  # mock sign-in: auth is ok again, the banner goes
    assert page.evaluate("window.amberMock.dev.logins") == 1 and page.errors == []


def test_browse_signed_out_after_expiry_says_so(page):
    mock(page, "s.spotify = { ...s.spotify, signed_in: false, auth: 'expired', display_name: null }")
    open_browse_signed_out = lambda: (go_tab(page, "src"), page.get_by_text("SPOTIFY").first.click(), page.wait_for_selector(".signin"))
    open_browse_signed_out()
    assert "SPOTIFY SESSION EXPIRED" in page.inner_text(".blist") and page.locator(".signin").evaluate("b => b.offsetHeight") >= 64
    assert page.locator(".abanner").count() == 0                           # the big SIGN IN screen is enough
    page.click(".signin")
    page.wait_for_selector(".brow")
    assert page.errors == []


def test_queue_banner_when_the_account_needs_attention(browser, server):
    pg = open_page(browser, server, "mock=1&source=spotify&signed=0")
    pg.click(".qbtn")
    pg.wait_for_selector(".qcur")
    pg.wait_for_timeout(350)
    banner = pg.locator(".abanner")
    assert banner.inner_text().startswith("NOT SIGNED IN TO SPOTIFY") and pg.locator(".abtn").evaluate("b => b.offsetHeight") >= 64
    assert pg.locator(".qrow").count() == 11                               # the Soloist queue is still listed
    pg.click(".abtn")
    pg.wait_for_selector(".abanner", state="detached")
    assert pg.errors == []
    pg.context.close()


def test_src_spotify_settings_show_account_and_engine(page):
    go_tab(page, "src")
    page.click(".srow:has-text('SPOTIFY') .edit")
    assert "SRC > SPOTIFY > SETTINGS" in page.inner_text(".subhead")
    page.wait_for_selector("[data-row=engine]")
    eng = page.locator("[data-row=engine]").inner_text()
    assert eng.startswith("SPOTIFY ENGINE") and "0.9.0 (20261101)" in eng and "63 DAYS LEFT" in eng
    chk = page.locator("[data-row=check]").inner_text()
    assert chk.startswith("LAST UPDATE CHECK") and "1 DAY AGO" in chk and chk.endswith("OK")
    assert "CONNECTED" in page.locator("[data-row=link]").inner_text()
    assert "MOCK USER" in page.locator("[data-row=account]").inner_text() and page.locator("[data-row=account] button").inner_text() == "SIGN OUT"
    mock(page, "s.spotify.engine = { ...s.spotify.engine, days_left: 9, warn: 'expiring', check_ok: false }; s.spotify.auth = 'refresh_failed'")
    assert "9 DAYS LEFT" in page.locator("[data-row=engine]").inner_text() and page.locator("[data-row=check]").inner_text().endswith("FAILED")
    assert page.locator("[data-row=account] button").inner_text() == "SIGN IN AGAIN"
    assert "TOKEN REFRESH FAILED" in page.locator("[data-row=account]").inner_text()
    mock(page, "s.services.spotify = false")
    assert "OFFLINE" in page.locator("[data-row=link]").inner_text()
    page.click("text=< BACK")
    page.wait_for_selector(".srow")
    assert page.errors == []


# ------------------------------------------------------------------ engine offline / not paired
def test_now_and_src_hints(page):
    mock(page, "s.now = { ...s.now, source: 'spotify', title: '', artist: '', album: '', playing: false, cover_url: null }")
    page.wait_for_timeout(300)
    assert "CAST TO AMBER FROM THE SPOTIFY APP" in page.inner_text("#view")
    mock(page, "s.services.spotify = false")
    page.wait_for_function("document.querySelector('.artist').textContent === 'SPOTIFY ENGINE NOT RUNNING'")
    go_tab(page, "src")
    assert "ENGINE" not in page.locator(".src .row", has_text="SPOTIFY").inner_text()    # SRC shows no engine-connection status
    mock(page, "s.services.spotify = true; s.services.spotify_paired = false")
    expect = "PAIR: CHOOSE 'AMBER' IN A SPOTIFY APP ONCE"
    page.wait_for_function("t => document.querySelectorAll('.src .srow')[1].querySelector('.row').textContent.includes(t)", arg=expect)
    go_tab(page, "now")
    page.wait_for_function("t => document.querySelector('.artist').textContent === t", arg=expect)
    mock(page, "s.services.spotify_paired = null; s.services.spotify_connecting = true")       # boot race: recovering, not unpaired
    page.wait_for_function("document.querySelector('.artist').textContent === 'SPOTIFY CONNECTING...'")
    mock(page, "s.services.spotify_paired = true; s.services.spotify_connecting = false")
    page.wait_for_function("document.querySelector('.artist').textContent.startsWith('CAST TO')")
    assert page.errors == []


def test_dsp_offline_in_the_header(page):
    assert page.locator("#st-dsp").is_hidden() and "WIFI" in page.inner_text("#st-out")
    mock(page, "s.services.camilladsp = false")
    page.wait_for_selector("#st-dsp:not([hidden])")
    assert page.inner_text("#st-dsp") == "DSP OFFLINE" and page.locator("#st-out").is_visible()          # network/BT/play stay true; only the volume was a guess
    mock(page, "s.services.camilladsp = true")
    page.wait_for_selector("#st-dsp", state="hidden")
    assert page.locator("#st-out").is_visible()


# ------------------------------------------------------------------ network down
def test_browse_network_down_shows_a_retry_row(page):
    page.evaluate("window.amberMock.dev.fail = 'Spotify API unreachable: ClientConnectorError'")
    go_tab(page, "src")
    page.get_by_text("SPOTIFY").first.click()
    page.wait_for_selector(".neterr .retry")
    assert "NETWORK DOWN" in page.inner_text(".blist") and "COULD NOT LOAD" not in page.inner_text(".blist")
    assert page.locator(".neterr .retry").evaluate("e => e.offsetHeight") == 64          # impl-states: a real 64 px button
    page.click(".neterr .retry")
    page.wait_for_selector(".brow.br-b")
    assert page.errors == []


def test_covers_fall_back_to_the_placeholder_when_offline_without_console_errors(browser, server):
    pg = open_page(browser, server)
    requested = []
    pg.on("request", lambda r: requested.append(r.url) if "scdn.co" in r.url else None)
    pg.context.set_offline(True)
    assert pg.evaluate("navigator.onLine") is False
    result = pg.evaluate("""async () => {
      const { ditherCover } = await import('/js/dither.js');
      const c = await ditherCover('https://i.scdn.co/image/abc', 56);
      const px = c.getContext('2d').getImageData(0, 0, 56, 56).data;
      return { placeholder: c.isPlaceholder, painted: px.some(v => v) };
    }""")
    assert result == {"placeholder": True, "painted": True}
    mock(pg, "s.now.cover_url = 'https://i.scdn.co/image/def'")             # NOW: same, through showCover
    pg.wait_for_timeout(700)
    assert pg.evaluate("document.querySelector('.cover canvas').getContext('2d').getImageData(0, 0, 276, 276).data.some(v => v)")
    assert requested == [] and pg.errors == []                             # no request was even attempted
    pg.context.set_offline(False)
    pg.context.close()


def test_a_failing_cover_request_ends_in_the_placeholder_not_an_exception(browser, server):
    pg = open_page(browser, server)
    pg.route("https://i.scdn.co/**", lambda route: route.abort())
    out = pg.evaluate("""async () => {
      const { ditherCover } = await import('/js/dither.js');
      const c = await ditherCover('https://i.scdn.co/image/abc', 56);
      const bad = await ditherCover('https://', 56);                       // malformed url
      return [c.isPlaceholder, bad.isPlaceholder];
    }""")
    assert out == [True, True]
    assert [e for e in pg.errors if "Failed to load resource" not in e] == []          # the browser's own network log line is not ours
    pg.context.close()


def test_backend_reported_offline_skips_cover_requests(browser, server):
    pg = open_page(browser, server)
    mock(pg, "s.spotify.online = false")
    ph = pg.evaluate("async () => (await (await import('/js/dither.js')).ditherCover('https://i.scdn.co/image/abc', 56)).isPlaceholder")
    assert ph is True
    mock(pg, "s.spotify.online = true")
    pg.route("https://i.scdn.co/**", lambda route: route.abort())
    ph = pg.evaluate("async () => (await (await import('/js/dither.js')).ditherCover('https://i.scdn.co/image/abc', 56)).isPlaceholder")
    assert ph is True                                                      # online but the load fails: placeholder too
    pg.context.close()


# ------------------------------------------------------------------ engine expiry chip in the top bar
def test_expiry_shows_as_a_top_bar_chip_while_the_condition_holds(page):
    assert page.locator("#st-engine").is_hidden()
    mock(page, "s.spotify.engine = { ...s.spotify.engine, days_left: 9, warn: 'expiring' }")
    page.wait_for_selector("#st-engine:not([hidden])")
    assert page.inner_text("#st-engine") == "ENGINE 9D"
    mock(page, "s.spotify.engine = { ...s.spotify.engine, days_left: -1, warn: 'expiring' }")
    page.wait_for_function("document.getElementById('st-engine').textContent === 'ENGINE EXPIRED'")
    mock(page, "s.spotify.engine = { ...s.spotify.engine, days_left: 80, warn: null }")
    page.wait_for_selector("#st-engine", state="hidden")
    assert page.locator("#toast").count() == 0 and page.errors == []


def test_failed_update_check_chip_and_a_fixed_engine_clears_it(page):
    mock(page, "s.spotify.engine = { ...s.spotify.engine, check_ok: false, warn: 'check_failed' }")
    page.wait_for_selector("#st-engine:not([hidden])")
    assert page.inner_text("#st-engine") == "ENGINE CHECK FAILED"
    mock(page, "s.spotify.engine = { ...s.spotify.engine, check_ok: true, warn: null }")
    page.wait_for_selector("#st-engine", state="hidden")


def test_no_chip_when_the_engine_is_healthy_or_disabled(page):
    page.wait_for_timeout(500)
    assert page.locator("#st-engine").is_hidden()
    mock(page, "s.spotify.engine = { ...s.spotify.engine, enabled: false, days_left: 2, warn: 'expiring' }")
    page.wait_for_timeout(400)
    assert page.locator("#st-engine").is_hidden()


# ------------------------------------------------------------------ inline errors, no toasts
def test_stream_stalled_is_inline_on_now_under_the_title(page):
    assert page.locator(".errline").is_hidden()
    mock(page, "s.youtube = { ...(s.youtube || {}), error: 'STREAM STALLED' }")
    page.wait_for_selector(".now .errline:not([hidden])")
    assert page.inner_text(".errline") == "STREAM STALLED"
    t, e = page.locator(".title").bounding_box(), page.locator(".errline").bounding_box()
    assert e["y"] >= t["y"] + t["height"] and page.locator("#note").is_hidden()
    mock(page, "s.youtube = { ...s.youtube, error: null }")
    page.wait_for_selector(".errline", state="hidden")


def test_a_notice_event_goes_to_the_top_bar_and_no_toast_element_exists(page):
    page.evaluate("window.amberMock.event('notice', { text: 'NO PHONE CONNECTED' })")
    page.wait_for_selector("#note:not([hidden])")
    assert page.inner_text("#note") == "NO PHONE CONNECTED"
    assert page.evaluate("() => { const e = document.getElementById('status'); return e.scrollWidth <= e.clientWidth; }")
    page.evaluate("window.amberMock.event('toast', { text: 'OLD' })")             # the old event name is gone: ignored
    page.wait_for_timeout(200)
    assert page.inner_text("#note") == "NO PHONE CONNECTED" and page.locator("#toast").count() == 0
    page.wait_for_timeout(4500)                                                    # no timer: an error state stays until the next action
    assert page.inner_text("#note") == "NO PHONE CONNECTED"
    page.click(".now .title")                                                      # the next user action clears it
    page.wait_for_selector("#note", state="hidden", timeout=2000)
    assert page.locator("#st-out").is_visible()


def test_no_toast_element_is_ever_created(page):
    page.evaluate("""() => { window.__t = []; new MutationObserver(ms => ms.forEach(m => m.addedNodes.forEach(n => {
      if (n.nodeType === 1 && ((n.id || '') + ' ' + (n.className || '')).toLowerCase().includes('toast')) window.__t.push(n.outerHTML); }))).observe(document.body, { childList: true, subtree: true }); }""")
    page.click("[data-tab=src]")
    page.get_by_text("NAS").first.click()                                     # NAS NOT CONFIGURED: a note
    page.evaluate("window.amberMock.event('notice', { text: 'X' })")
    page.wait_for_timeout(300)
    assert page.evaluate("window.__t") == [] and page.locator("[id*=toast],[class*=toast]").count() == 0


# ------------------------------------------------------------------ top bar: network, Bluetooth device, play/pause
def bar(page):
    return page.evaluate("() => ({ net: document.getElementById('st-net').textContent, bt: document.getElementById('st-bt').hidden ? null : document.getElementById('st-bt').textContent,"
                         " play: document.getElementById('st-play').hidden ? null : document.getElementById('st-play').textContent })")


def test_top_bar_wifi_with_signal_and_play_pause(page):
    page.wait_for_function("document.getElementById('st-net').textContent.startsWith('WIFI ')")
    b = bar(page)
    assert re.fullmatch(r"WIFI \d+%", b["net"]) and b["bt"] is None and b["play"] in ("[>]", "[||]")
    assert page.locator("#st-label").count() == 0 and page.locator("#st-vol").is_hidden()      # no output label, no dB in the top bar (the volume readout is hidden unless the volume is changing)
    mock(page, "s.now.playing = true")
    page.wait_for_function("document.getElementById('st-play').textContent === '[>]'")
    mock(page, "s.now.playing = false")
    page.wait_for_function("document.getElementById('st-play').textContent === '[||]'")
    mock(page, "s.now.source = null")
    page.wait_for_selector("#st-play", state="hidden")


def test_top_bar_network_states(page):
    mock(page, "s.network.ethernet.connected = true")
    page.wait_for_function("document.getElementById('st-net').textContent === 'ETH'")
    mock(page, "s.network.ethernet.connected = false; s.network.wifi.state = 'disconnected'")
    page.wait_for_function("document.getElementById('st-net').textContent === 'OFFLINE'")
    mock(page, "s.network.wifi.state = 'connected'; s.network.wifi.signal = 64")
    page.wait_for_function("document.getElementById('st-net').textContent === 'WIFI 64%'")


def test_top_bar_bluetooth_device_and_ellipsis(page):
    mock(page, "s.bluetooth.devices = [{ addr: 'AA', name: 'Pixel 7', connected: true }]")
    page.wait_for_function("document.getElementById('st-bt').textContent === 'BT PIXEL 7'")
    mock(page, "s.bluetooth.devices = [{ addr: 'AA', name: 'A Really Long Bluetooth Speaker Name Of Mikael', connected: true }]; s.now.playing = true; s.dsp.clipped = true")
    page.wait_for_selector("#st-clip:not([hidden])")
    assert page.evaluate("() => { const e = document.getElementById('st-bt'); return e.scrollWidth > e.clientWidth; }")      # it gave way
    assert page.evaluate("() => { const e = document.getElementById('status'); return e.scrollWidth <= e.clientWidth; }")
    assert page.inner_text("#st-play") == "[>]" and page.inner_text("#st-net") != ""
    mock(page, "s.bluetooth.devices = [{ addr: 'AA', name: 'Pixel 7', connected: false }]")
    page.wait_for_selector("#st-bt", state="hidden")


def test_volume_shows_in_the_top_bar_only_while_it_changes_and_makes_no_overlay(page):
    assert page.locator("#st-vol").is_hidden() and page.locator("#vol").count() == 0
    page.evaluate("window.amberMock.event('volume', {})")
    page.wait_for_selector("#st-vol:not([hidden])")
    assert re.fullmatch(r"VOL -?[\d.]+ dB", page.inner_text("#st-vol"))
    assert page.locator("#vol, .toast, #toast").count() == 0
    app = page.locator("#app").bounding_box()
    box = page.locator("#st-vol").bounding_box()
    assert box["y"] + box["height"] <= 80 and box["x"] + box["width"] <= app["x"] + app["width"]         # inside the top bar
    import os
    d = os.environ.get("AMBER_SHOTS")
    if d:
        os.makedirs(d, exist_ok=True)
        page.screenshot(path=os.path.join(d, "vol-topbar.png"))
    mock(page, "s.volume.muted = true")
    page.wait_for_function("document.getElementById('st-vol').textContent === 'MUTE'")
    assert page.locator("#st-mute").is_hidden()


def test_volume_readout_updates_in_place_extends_and_reverts(page):
    page.evaluate("window.__hid = 0; new MutationObserver(() => { if (document.getElementById('st-vol').hidden) window.__hid++; }).observe(document.getElementById('st-vol'), { attributes: true, attributeFilter: ['hidden'] })")
    page.evaluate("window.amberMock.event('volume', {})")
    page.wait_for_selector("#st-vol:not([hidden])")
    for i in range(6):                                                       # repeated changes every 400 ms: 2.4 s > 1.5 s
        mock(page, f"s.volume.db = {-40 + i}")
        page.evaluate("window.amberMock.event('volume', {})")
        page.wait_for_timeout(300)
        assert page.is_visible("#st-vol")
    assert page.inner_text("#st-vol") == "VOL -35 dB"
    assert page.evaluate("window.__hid") == 0                                # never hidden in between: no flicker
    page.wait_for_selector("#st-vol", state="hidden", timeout=6000)          # reverts about 1.5 s after the last change
    assert page.is_visible("#st-net") or page.is_visible("#st-out")


def test_top_bar_fits_960x544_with_a_32_char_device_name(page):
    mock(page, "s.bluetooth.devices = [{ addr: 'AA', name: 'ABCDEFGHIJKLMNOPQRSTUVWXYZ012345', connected: true }]; s.now.playing = true; s.network.ethernet.connected = false; s.network.wifi.state = 'connected'; s.network.wifi.signal = 72")
    page.wait_for_function("document.getElementById('st-bt').textContent.startsWith('BT ABCDEF')")
    app = page.locator("#app").bounding_box()
    assert (app["width"], app["height"]) == (960, 544)
    assert page.evaluate("() => { const e = document.getElementById('st-bt'); return e.scrollWidth > e.clientWidth; }")      # truncated with an ellipsis
    assert page.inner_text("#st-net") == "WIFI 72%" and page.inner_text("#st-play") == "[>]"
    out, kbd, st = page.locator("#st-out").bounding_box(), page.locator("#kbd").bounding_box(), page.locator("#status").bounding_box()
    edge = kbd["x"] if kbd else 960                                   # KBD shows only with a text field (UX2-29)
    assert out["x"] + out["width"] <= edge and out["x"] + out["width"] <= st["x"] + st["width"] + 0.5
    mock(page, "s.network.wifi.state = 'disconnected'; s.now.playing = false")
    page.wait_for_function("document.getElementById('st-net').textContent === 'OFFLINE' && document.getElementById('st-play').textContent === '[||]'")


def test_top_bar_play_indicator_follows_playing_and_a_loaded_track(page):
    """[>] when playing (even a phone that sends no title), [||] only paused with a track, hidden otherwise (Spotify blanked because
    another Connect device plays: source spotify, empty, not playing)."""
    mock(page, "s.now.source = 'bluetooth'; s.now.title = ''; s.now.playing = true")
    page.wait_for_function("document.getElementById('st-play').textContent === '[>]'")
    mock(page, "s.now.source = 'spotify'; s.now.title = ''; s.now.playing = false")
    page.wait_for_selector("#st-play", state="hidden")
    mock(page, "s.now.title = 'A Song'")
    page.wait_for_function("document.getElementById('st-play').textContent === '[||]'")
