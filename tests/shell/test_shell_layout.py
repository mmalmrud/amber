"""UX2 layout polish (mock mode, EN and SV): header button sizes (25), fixed tab positions (26), one 24 px inset and edge-to-edge separators (27),
KBD only with a text field (29), scroll cue and a 44 px strip that keeps row controls clear (31)."""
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


@pytest.fixture(params=["en", "sv"])
def page(request, browser, server):
    pg = browser.new_context(viewport={"width": 960, "height": 544}).new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(8000)
    pg.goto(server + "/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    pg.evaluate("l => import('/js/i18n.js').then(m => m.setLang(l))", request.param)
    pg.lang = request.param
    pg.wait_for_timeout(300)
    yield pg
    pg.context.close()


def go(pg, tab):
    pg.click(f"[data-tab={tab}]")
    pg.wait_for_timeout(400)


def spotify(pg):
    go(pg, "src")
    pg.get_by_text("SPOTIFY").first.click()
    pg.wait_for_selector(".brow")
    pg.wait_for_timeout(300)


def metrics(pg, sel):
    return pg.evaluate("s => [...document.querySelectorAll(s)].map(b => [b.offsetWidth, b.offsetHeight, getComputedStyle(b).fontSize, b.scrollWidth <= b.clientWidth])", sel)


def test_ux2_25_header_buttons_share_one_type_step_and_two_widths(page):
    seen = []
    spotify(page)
    seen += metrics(page, ".bhead .bk, .bhead .brev, .bhead .stog")            # BACK, REVERSE (when shown), source toggles
    page.click(".bk")
    page.evaluate("window.__amber.go('bt')")
    page.wait_for_selector(".btpair")
    seen += metrics(page, ".bhead .bk, .bhead .btpair, .bhead .btsettings")
    page.evaluate("window.__amber.go('now')")
    page.click(".qbtn")
    page.wait_for_selector(".qback")
    seen += metrics(page, ".bhead .btn")
    go(page, "src")
    seen += metrics(page, ".srch")
    seen = [s for s in seen if s[0]]                                           # a hidden REVERSE has no box
    assert len(seen) >= 8
    assert {s[2] for s in seen} == {"26px"}, seen                              # one type step
    assert {s[0] for s in seen if s[0] not in (0, 128)} <= {124, 200}, seen             # .stog is the 128 px source toggle; every other header button 124 or 200
    assert all(s[1] >= 64 and s[3] for s in seen), seen                         # 64 px high, the label fits


def test_ux2_26_tabs_keep_their_positions_in_both_languages(page):
    pos = page.evaluate("[...document.querySelectorAll('.tab')].map(b => [b.offsetLeft, b.offsetWidth, b.scrollWidth <= b.clientWidth])")
    assert pos == [[12, 132, True], [152, 132, True], [292, 132, True], [432, 132, True]], (page.lang, pos)
    assert page.evaluate("document.getElementById('status').getBoundingClientRect().left") >= 568
    go(page, "sys")
    hl = page.evaluate("[document.getElementById('tabhl').getBoundingClientRect().left, document.querySelector('.tab.active').getBoundingClientRect().left]")
    assert hl[0] == hl[1]


def test_ux2_27_one_inset_and_separators_run_to_the_edge(page):
    spotify(page)
    r = page.evaluate("""() => { const l = document.querySelector('.blist'), b = document.querySelector('.brow'), s = document.querySelector('.bsec');
      return { row: b.getBoundingClientRect().left, rowW: b.offsetWidth, sec: parseFloat(getComputedStyle(s).paddingLeft), pad: parseFloat(getComputedStyle(b).paddingLeft), listPad: parseFloat(getComputedStyle(l).paddingRight) }; }""")
    assert r["pad"] == 24 and r["sec"] == 24                                    # the one inset
    page.evaluate("document.querySelectorAll('.brow').forEach((e, i) => { if (i > 2) e.remove(); })")
    page.wait_for_timeout(300)
    assert page.evaluate("document.querySelector('.sbar').hidden") and page.evaluate("getComputedStyle(document.querySelector('.blist')).paddingRight") == "0px"
    assert page.evaluate("document.querySelector('.brow').offsetWidth") == 960          # no scrollbar: the separator runs to the edge
    go(page, "sys")
    assert page.evaluate("getComputedStyle(document.querySelector('.sysmenu .row')).marginLeft") == "0px"
    assert page.evaluate("document.querySelector('.sysmenu .row').getBoundingClientRect().left") == 24


def test_ux2_29_kbd_only_with_a_text_field(page):
    assert page.locator("#kbd").is_hidden()
    go(page, "src")
    assert page.locator("#kbd").is_hidden()
    page.locator(".srch").click()                                              # the search page has a text field
    page.wait_for_selector(".sfield")
    assert page.locator("#kbd").is_visible()
    assert page.evaluate("document.getElementById('kbd').offsetHeight") >= 56
    page.click("[data-tab=now]")
    page.wait_for_timeout(400)
    assert page.locator("#kbd").is_hidden()


def test_ux2_31_scroll_cue_and_44_px_strip(page):
    spotify(page)
    r = page.evaluate("""() => { const l = document.querySelector('.blist'), bar = l._bar, f = document.querySelector('.sfade');
      return { barW: bar.offsetWidth, hidden: bar.hidden, fade: !f.hidden, pad: getComputedStyle(l).paddingRight,
        lastBtn: Math.max(...[...l.querySelectorAll('.brow .plus, .brow .more')].map(e => e.getBoundingClientRect().right)), barLeft: bar.getBoundingClientRect().left }; }""")
    assert r["barW"] == 44 and not r["hidden"] and r["fade"] and r["pad"] == "44px", r
    assert r["lastBtn"] <= r["barLeft"], r                                   # row controls clear of the strip
    page.evaluate("document.querySelector('.blist').scrollTop = 99999")
    page.wait_for_timeout(200)
    assert page.evaluate("document.querySelector('.sfade').hidden")           # at the end: no cue
    go(page, "sys")
    page.evaluate("document.querySelector('.sysmenu .row').parentNode.append(...[...Array(4)].map(() => document.querySelector('.sysmenu .row').cloneNode(true)))")
    page.wait_for_timeout(400)
    r = page.evaluate("() => { const e = document.querySelector('#view .scroll'); return [e._bar.offsetWidth, e._bar.hidden, e.classList.contains('sb-on')]; }")
    assert r == [44, False, True]


def test_ux2_31_network_disconnect_clears_the_strip(page):
    go(page, "sys")
    page.get_by_text("NETWORK").or_(page.get_by_text("NÄTVERK")).first.click()
    page.wait_for_selector(".netlist")
    page.evaluate("() => { const l = document.querySelector('.netlist'); const r = l.querySelector('.netrow'); if (r) for (let i = 0; i < 8; i++) l.insertBefore(r.cloneNode(true), r); }")
    page.wait_for_timeout(400)
    r = page.evaluate("""() => { const l = document.querySelector('.netlist'), bar = l._bar, d = [...l.querySelectorAll('button')].find(b => /DISCONNECT|KOPPLA/.test(b.textContent));
      return { hidden: bar.hidden, barLeft: bar.getBoundingClientRect().left, btnRight: d ? d.getBoundingClientRect().right : null }; }""")
    assert not r["hidden"]
    assert r["btnRight"] is not None and r["btnRight"] <= r["barLeft"], r
