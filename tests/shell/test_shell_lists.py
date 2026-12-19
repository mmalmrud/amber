"""Long lists in mock mode: draggable scroll bar (thumb drag, track tap, hidden without overflow, lazy loading) and the REVERSE toggle."""
import pytest

pw = pytest.importorskip("playwright.sync_api")
from test_shell_browse import browser, enter_spotify, open_chill, open_page, server  # noqa: E402,F401


@pytest.fixture()
def page(browser, server):
    pg = open_page(browser, server)
    yield pg
    pg.close()


def open_saved_tracks(pg):
    enter_spotify(pg)
    pg.get_by_text("LIKED SONGS").click()
    pg.wait_for_selector(".brow.br-t")
    pg.wait_for_timeout(200)


def names(pg):
    return pg.evaluate("[...document.querySelectorAll('.blist .brow.br-t .nm')].map(e => e.textContent)")


def box(pg, sel):
    return pg.locator(sel).bounding_box()


def test_bar_hidden_when_list_does_not_overflow(page):
    page.click("[data-tab=src]")
    page.wait_for_timeout(300)
    assert page.evaluate("document.querySelectorAll('.sbar:not([hidden])').length") == 0
    enter_spotify(page)
    page.get_by_text("SEE ALL PLAYLISTS").click()
    page.wait_for_selector(".tile")
    page.wait_for_timeout(200)
    assert page.locator(".sbar").is_visible()                            # 7 playlists overflow the 470 px view
    page.get_by_text("SEARCH", exact=True).first.click()                  # an empty search: a note only
    page.wait_for_selector(".sfield")
    page.wait_for_timeout(200)
    assert page.evaluate("document.querySelector('.blist').scrollHeight <= document.querySelector('.blist').clientHeight")
    assert page.locator(".sbar").is_hidden()


def test_thumb_drag_scrolls_and_lazy_load_grows_the_list(page):
    open_saved_tracks(page)
    assert page.locator(".sbar").is_visible()
    t = box(page, ".sbthumb")
    assert t["height"] >= 56
    bar = box(page, ".sbar")
    page.mouse.move(t["x"] + t["width"] / 2, t["y"] + t["height"] / 2)
    page.mouse.down()
    page.mouse.move(t["x"] + t["width"] / 2, t["y"] + t["height"] / 2 + 80, steps=5)
    assert page.locator(".sbar.drag").count() == 1
    assert page.evaluate("document.querySelector('.blist').scrollTop") > 100
    page.mouse.move(t["x"] + t["width"] / 2, bar["y"] + bar["height"] + 40, steps=5)       # past the end: bottom
    page.mouse.up()
    page.wait_for_timeout(600)                                                              # the bottom triggers the next page
    assert page.evaluate("document.querySelectorAll('.blist .brow.br-t').length") > 50
    assert page.locator(".sbar.drag").count() == 0


def test_track_tap_jumps(page):
    open_saved_tracks(page)
    bar = box(page, ".sbar")
    t = box(page, ".sbthumb")
    page.mouse.click(bar["x"] + bar["width"] / 2, bar["y"] + bar["height"] - 10)
    assert page.evaluate("document.querySelector('.blist').scrollTop") > 500
    page.mouse.click(bar["x"] + bar["width"] / 2, bar["y"] + 6)
    assert page.evaluate("document.querySelector('.blist').scrollTop") < 50
    assert t["height"] > 0


def test_encoder_scrolling_moves_the_thumb(page):
    open_saved_tracks(page)
    y0 = box(page, ".sbthumb")["y"]
    page.evaluate("document.querySelector('.blist').scrollTop = 1500")
    page.wait_for_timeout(100)
    assert box(page, ".sbthumb")["y"] > y0 + 20


def test_reverse_whole_paged_list_and_persist(page):
    open_chill(page)
    first = names(page)
    assert page.locator(".brev").is_visible()
    page.click(".brev")
    page.wait_for_function("document.querySelectorAll('.blist .brow.br-t').length === 60")
    rev = names(page)
    assert len(rev) == 60 and rev[0] != first[0]
    assert page.evaluate("JSON.parse(localStorage.getItem('amber.reverse'))['spotify:playlist']") is True
    assert page.locator(".brev.is-on").count() == 1
    # the first row now is the last original one (track 59)
    page.click(".brev")
    page.wait_for_timeout(200)
    assert names(page)[:len(first)] == first
    assert page.evaluate("localStorage.getItem('amber.reverse')") == "{}"


def test_reverse_choice_remembered_across_reload(browser, server):
    pg = open_page(browser, server)
    try:
        open_chill(pg)
        orig = names(pg)
        pg.click(".brev")
        pg.wait_for_function("document.querySelectorAll('.blist .brow.br-t').length === 60")
        rev = names(pg)
        assert rev[0] != orig[0]
        pg.reload()
        pg.wait_for_selector(".now .title")
        open_chill(pg)
        pg.wait_for_function("document.querySelectorAll('.blist .brow.br-t').length === 60")
        assert names(pg) == rev and pg.locator(".brev.is-on").count() == 1
        assert pg.errors == []
    finally:
        pg.close()


def test_track_tap_then_drag_keeps_thumb_under_the_finger(page):
    open_saved_tracks(page)
    bar = box(page, ".sbar")
    x = bar["x"] + bar["width"] / 2
    y = bar["y"] + bar["height"] * 0.7
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, y + 1)
    t = box(page, ".sbthumb")
    assert t["y"] - 3 <= y + 1 <= t["y"] + t["height"] + 3
    page.mouse.up()


def test_reverse_cap_notes_and_clears_the_preference(page):
    page.evaluate("window.amberMock.dev.huge = true")
    open_saved_tracks(page)
    page.click(".brev")
    page.wait_for_selector(".bnote.toolong")                                  # a permanent line in the list, no timed note
    assert "TOO LONG" in page.inner_text(".bnote.toolong") and page.locator("#note").is_hidden()
    assert page.evaluate("localStorage.getItem('amber.reverse')") in ("{}", None)
    assert page.locator(".brev.is-on").count() == 0
    assert page.locator(".blist .brow.br-t .nm").first.inner_text() == names(page)[0]


def test_bars_and_observers_do_not_leak_across_screens(browser, server):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.add_init_script("""
      window.__live = new Set();
      const RO = ResizeObserver, MO = MutationObserver;
      window.ResizeObserver = class extends RO { constructor(f) { super(f); window.__live.add(this); } disconnect() { window.__live.delete(this); super.disconnect(); } };
      window.MutationObserver = class extends MO { constructor(f) { super(f); window.__live.add(this); } disconnect() { window.__live.delete(this); super.disconnect(); } };
    """)
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    try:
        for _ in range(4):
            for tab in ("src", "dsp", "sys", "now"):
                pg.click(f"[data-tab={tab}]")
                pg.wait_for_timeout(350)
        pg.click("[data-tab=sys]")
        pg.wait_for_timeout(350)
        pg.evaluate("document.querySelector('#view').replaceChildren()")   # every list is gone: their observers disconnect on the next size event
        pg.wait_for_timeout(300)
        assert pg.evaluate("document.querySelectorAll('.sbar').length") == 0
        assert pg.evaluate("window.__live.size") <= 4   # the permanent ones (incl. the marquee row watcher and the KBD visibility watcher), the same after 1 or 8 rounds
    finally:
        pg.close()


def test_strip_fits_inside_the_side_padding_on_other_screens(page):
    page.click("[data-tab=sys]")
    page.wait_for_timeout(400)
    r = page.evaluate("""() => { const el = document.querySelector('#view .scroll'); if (!el) return null;
      const b = el._bar; return { pad: parseFloat(getComputedStyle(el).paddingRight), w: b.offsetWidth }; }""")
    if r:
        assert r["w"] <= r["pad"]
