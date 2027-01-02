"""No-cover placeholder is the Amber logo (five letter tiles, double rules), drawn through the amber mapping; real covers are unaffected. The Bluetooth source shows the same logo (UX2-41)."""
import pytest

from test_shell_cover import page, browser, server, STATS, ROOT, SHELL  # noqa: F401

PIX = "async ([g, x, y]) => { const m = await import('/js/dither.js'); const c = await m.ditherCover(null, g); const d = c.getContext('2d').getImageData(x, y, 1, 1).data; return [c.isPlaceholder, d[0], d[1], d[2]]; }"


def test_placeholder_is_the_logo_at_both_sizes(page):
    for g in (276, 132):
        k = g / 276
        stats = page.evaluate("async g => { const c = await (await import('/js/dither.js')).ditherCover(null, g); document.body.append(c); c.id = 'ph'; return 1; }", g)
        s = page.eval_on_selector("#ph", STATS)
        page.evaluate("document.getElementById('ph').remove()")
        assert s["colour"] == 0 and 2 <= s["distinct"] <= 5          # black -> amber ramp only, a handful of levels, not a photo
        isph, r, gg, b = page.evaluate(PIX, [g, int(30 * k), int(138 * k)])    # inside tile 1's letter band: lit amber
        assert isph is True
        # the band across the tiles is bright where the plain vinyl placeholder was a smooth gradient; and the corners stay black
        corner = page.evaluate(PIX, [g, 2, 2])
        assert corner[1:] == [0, 0, 0]
        dot = page.evaluate(PIX, [g, int(18 * k), int(32 * k)])               # where the indicator dots used to be: black
        assert dot[1:] == [0, 0, 0]


def test_placeholder_row_of_tiles_and_rules(page):
    # tiles 0, 2, 4 are filled (dim amber inside), 1 and 3 are black inside; outlines and rules are lit
    def at(x, y):
        return page.evaluate(PIX, [276, x, y])[1]
    assert at(20, 156) > 0 and at(70, 156) == 0 and at(120, 156) > 0 and at(170, 156) == 0 and at(220, 156) > 0
    assert at(100, 105) > 0 and at(100, 170) > 0                                   # double rules above and below
    assert at(138, 200) == 0                                                      # nothing under the logo


def test_now_shows_logo_for_a_no_cover_track_and_real_covers_are_unchanged(page):
    page.wait_for_timeout(1200)
    first = page.eval_on_selector(".now .cover canvas", STATS)
    ph = page.evaluate("""async () => { const m = await import('/js/dither.js'); const c = document.createElement('canvas'); c.width = c.height = 276;
      m.showCover(c, '', false); await new Promise(r => setTimeout(r, 300)); const d = c.getContext('2d').getImageData(0, 0, 276, 276).data; let lit = 0;
      for (let i = 0; i < d.length; i += 4) if (d[i] + d[i + 1]) lit++; return lit; }""")
    assert 3000 < ph < 20000                                                       # a logo, not a full-frame vinyl pattern
    assert first["distinct"] >= 2
    real = page.evaluate("""async () => { const m = await import('/js/dither.js'); const s = document.createElement('canvas'); s.width = s.height = 64;
      const g = s.getContext('2d'); const gr = g.createLinearGradient(0, 0, 64, 64); gr.addColorStop(0, '#222'); gr.addColorStop(1, '#ccc'); g.fillStyle = gr; g.fillRect(0, 0, 64, 64);
      const c = await m.ditherCover(s.toDataURL(), 64); return [c.isPlaceholder, c.width]; }""")
    assert real == [False, 64]
    assert page.errors == []


def test_phone_placeholder_is_gone_and_bluetooth_uses_the_logo(page):
    """UX2-41: the Bluetooth no-cover art is the Amber tile logo, pixel-identical to the normal placeholder."""
    assert "phonePlaceholder" not in (SHELL / "js/dither.js").read_text()
    same = page.evaluate("""async () => { const m = await import('/js/dither.js'); const px = async kind => { const c = document.createElement('canvas'); c.width = c.height = 276;
        m.showCover(c, '', false, kind); await new Promise(r => setTimeout(r, 700)); return Array.from(c.getContext('2d').getImageData(0, 0, 276, 276).data).join(); };
      return (await px('phone')) === (await px(undefined)); }""")
    assert same


def test_bluetooth_now_screen_shows_the_logo_tiles(page):
    page.goto(page.url.split("?")[0] + "?mock=1&source=bluetooth")
    page.wait_for_selector(".now .cover canvas")
    page.wait_for_timeout(900)
    # the logo has lit pixels in the tile band (y 116-160 of 276) and nothing in the top 90 px; the old phone drawing filled the top
    r = page.evaluate("""() => { const c = document.querySelector('.now .cover canvas'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let top = 0, band = 0;
      for (let y = 0; y < c.height; y++) for (let x = 0; x < c.width; x++) if (d[(y * c.width + x) * 4] > 60) { if (y < 90) top++; else if (y >= 116 && y < 160) band++; }
      return [top, band]; }""")
    assert r[0] == 0 and r[1] > 500, r


def test_letter_strokes_survive_at_list_thumbnail_size(page):
    # the M tile (outlined, black inside) at 132 px: the glyph interior (inside the 1 px tile outline) must keep plenty of lit pixels
    n = page.evaluate("""async () => { const c = await (await import('/js/dither.js')).ditherCover(null, 132), k = 132 / 276;
      const x0 = Math.round(70 * k), x1 = Math.round(106 * k), y0 = Math.round(120 * k), y1 = Math.round(156 * k);
      const d = c.getContext('2d').getImageData(x0, y0, x1 - x0, y1 - y0).data; let lit = 0;
      for (let i = 0; i < d.length; i += 4) if (d[i] > 150) lit++; return lit; }""")
    assert n >= 60


# Device bug: the panel had display.cover_style = "color", where level() draws the source as is, so the greyscale logo showed black and white.
GREY_PIXELS = """async ([style, entry]) => {
  const st = await import('/js/store.js'); st.store.settings.values.display.cover_style = style; st.store.notify('settings');
  const m = await import('/js/dither.js'); let c;
  if (entry === 'list') c = await m.ditherCover(null, 132);
  else if (entry === 'list-bad-url') c = await m.ditherCover('/nope-404.png', 132);
  else { c = document.createElement('canvas'); c.width = c.height = 276; m.showCover(c, entry === 'now-bad-url' ? '/nope-404.png' : '', false, entry === 'now-phone' ? 'phone' : undefined); await new Promise(r => setTimeout(r, 700)); }
  const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let lit = 0, bad = 0;
  for (let i = 0; i < d.length; i += 4) if (d[i] + d[i + 1] + d[i + 2] > 0) { lit++; if (!(d[i] > d[i + 2] && d[i + 1] > d[i + 2])) bad++; }
  return [lit, bad]; }"""


@pytest.mark.parametrize("style", ["dither", "duotone", "color"])
@pytest.mark.parametrize("entry", ["list", "list-bad-url", "now", "now-bad-url", "now-phone"])
def test_placeholder_is_amber_in_every_style_and_entry_point(page, style, entry):
    lit, bad = page.evaluate(GREY_PIXELS, [style, entry])
    assert lit > 500
    assert bad == 0                                   # every lit pixel amber (R > B and G > B), none grey or white

