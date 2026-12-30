"""UX2 follow-ups: REMOVE sheets use the shared confirm pair, room-correction cancel confirm, long SV BT names, SEARCH header label, NOW album cap (mock mode, EN and SV)."""
import functools
import http.server
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
LANGS = ["en", "sv"]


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


def open_app(browser, server, lang, query="mock=1"):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?{query}")
    pg.wait_for_selector(".now .title", timeout=20000)
    if lang == "sv":
        pg.evaluate("import('/js/controls.js').then(m => m.setValue('display.language', 'sv'))")
        pg.wait_for_function("document.documentElement.lang === 'sv'")
    return pg


def wake(pg):
    if pg.locator(".confirm .focus, .sheet .focus").count() == 0:
        pg.evaluate("window.amberMock.event('encoder_push', {})")
        pg.wait_for_timeout(120)


def check_pair(pg, box, no_act, ok_act, lang):
    """CANCEL left and focused, outlined; the verb right and solid; same row; encoder reaches both."""
    wake(pg)
    no, ok = pg.locator(f"{box} [data-act={no_act}]"), pg.locator(f"{box} [data-act={ok_act}]")
    nb, ob = no.bounding_box(), ok.bounding_box()
    assert nb["x"] < ob["x"] and abs(nb["y"] - ob["y"]) < 2
    assert "focus" in no.get_attribute("class").split()
    assert "on" not in no.get_attribute("class").split() and "on" in ok.get_attribute("class").split()
    pg.evaluate("window.amberMock.event('encoder', {delta: 1})")
    pg.wait_for_timeout(100)
    assert "focus" in ok.get_attribute("class").split()
    return no.inner_text().strip(), ok.inner_text().strip()


# ---------------------------------------------------------------- 1: REMOVE sheets
@pytest.mark.parametrize("lang", LANGS)
def test_outputs_remove_sheet_uses_the_confirm_pair(browser, server, lang):
    pg = open_app(browser, server, lang, "mock=1")
    pg.click("[data-tab=sys]")
    pg.evaluate("[...document.querySelectorAll('#view .row')].find(r => /OUTPUTS|UTG/.test(r.textContent)).click()")
    pg.wait_for_selector(".outs")
    pg.click("[data-dev='usb:08bb:2902@usb1/1-2']")
    pg.wait_for_selector(".osub")
    pg.click("[data-key=enabled]")
    pg.wait_for_selector("[data-out=behringer_codec]")
    pg.click("[data-key=enabled]")
    pg.wait_for_selector(".sheet")
    no, ok = check_pair(pg, ".sheet", "cancel-remove", "confirm-remove", lang)
    assert (no, ok) == (("AVBRYT", "TA BORT") if lang == "sv" else ("CANCEL", "REMOVE"))
    assert pg.locator(".sheet .btok").count() == 1
    assert pg.errors == []
    pg.close()


@pytest.mark.parametrize("lang", LANGS)
def test_nas_remove_sheet_uses_the_confirm_pair(browser, server, lang):
    pg = open_app(browser, server, lang, "mock=1&nas=1")
    pg.click("[data-tab=src]")
    pg.locator(".srow", has_text="NAS").locator(".edit").click()
    pg.locator("[data-server=minidlna] [data-act=remove]").click()
    pg.wait_for_selector(".sheet")
    no, ok = check_pair(pg, ".sheet", "cancel-remove", "confirm-remove", lang)
    assert (no, ok) == (("AVBRYT", "TA BORT") if lang == "sv" else ("CANCEL", "REMOVE"))
    assert pg.errors == []
    pg.close()


# ---------------------------------------------------------------- 2: room correction cancel confirm
@pytest.mark.parametrize("lang", LANGS)
def test_room_cancel_confirm_follows_the_pattern(browser, server, lang):
    pg = open_app(browser, server, lang)
    pg.click("[data-tab=sys]")
    pg.evaluate("[...document.querySelectorAll('.sysmenu .row')].find(r => /ROOM CORRECTION|RUMSKORR/.test(r.textContent)).click()")
    pg.wait_for_selector(".rcscreen")
    pg.click("[data-act=start]")
    pg.wait_for_function("document.querySelector('.rcscreen')?.dataset.step === 'setup'")
    pg.evaluate("window.amberMock.event('encoder_long', {})")
    pg.wait_for_selector(".confirm")
    no, ok = check_pair(pg, ".confirm", "cancel", "confirm", lang)
    assert (no, ok) == (("AVBRYT", "FÖRKASTA") if lang == "sv" else ("CANCEL", "DISCARD"))
    pg.evaluate("window.amberMock.event('encoder', {delta: -1})")
    pg.click(".confirm [data-act=cancel]")                                   # CANCEL keeps going: no rc.cancel sent
    pg.wait_for_function("document.querySelector('.rcscreen')?.dataset.step === 'setup'")
    assert "cancel" not in pg.evaluate("window.amberMock.dev.rcCalls")
    assert pg.errors == []
    pg.close()


# ---------------------------------------------------------------- 3: long Bluetooth device names
@pytest.mark.parametrize("lang", LANGS)
def test_long_bt_name_wraps_to_two_lines_without_clipping(browser, server, lang):
    pg = open_app(browser, server, lang, "mock=1&source=bluetooth")
    pg.evaluate("window.amberMock.state.bluetooth.devices[0].name = 'Mikaels Mycket Långa iPhone 15 Pro Max (Kontoret)'; window.amberMock.push()")
    pg.click("[data-tab=src]")
    pg.get_by_text("BLUETOOTH").first.click()
    pg.wait_for_selector(".btscreen")
    m = pg.evaluate("""() => [...document.querySelectorAll('.btrow')].map(r => { const n = r.querySelector('.nm'), b = r.querySelector('.btmain'), f = r.querySelector('.btforget'), rt = r.querySelector('.rt');
      const nb = n.getBoundingClientRect(), bb = b.getBoundingClientRect(), fb = f.getBoundingClientRect(), rb = rt.getBoundingClientRect();
      return { lines: Math.round(nb.height / parseFloat(getComputedStyle(n).lineHeight)), fits: n.scrollHeight <= n.clientHeight + 1 && n.scrollWidth <= n.clientWidth + 1,
               inside: nb.top >= bb.top && nb.bottom <= bb.bottom && rb.right <= bb.right + 1 && bb.right <= fb.left, rowH: r.getBoundingClientRect().height } })""")
    assert m[0]["lines"] == 2 and m[0]["fits"] and m[0]["inside"], m[0]          # the whole name shows, wrapped, nothing cut
    assert m[1]["fits"] and m[1]["inside"], m[1]
    pg.evaluate("window.amberMock.state.bluetooth.devices[0].name = 'X' + ' VERY LONG NAME'.repeat(12); window.amberMock.push()")
    pg.wait_for_timeout(200)
    h = pg.evaluate("document.querySelector('.btrow .nm').getBoundingClientRect().height")
    assert h <= 72 + 1, "a silly name is capped at 2 lines (ellipsis), the row does not grow"
    assert pg.errors == []
    pg.close()


# ---------------------------------------------------------------- 4: SEARCH names its source
def search_parts(pg, sel):
    return pg.evaluate("""s => { const b = document.querySelector(s), a = b.querySelector('.sl2'), l = b.querySelector('.sl1'), r = b.getBoundingClientRect();
      const ar = a.getBoundingClientRect(), lr = l.getBoundingClientRect();
      return { line1: l.textContent, line2: getComputedStyle(a, '::after').content.replace(/"/g, ''), label: b.getAttribute('aria-label'), text: b.textContent,
               fits: ar.bottom <= r.bottom + 1 && lr.top >= r.top - 1 && ar.right <= r.right && ar.left >= r.left && b.scrollWidth <= b.clientWidth + 1, h: r.height, w: r.width } }""", sel)


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("query,name", [("mock=1", "SPOTIFY"), ("mock=1&nas=1&source=nas", "NAS")])
def test_src_search_button_names_its_source(browser, server, lang, query, name):
    pg = open_app(browser, server, lang, query)
    pg.click("[data-tab=src]")
    pg.wait_for_selector(".srch")
    m = search_parts(pg, ".shead .srch")
    word = "SÖK" if lang == "sv" else "SEARCH"
    assert (m["line1"], m["line2"], m["label"]) == (word, name, f"{word} {name}") and m["fits"] and m["h"] >= 56 and m["w"] <= 130, m
    assert m["text"] == word, "the source name is drawn by CSS: text lookups for the source row do not hit the button"
    strip, srch = pg.locator(".strip").bounding_box() if pg.locator(".strip").count() else None, pg.locator(".srch").bounding_box()
    assert strip is None or strip["x"] >= srch["x"] + srch["width"]
    pg.click(".shead .srch")
    pg.wait_for_selector(".sfield")
    assert pg.errors == []
    pg.close()


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("query,src,name", [("mock=1", "SPOTIFY", "SPOTIFY"), ("mock=1&nas=1", "NAS", "NAS")])
def test_browse_header_search_names_its_source(browser, server, lang, query, src, name):
    pg = open_app(browser, server, lang, query)
    pg.click("[data-tab=src]")
    pg.locator(".srow", has_text=src).locator(".row").click()
    pg.wait_for_selector(".hsearch")
    m = search_parts(pg, ".hsearch")
    word = "SÖK" if lang == "sv" else "SEARCH"
    assert (m["line1"], m["line2"]) == (word, name) and m["fits"] and m["w"] <= 130, m
    crumb, btn = pg.locator(".bhead .crumb").bounding_box(), pg.locator(".hsearch").bounding_box()
    assert crumb["x"] + crumb["width"] <= btn["x"] and btn["x"] + btn["width"] <= 960
    pg.click(".hsearch")
    pg.wait_for_selector(".sfield")
    pg.close()


# ---------------------------------------------------------------- 5: a huge album tag is capped at 3 lines with an ellipsis
@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("n", [210, 700])
def test_huge_album_is_capped_at_three_lines_and_clears_the_seek_bar(browser, server, lang, n):
    pg = open_app(browser, server, lang)
    album = " ".join(f"Volume {i} Remastered Edition" for i in range(40))[:n]
    pg.evaluate("a => { const m = window.amberMock; Object.assign(m.state.now, { title: 'BLUE IN GREEN', artist: 'MILES DAVIS', album: a, duration: 200, position: 30, playing: true }); m.push(); }", album)
    pg.wait_for_timeout(700)
    m = pg.evaluate("""() => { const a = document.querySelector('.album'), p = document.querySelector('.pg'), t = document.querySelector('.transport'), ar = a.getBoundingClientRect(), pr = p.getBoundingClientRect(), tr = t.getBoundingClientRect(), lh = parseFloat(getComputedStyle(a).lineHeight);
      return { lines: Math.round(ar.height / lh), clamp: getComputedStyle(a).webkitLineClamp, ell: getComputedStyle(a).textOverflow, bottom: ar.bottom, pg: pr.top, tr: tr.top, over: a.scrollHeight > a.clientHeight + 1, go: a.classList.contains('go') } }""")
    assert m["lines"] <= 3 and m["clamp"] == "3" and m["ell"] == "ellipsis" and not m["go"], m
    assert m["bottom"] <= m["pg"] and m["pg"] < m["tr"], m
    if n > 400:
        assert m["over"], "the long tag is cut (ellipsis), not shown in full"
    pg.close()
