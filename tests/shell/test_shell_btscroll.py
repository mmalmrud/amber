"""SRC settings pages (BLUETOOTH, SPOTIFY, YOUTUBE, USB) scroll like the other settings pages: touch/wheel, scroll bar strip, encoder NAV."""
import pytest

pytest.importorskip("playwright.sync_api")
from test_shell_bluetooth import browser, server, open_page  # noqa: E402,F401


def to_edit(pg, row, lang="en"):
    if lang != "en":
        pg.evaluate("import('/js/i18n.js').then(m => m.setLang(%r))" % lang)
        pg.wait_for_timeout(200)
    pg.click("[data-tab=src]")
    pg.click(f".srow:has-text('{row}') .edit")
    pg.wait_for_selector(".subhead")
    pg.mouse.move(0, 0)


def view_scroller(pg):
    return pg.evaluate("""() => { const e = document.querySelector('#view > .scroll'); return e ? { sh: e.scrollHeight, ch: e.clientHeight, oy: getComputedStyle(e).overflowY } : null; }""")


def last_visible(pg, sel):
    return pg.evaluate("""sel => { const v = document.querySelector('#view > .scroll').getBoundingClientRect(), r = [...document.querySelectorAll(sel)].pop().getBoundingClientRect();
        return r.top >= v.top - 1 && r.bottom <= v.bottom + 1; }""", sel)


@pytest.mark.parametrize("lang", ["en", "sv"])
def test_bluetooth_settings_scrolls(browser, server, lang):
    pg = open_page(browser, server)
    to_edit(pg, "BLUETOOTH", lang)
    sc = view_scroller(pg)
    assert sc and sc["oy"] == "auto" and sc["sh"] > sc["ch"], sc          # content taller than the view, in a scroll container
    assert not last_visible(pg, ".note")
    pg.mouse.move(480, 300)
    pg.mouse.wheel(0, 2000)
    pg.wait_for_function("document.querySelector('#view > .scroll').scrollTop > 0")
    assert last_visible(pg, ".note")
    pg.close()


@pytest.mark.parametrize("lang", ["en", "sv"])
def test_bluetooth_settings_encoder_nav_reaches_last_row(browser, server, lang):
    pg = open_page(browser, server)
    to_edit(pg, "BLUETOOTH", lang)
    for _ in range(5):
        pg.keyboard.press("ArrowDown")
    key = pg.evaluate("document.querySelector('.focus')?.dataset.key")
    assert key == "bluetooth.device_name", key
    assert last_visible(pg, ".focus")
    assert pg.evaluate("document.querySelector('#view > .scroll').scrollTop") > 0
    pg.close()


@pytest.mark.parametrize("row", ["SPOTIFY", "YOUTUBE"])
def test_other_source_settings_are_scroll_containers(browser, server, row):
    pg = open_page(browser, server)
    to_edit(pg, row)
    sc = view_scroller(pg)
    assert sc and sc["oy"] == "auto", sc
    pg.close()
