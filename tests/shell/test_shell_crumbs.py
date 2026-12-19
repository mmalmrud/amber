"""UX2-07: the one sub-head (screens/subhead.js) on every sub-page, EN + SV (mock mode): one ' > ' separator, the first crumb is the tab label as the
tab bar shows it, the last crumb is the bright one, the crumb is centred on BACK, an overflow cuts the left end and never the last crumb, and the page
titles use the words of the menu row that opened them. Set AMBER_CRUMB_SHOTS=<dir> to keep 960x544 screenshots."""
import functools
import http.server
import os
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
SHOTS = os.environ.get("AMBER_CRUMB_SHOTS")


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
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1&source=spotify&nas=1")
    pg.wait_for_selector(".now .title")
    if request.param == "sv":
        pg.evaluate("() => { const m = window.amberMock; m.settings.values.display.language = 'sv'; m.pushSettings(); }")
        pg.wait_for_timeout(300)
    pg.lang = request.param
    yield pg
    assert pg.errors == []
    pg.close()


def shot(pg, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(Path(SHOTS) / f"{pg.lang}-{name}.png"))


GEOM = """() => {
  const c = document.querySelector('#view .subhead .crumb'), b = document.querySelector('#view .subhead .bk');
  const cr = c.getBoundingClientRect(), br = b.getBoundingClientRect(), last = c.querySelector('.cl').getBoundingClientRect();
  const span = c.querySelector('.cp'), cp = [...c.querySelectorAll('.cp')].map(x => x.textContent);
  return { text: c.textContent, parts: cp, seps: [...c.querySelectorAll('.sep')].map(x => x.textContent),
           dy: (cr.top + cr.bottom) / 2 - (br.top + br.bottom) / 2, h: cr.height, textMid: ((last.top + last.bottom) / 2) - (br.top + br.bottom) / 2,
           lastIn: last.left >= cr.left - 0.5 && last.right <= cr.right + 0.5, lastW: last.width,
           lastColor: getComputedStyle(c.querySelector('.cl')).color, firstColor: getComputedStyle(c.querySelector('.cp')).color,
           clipped: c.scrollWidth > c.clientWidth + 1 };
}"""


def ink_centre(pg, sel, x_sel=None, inset=0, width=300):
    """Vertical middle of the lit pixels of the `sel` box, looking only at the x range of `x_sel` (an arrow glyph: the Å of UTGÅNGAR or the
    ring of BAKÅT would skew the middle). VT323 sits high in its line, so the glyphs are measured, not the boxes. The top and bottom 12 px are skipped
    (the bar's border line and the focus ring)."""
    from PIL import Image
    import io
    r = pg.evaluate("s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }", sel)
    x = pg.evaluate("s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left, r.width]; }", x_sel) if x_sel else [r[0], r[2]]
    clip = dict(x=x[0] + inset, y=r[1] + 12, width=min(x[1] - inset, width), height=r[3] - 24)
    im = Image.open(io.BytesIO(pg.screenshot(clip=clip))).convert("L")
    rows = [y for y in range(im.height) if any(im.getpixel((xx, y)) > 90 for xx in range(im.width))]
    assert rows, sel
    return clip["y"] + (rows[0] + rows[-1]) / 2


def tab_label(pg, tab):
    return pg.inner_text(f".tab[data-tab={tab}]")


def check(pg, tab, name, want=None):
    """One sub-page: the crumb obeys every rule of UX2-07; `want` = the crumbs after the tab label."""
    pg.wait_for_selector("#view .subhead .crumb .cl")
    pg.wait_for_timeout(150)
    g = pg.evaluate(GEOM)
    assert set(g["seps"]) <= {" > "}, (name, g)
    assert g["text"] == " > ".join(g["parts"]), (name, g)
    assert "/" not in g["text"] and "·" not in g["text"] and "›" not in g["text"], (name, g)
    assert g["parts"][0] == tab_label(pg, tab), (name, g)
    if want is not None:
        assert g["parts"][1:] == want, (name, g)
    assert g["lastColor"] != g["firstColor"] or len(g["parts"]) == 1, (name, g)
    assert abs(g["dy"]) <= 1, (name, g)
    c = ink_centre(pg, "#view .subhead .crumb", "#view .subhead .crumb .sep" if len(g["parts"]) > 1 else None)     # the ">" of the crumb ...
    b = ink_centre(pg, "#view .subhead .bk", None, 16, 22)                                                          # ... against the "<" of BACK
    assert abs(c - b) <= 2, (name, "text centre vs BACK", c, b)
    assert g["lastIn"] and g["lastW"] > 0 and not g["clipped"], (name, g)
    shot(pg, name.replace(":", "-").replace("+", "add"))
    return g


def go(pg, tab, sub=None):
    pg.evaluate("([t, s]) => window.__amber.go(t, s)", [tab, sub])


SYS_MENU = {"audio": "AUDIO SETTINGS", "display": "DISPLAY & IDLE", "outputs": "OUTPUTS", "network": "NETWORK", "update": "UPDATE",
            "room": "ROOM CORRECTION", "system": "SYSTEM INFO"}
SV_MENU = {"AUDIO SETTINGS": "LJUDINSTÄLLNINGAR", "DISPLAY & IDLE": "SKÄRM & VILA", "OUTPUTS": "UTGÅNGAR", "NETWORK": "NÄTVERK", "UPDATE": "UPPDATERA",
           "ROOM CORRECTION": "RUMSKORRIGERING", "SYSTEM INFO": "ENHET"}


def test_sys_pages_use_the_words_of_the_menu_row(page):
    """SYS > <the row's name>, in the language of the menu (SV: SYSTEM > ENHET, never SYSTEMINFO)."""
    go(page, "sys")
    page.wait_for_selector(".sysmenu .row.menu")
    rows = [r.removeprefix("> ") for r in page.locator(".sysmenu .row.menu > span:first-child").all_inner_texts()]
    for sub, en in SYS_MENU.items():
        want = en if page.lang == "en" else SV_MENU[en]
        assert want in rows, (want, rows)
        go(page, "sys", sub)
        check(page, "sys", f"sys-{sub}", [want])
    go(page, "sys", "output")
    check(page, "sys", "sys-output", [SV_MENU["OUTPUTS"] if page.lang == "sv" else "OUTPUTS", SV_MENU.get("OUTPUT MODE", "UTGÅNGSLÄGE") if page.lang == "sv" else "OUTPUT MODE"])


def test_sys_update_apply_page(page):
    """SYS > UPDATE > OS (the old 'SYS / UPDATE / OS') and SYS > AUDIO SETTINGS > SAMPLE RATE come from the page the setting was on."""
    go(page, "sys", "audio")
    page.wait_for_selector("[data-key='audio.sample_rate']")
    page.click("[data-key='audio.sample_rate']")
    page.wait_for_selector("#view .subhead .crumb .cl")
    g = check(page, "sys", "sys-apply-sample-rate")
    assert len(g["parts"]) == 3 and g["parts"][1] == ("AUDIO SETTINGS" if page.lang == "en" else "LJUDINSTÄLLNINGAR"), g
    page.evaluate("window.__amber.go('sys', 'update')")
    page.wait_for_selector("#view .subhead .crumb .cl")
    keys = page.evaluate("() => [...document.querySelectorAll('#view [data-key]')].map(e => e.dataset.key)")
    key = next((k for k in keys if k.startswith("system.")), None)
    if key:
        page.click(f"[data-key='{key}']")
        page.wait_for_timeout(200)
        if page.locator("#view .subhead .crumb .cl").count():
            g = check(page, "sys", "sys-update-apply")
            assert g["parts"][1] == ("UPDATE" if page.lang == "en" else "UPPDATERA"), g


def test_src_pages(page):
    for sub in ("spotify", "bluetooth", "youtube", "usb", "usb:edit", "nas", "nas:+"):
        go(page, "src", sub)
        g = check(page, "src", f"src-{sub}")
        assert g["parts"][1] in ("SPOTIFY", "BLUETOOTH", "YOUTUBE", "USB", "NAS"), g
    go(page, "src", "nas:+")
    g = check(page, "src", "src-nas-add")
    assert g["parts"][1:] == ["NAS", "ADD" if page.lang == "en" else "LÄGG TILL"]
    page.evaluate("window.__amber.go('bt')")
    g = check(page, "src", "bt")
    assert g["parts"][1:] == ["BLUETOOTH"]
    assert page.evaluate("document.querySelector('.tab.active').dataset.tab") == "src"


def test_browse_crumb_has_the_src_tab_first(page):
    """SRC > SPOTIFY at the root and SRC > SPOTIFY > PLAYLISTS > Chill below it."""
    page.evaluate("window.__amber.browse.openRoot('spotify')")
    page.wait_for_selector(".brow, .tile")
    g = check(page, "src", "browse-root", ["SPOTIFY"])
    page.evaluate("window.__amber.browse.open({ uri: 'spotify:playlists', name: 'PLAYLISTS' })")
    page.locator(".tile", has_text="Chill").first.click()
    page.wait_for_selector(".bdetail")
    g = check(page, "src", "browse-chill")
    assert g["parts"][1] == "SPOTIFY" and g["parts"][-1] == "Chill" and len(g["parts"]) == 4, g


def test_queue_crumb_and_the_sub_text_below(page):
    """NOW > SPOTIFY QUEUE: 'SHARED WITH YOUR PHONE' is its own line under the head, not part of the crumb."""
    page.click("[data-tab=now]")
    page.wait_for_selector(".qbtn")
    page.wait_for_timeout(350)
    page.click(".qbtn")
    page.wait_for_selector(".qsrc .crumb .cl")
    g = check(page, "now", "queue")
    assert g["parts"][1:] == ["SPOTIFY QUEUE" if page.lang == "en" else "SPOTIFY-KÖ"], g
    assert page.locator(".qshare").inner_text() == ("SHARED WITH YOUR PHONE" if page.lang == "en" else "DELAS MED DIN TELEFON")
    box = page.evaluate("() => { const a = document.querySelector('.qsrc').getBoundingClientRect(), b = document.querySelector('.qshare').getBoundingClientRect(); return [a.bottom, b.top]; }")
    assert box[1] >= box[0] - 1


def test_dsp_pages(page):
    go(page, "dsp", "crossover")
    page.wait_for_selector("#view .subhead .crumb .cl")
    check(page, "dsp", "dsp-crossover")
    page.evaluate("on => window.amberMock.setHeadphones(on)", True)
    page.wait_for_timeout(300)
    go(page, "dsp", "headphones")
    g = check(page, "dsp", "dsp-headphones", ["HEADPHONES" if page.lang == "en" else "HÖRLURAR"])


def test_overflow_cuts_the_left_end_and_keeps_the_last_crumb(page):
    """Too long: the first crumbs go (… > ...), and when one crumb alone is too long its start is cut; the last crumb stays whole at the right end."""
    go(page, "sys", "outputs")
    page.wait_for_selector("#view .subhead .crumb .cl")
    res = page.evaluate("""async () => {
      const m = await import('/js/screens/subhead.js'), c = document.querySelector('#view .subhead .crumb');
      const out = {};
      m.setCrumb(window.__amber, c, ['SPOTIFY', 'PLAYLISTS', 'A VERY LONG PLAYLIST NAME', 'ANOTHER LONG ALBUM NAME', 'Final Track']);
      await new Promise(r => setTimeout(r, 100));
      out.a = [c.textContent, c.scrollWidth > c.clientWidth + 1, c.querySelector('.cl').textContent];
      m.setCrumb(window.__amber, c, ['X'.repeat(80) + 'TAIL']);
      await new Promise(r => setTimeout(r, 100));
      out.b = [c.textContent, c.scrollWidth > c.clientWidth + 1, c.querySelector('.cl').textContent];
      return out;
    }""")
    t, clipped, last = res["a"]
    assert t.startswith("… > ") and t.endswith("Final Track") and last == "Final Track" and not clipped, res
    t, clipped, last = res["b"]
    assert t.endswith("TAIL") and "…" in last and not clipped, res
    shot(page, "overflow")
