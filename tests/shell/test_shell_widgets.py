"""One widget per kind of choice (UX2-06) and one meaning for solid amber (UX2-05), mock mode, EN + SV.
Solid amber fill = the single primary action of a screen or the selected segment of a segmented group; states are [X] / [ ] text, active rows a
'> ' marker plus a brighter border; read-only rows are flat (no border, not focusable); values share one right edge; EQ bands have - / + trim."""
import functools
import http.server
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
AMBER = "rgb(255, 176, 0)"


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
def lang(request):
    return request.param


@pytest.fixture
def page(browser, server, lang):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    if lang == "sv":
        pg.evaluate("import('/js/controls.js').then(m => m.setValue('display.language', 'sv'))")
        pg.wait_for_function("document.documentElement.lang === 'sv'")
    yield pg
    assert pg.errors == []
    pg.close()


# (steps in EN, steps in SV): "tab=x" clicks a tab, anything else clicks the first element holding that text
SCREENS = {
    "now": (["tab=now"], ["tab=now"]),
    "src": (["tab=src"], ["tab=src"]),
    "dsp": (["tab=dsp"], ["tab=dsp"]),
    "dsp-crossover": (["tab=dsp", "CROSSOVER"], ["tab=dsp", "DELNINGS"]),
    "sys": (["tab=sys"], ["tab=sys"]),
    "sys-audio": (["tab=sys", "AUDIO SETTINGS"], ["tab=sys", "LJUD"]),
    "sys-outputs": (["tab=sys", "OUTPUTS"], ["tab=sys", "UTGÅNG"]),
    "sys-display": (["tab=sys", "DISPLAY & IDLE"], ["tab=sys", "SKÄRM"]),
    "sys-network": (["tab=sys", "NETWORK"], ["tab=sys", "NÄTVERK"]),
    "sys-update": (["tab=sys", "UPDATE"], ["tab=sys", "UPPDATERA"]),
    "playlist": (["tab=src", "SPOTIFY", "SEE ALL PLAYLISTS", "Chill"], ["tab=src", "SPOTIFY", "VISA ALLA", "Chill"]),
}


def go(pg, lang, name):
    for s in SCREENS[name][0 if lang == "en" else 1]:
        if s.startswith("tab="):
            pg.click(f"[data-tab={s[4:]}]")
        else:
            pg.get_by_text(s, exact=False).first.click()
        pg.wait_for_timeout(450)


# A solid amber background is allowed on: a primary action, a segment of a segmented group (incl. the preset chips and the SRC/NETWORK mode
# toggles), the tab bar, the check box, and data bars (bands, scroll thumb, progress), and the top-bar alert chips.
ALLOWED = ("[data-primary], .seg, .stoggle, .chips, #tabs, #tabhl, #wipe, .chk, .bandbar, .sbtrack, .sbar, .pg, .volbox, #st-clip, #st-mode, #nolink, .nbar, .stile")

SCAN = """(allowed) => [...document.querySelectorAll('#app *')].filter(e => {
    const r = e.getBoundingClientRect(); if (!r.width || !r.height) return false;
    const c = getComputedStyle(e); return c.backgroundColor === 'rgb(255, 176, 0)' && !e.closest(allowed);
  }).map(e => e.tagName + '.' + e.className + ' ' + (e.textContent || '').slice(0, 24))"""


@pytest.mark.parametrize("name", list(SCREENS))
def test_no_solid_amber_except_primary_actions_and_selected_segments(page, lang, name):
    go(page, lang, name)
    assert page.evaluate(SCAN, ALLOWED) == []


def test_solid_amber_scan_catches_a_misuse(page):
    page.click("[data-tab=dsp]")
    page.evaluate("document.querySelector('[data-act=bypass]').classList.add('on')")
    assert page.evaluate(SCAN, ALLOWED) != []


def test_states_are_boxes_not_fills(page, lang):
    go(page, lang, "dsp")
    eq = page.locator("[data-act=bypass]")
    assert eq.inner_text().startswith("[X]") and "on" not in eq.get_attribute("class").split()
    page.click("[data-act=bypass]")
    page.wait_for_function("document.querySelector('[data-act=bypass]').textContent.startsWith('[ ]')")
    assert eq.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(0, 0, 0)"
    go(page, lang, "playlist")
    fav = page.locator(".favb")
    assert fav.inner_text().startswith("[X]") and fav.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(0, 0, 0)"
    assert page.locator("[data-primary]").count() == 1                       # PLAY is the one primary of the page


def test_connected_wifi_row_is_marked_not_filled(page, lang):
    go(page, lang, "sys-network")
    row = page.locator(".netrow.act")
    assert row.count() == 1 and "> MOCK HOME" in row.inner_text() and row.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(0, 0, 0)"
    other = page.locator(".netrow:not(.act)").first
    assert row.evaluate("e => getComputedStyle(e).borderTopColor") == AMBER != other.evaluate("e => getComputedStyle(e).borderTopColor")
    assert "[X]" in page.inner_text("[data-act=wifi-toggle]")


def test_dsp_reasons_are_inline_not_notes(page, lang):
    go(page, lang, "dsp")
    assert page.is_disabled("[data-act=delete]") and page.locator(".dsp .why").inner_text().strip() != ""
    assert page.locator("#note").is_hidden()
    page.evaluate("window.amberMock.state.output.mode = 'sub_off'; window.amberMock.push();")
    page.wait_for_function("document.querySelector('[data-row=crossover]').disabled")
    assert len(page.locator(".dsp .why").inner_text().split(" · ")) == 2


def test_eq_bands_have_fine_trim(page, lang):
    go(page, lang, "dsp")
    before = page.evaluate("window.amberMock.settings.values.dsp.bands[1].gain_db")
    page.locator(".band").nth(1).locator("[data-trim=up]").click()
    page.wait_for_function(f"window.amberMock.settings.values.dsp.bands[1].gain_db === {before + 0.5}")
    page.locator(".band").nth(1).locator("[data-trim=down]").click()
    page.locator(".band").nth(1).locator("[data-trim=down]").click()
    page.wait_for_function(f"window.amberMock.settings.values.dsp.bands[1].gain_db === {before - 0.5}")
    box = page.locator(".band [data-trim]").first.bounding_box()
    assert box["height"] >= 44 and box["width"] >= 44


def test_bass_management_is_a_checkbox_row_not_an_on_off_pair(page, lang):
    go(page, lang, "dsp-crossover")
    row = page.locator("[data-key='sub.bass_management']")
    assert row.count() == 1 and "[" in row.inner_text() and row.locator(".seg").count() == 0


def test_read_only_rows_are_flat_not_focusable_and_not_tappable(page, lang):
    go(page, lang, "sys")
    page.locator(".sysmenu .row").last.click()                                 # SYSTEM INFO is the last menu row
    page.wait_for_selector(".syspage")
    info = page.locator(".row.ro")
    assert info.count() >= 2
    for i in range(info.count()):
        st = info.nth(i).evaluate("e => [getComputedStyle(e).borderTopWidth, getComputedStyle(e).pointerEvents, e.tagName]")
        assert st == ["0px", "none", "DIV"]
    # the encoder ring never contains them
    page.keyboard.press("ArrowDown")
    seen = set()
    for _ in range(12):
        seen.add(page.evaluate("document.querySelector('.focus')?.classList.contains('ro') ?? false"))
        page.keyboard.press("ArrowDown")
    assert seen == {False}


def test_read_only_rows_on_other_pages_are_flat(page, lang):
    go(page, lang, "sys-outputs")
    page.get_by_text("OUTPUT MODE" if lang == "en" else "UTGÅNGSLÄGE", exact=False).first.click()
    page.wait_for_timeout(450)
    assert page.locator("button.row.ro, [tabindex].row.ro").count() == 0
    for i in range(page.locator(".row.ro").count()):
        assert page.locator(".row.ro").nth(i).evaluate("e => getComputedStyle(e).borderTopWidth") == "0px"


@pytest.mark.parametrize("name", ["sys-audio", "sys-display", "sys-outputs"])
def test_value_column_shares_one_right_edge(page, lang, name):
    """The text value of every '>' page row, [X] row and flat info row ends at the same x (918 = row edge 936 - 2 border - 16 padding)."""
    go(page, lang, name)
    edges = page.evaluate("""() => [...document.querySelectorAll('.row.pad, .row.ro')].filter(r => r.getBoundingClientRect().width > 300 && r.lastElementChild && r.lastElementChild !== r.firstElementChild).map(r => {
        const rg = document.createRange(); rg.selectNodeContents(r.lastElementChild); const b = rg.getBoundingClientRect(); return Math.round(b.right); })""")
    if name != "sys-outputs":
        assert edges
    assert len(set(edges)) <= 1, edges


OVERFLOW = """(sel) => [...document.querySelectorAll(sel)].filter(e => e.getBoundingClientRect().width && (e.scrollWidth > e.clientWidth + 1 || e.scrollHeight > e.clientHeight + 1))
    .map(e => e.className + ' ' + e.textContent.slice(0, 30))"""


def test_changed_controls_and_reason_lines_do_not_overflow(page, lang):
    go(page, lang, "dsp")
    page.evaluate("window.amberMock.state.output.mode = 'sub_off'; window.amberMock.push();")       # both reasons visible: NOTHING TO DELETE and NO SUB IN STEREO MODE
    page.wait_for_function("document.querySelector('[data-row=crossover]').disabled")
    assert page.evaluate(OVERFLOW, ".dsp .why, .dsp .btn, .dsp .trim, [data-row=crossover], .dsp [data-role=status]") == []
    page.evaluate("window.amberMock.state.output.mode = 'sub_stereo'; window.amberMock.push();")
    page.wait_for_function("!document.querySelector('[data-row=crossover]').disabled")
    go(page, lang, "dsp-crossover")
    assert page.evaluate(OVERFLOW, ".dspsub .row .lbl, .dspsub .note") == []
    go(page, lang, "playlist")
    assert page.evaluate(OVERFLOW, ".bdetail .btn") == []                                       # [X] FAVOURITE / FAVORIT
    go(page, lang, "sys-network")
    assert page.evaluate(OVERFLOW, "[data-act=wifi-toggle], [data-act=details], .netrow") == []
