"""Cover art styles (display.cover_style) in mock mode: dither / duotone / color, live switching on NOW and in the lists, the shared cache,
and that NOW and the lists go through the one helper in shell/js/dither.js."""
import functools
import http.server
import json
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SHELL = ROOT / "shell"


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


@pytest.fixture()
def page(browser, server):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("console", lambda m: pg.errors.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1&source=spotify")
    pg.wait_for_selector(".now .title")
    yield pg
    pg.close()


# distinct colours and whether any pixel is off the black -> amber ramp (blue channel > 80 can only be a real colour)
STATS = """el => { const c = el, d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data, s = new Set(); let colour = 0, lit = 0;
  for (let i = 0; i < d.length; i += 4) { s.add(d[i] + ',' + d[i + 1] + ',' + d[i + 2]); if (d[i + 2] > 80) colour++; if (d[i] + d[i + 1]) lit++; }
  return { distinct: s.size, colour, lit }; }"""


def set_style(pg, style):
    pg.evaluate("s => import('/js/store.js').then(m => { m.store.settings.values.display.cover_style = s; m.store.notify('settings'); })", style)
    pg.wait_for_timeout(500)


def now_stats(pg):
    return pg.eval_on_selector(".now .cover canvas", STATS)


def test_setting_is_in_schema_defaults_mock_and_display_screen(page):
    schema = json.loads((ROOT / "config/schema.json").read_text())["keys"]["display.cover_style"]
    assert schema["type"] == "enum" and schema["values"] == ["dither", "duotone", "color"] and schema["apply"] == "live" and schema["ui"] is True
    assert json.loads((ROOT / "config/defaults.json").read_text())["display"]["cover_style"] == "dither"
    page.click("[data-tab=sys]")
    page.get_by_text("DISPLAY & IDLE").click()
    page.wait_for_timeout(400)
    assert "COVER ART" in page.inner_text(".scroll") and "AMBER DITHER" in page.inner_text(".scroll")


def test_styles_switch_live_on_now(page):
    page.wait_for_timeout(1200)                                           # the coarse -> fine reveal finishes
    d = now_stats(page)
    assert d["colour"] == 0 and 2 <= d["distinct"] <= 5 and d["lit"] > 1000                # dither: at most 5 amber levels, a real image
    set_style(page, "duotone")
    t = now_stats(page)
    assert t["colour"] == 0 and t["distinct"] > 40                                          # smooth ramp, no dither
    set_style(page, "color")
    c = now_stats(page)
    assert c["colour"] > 1000                                                               # real colours
    px = page.eval_on_selector(".now .cover canvas", "c => [...c.getContext('2d').getImageData(0, 138, 2, 1).data]")
    assert px[:3] == [255, 176, 0]                                                          # the thin amber frame
    set_style(page, "dither")
    assert now_stats(page)["distinct"] <= 5
    assert page.errors == []


def test_cache_reuses_conversions_and_images(page):
    res = page.evaluate("""async () => {
      const m = await import('/js/dither.js'), u = document.querySelector('.now .cover canvas') && window.amberMock.state.now.cover_url;
      const a = await m.ditherCover(u, 56), b = await m.ditherCover(u, 56);
      const before = m.coverCacheStats(); await m.ditherCover(u, 56); const same = m.coverCacheStats();
      const st = await import('/js/store.js'); st.store.settings.values.display.cover_style = 'duotone';
      const c = await m.ditherCover(u, 56), c2 = await m.ditherCover(u, 56);
      return { same: a === b, stable: JSON.stringify(before) === JSON.stringify(same), otherStyle: c !== a, otherCached: c === c2, bases: m.coverCacheStats().bases };
    }""")
    assert res["same"] and res["stable"] and res["otherStyle"] and res["otherCached"]
    assert res["bases"] <= 48


def test_cache_is_bounded(page):
    n = page.evaluate("""async () => {
      const m = await import('/js/dither.js'), u = window.amberMock.state.now.cover_url;
      for (let i = 0; i < 120; i++) await m.ditherCover(u + '#' + i, 276);
      return m.coverCacheStats().pixels; }""")
    assert n <= 6e6 + 276 * 276


def test_now_and_lists_use_the_one_helper():
    src = {n: (SHELL / "js/screens" / f"{n}.js").read_text() for n in ("now", "browse", "queue")}
    assert "showCover" in src["now"] and "from '../dither.js'" in src["now"]
    for n in ("browse", "queue"):
        assert "ditherCover(" in src[n] and "from '../dither.js'" in src[n]
        assert "getImageData" not in src[n] and "BAYER" not in src[n]
        assert "coverStyle()" in src[n]                                                   # their own cache is keyed by style


def test_list_covers_follow_the_style_live(page):
    page.click("[data-tab=src]")
    page.get_by_text("SPOTIFY").first.click()
    page.wait_for_selector(".brow .cv")
    page.wait_for_timeout(600)
    sel = ".brow .cv"
    before = page.eval_on_selector(sel, STATS)
    assert before["colour"] == 0 and before["distinct"] <= 5
    set_style(page, "color")
    assert page.eval_on_selector(sel, STATS)["colour"] > 100
    assert page.errors == []
