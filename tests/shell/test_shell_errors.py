"""Error and empty states in mock mode (S5): Spotify account banners (browse, queue, SRC settings), engine offline / not paired hints, DSP OFFLINE,
network down (retry row, covers fall back to the placeholder), the Spotify engine row in SRC / SPOTIFY SETTINGS and the dismissable expiry warning."""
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
    assert "SRC / SPOTIFY SETTINGS" in page.inner_text(".subhead")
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
    page.wait_for_function("document.querySelector('.artist').textContent === 'SPOTIFY ENGINE OFFLINE'")
    go_tab(page, "src")
    assert "SPOTIFY ENGINE OFFLINE" in page.locator(".src .row", has_text="SPOTIFY").inner_text()
    mock(page, "s.services.spotify = true; s.services.spotify_paired = false")
    expect = "PAIR: CHOOSE 'AMBER' IN A SPOTIFY APP ONCE"
    page.wait_for_function("t => document.querySelector('.src .srow:nth-child(2) .row').textContent.includes(t)", arg=expect)
    go_tab(page, "now")
    page.wait_for_function("t => document.querySelector('.artist').textContent === t", arg=expect)
    mock(page, "s.services.spotify_paired = true")
    page.wait_for_function("document.querySelector('.artist').textContent.startsWith('CAST TO')")
    assert page.errors == []


def test_dsp_offline_in_the_header(page):
    assert page.locator("#st-dsp").is_hidden() and "VOL" in page.inner_text("#st-out")
    mock(page, "s.services.camilladsp = false")
    page.wait_for_selector("#st-dsp:not([hidden])")
    assert page.inner_text("#st-dsp") == "DSP OFFLINE" and page.locator("#st-out").is_hidden()
    mock(page, "s.services.camilladsp = true")
    page.wait_for_selector("#st-dsp", state="hidden")
    assert page.locator("#st-out").is_visible()


# ------------------------------------------------------------------ network down
def test_browse_network_down_shows_a_retry_row(page):
    page.evaluate("window.amberMock.dev.fail = 'Spotify API unreachable: ClientConnectorError'")
    go_tab(page, "src")
    page.get_by_text("SPOTIFY").first.click()
    page.wait_for_selector(".brow.retry")
    assert "NETWORK DOWN" in page.inner_text(".blist") and "COULD NOT LOAD" not in page.inner_text(".blist")
    assert page.locator(".brow.retry").evaluate("e => e.offsetHeight") >= 56
    page.click(".brow.retry")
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


# ------------------------------------------------------------------ engine expiry warning
def test_expiry_warning_is_dismissable_and_stays_dismissed(page):
    mock(page, "s.spotify.engine = { ...s.spotify.engine, days_left: 9, warn: 'expiring' }")
    page.wait_for_selector("#toast.show.sticky")
    assert page.inner_text("#toast").startswith("SPOTIFY ENGINE EXPIRES IN 9 DAYS")
    assert page.locator("#toast .tbtn").inner_text() == "DISMISS" and page.locator("#toast .tbtn").evaluate("b => b.offsetHeight") >= 64
    page.wait_for_timeout(2600)                                            # longer than any normal toast
    assert page.locator("#toast.show.sticky").count() == 1
    mock(page, "s.now.playing = !s.now.playing")                           # unrelated state changes do not re-create it
    page.evaluate("window.amberMock.event('toast', { text: 'HEADPHONES' })")
    page.wait_for_function("document.getElementById('toast').textContent.startsWith('HEADPHONES')")
    page.wait_for_function("document.getElementById('toast').textContent.startsWith('SPOTIFY ENGINE')", timeout=4000)   # comes back after the short toast
    page.click("#toast .tbtn")
    page.wait_for_selector("#toast.show", state="detached")
    mock(page, "s.spotify.engine = { ...s.spotify.engine, days_left: 8 }")
    page.wait_for_timeout(400)
    assert page.locator("#toast.show").count() == 0                        # dismissed for today
    assert page.evaluate("localStorage.getItem('amber.warn.engine-expiring')") is not None and page.errors == []


def test_failed_update_check_warns_and_a_fixed_engine_clears_it(page):
    mock(page, "s.spotify.engine = { ...s.spotify.engine, check_ok: false, warn: 'check_failed' }")
    page.wait_for_selector("#toast.show.sticky")
    assert page.inner_text("#toast").startswith("SPOTIFY ENGINE UPDATE CHECK FAILED")
    mock(page, "s.spotify.engine = { ...s.spotify.engine, check_ok: true, warn: null }")
    page.wait_for_selector("#toast.show", state="detached")                # the condition went away by itself


def test_no_warning_when_the_engine_is_healthy_or_disabled(page):
    page.wait_for_timeout(500)
    assert page.locator("#toast.show").count() == 0
    mock(page, "s.spotify.engine = { ...s.spotify.engine, enabled: false, days_left: 2, warn: 'expiring' }")
    page.wait_for_timeout(400)
    assert page.locator("#toast.show").count() == 0


def test_notice_event_shows_a_short_top_bar_note_not_a_toast(page):
    page.evaluate("() => window.amberMock.event('notice', { text: 'SPOTIFY IS PLAYING ON IPHONE' })")
    page.wait_for_selector("#st-note:not([hidden])")
    assert page.inner_text("#st-note") == "SPOTIFY IS PLAYING ON IPHONE"
    assert not page.evaluate("() => document.getElementById('toast').classList.contains('show')")
    page.wait_for_selector("#st-note[hidden]", state="attached", timeout=6000)
