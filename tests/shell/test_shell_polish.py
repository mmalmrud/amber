"""UI polish: shared pressed state on every tappable, dim-mode colours that stay amber (mock mode, 960x544)."""
import colorsys
import functools
import http.server
import re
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


@pytest.fixture()
def page(browser, server):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(8000)
    pg.goto(server + "/index.html?mock=1&outputs=extra")
    pg.wait_for_selector(".now .title")
    yield pg
    assert pg.errors == []
    pg.close()


def tab(pg, name):
    pg.click(f"[data-tab={name}]")
    pg.wait_for_timeout(350)


def press_cycle(pg, sel, end="pointerup"):
    """pointerdown puts .pressed on the tappable and a border/line you can see; pointerup / pointercancel takes it off again."""
    loc = pg.locator(sel).first
    loc.dispatch_event("pointerdown")
    assert loc.evaluate("e => e.classList.contains('pressed')"), sel
    lit = loc.evaluate("e => { const c = getComputedStyle(e); return [c.borderTopColor, c.boxShadow]; }")
    assert "rgb(255, 176, 0)" in lit[0] or "rgb(255, 176, 0)" in lit[1], (sel, lit)
    loc.dispatch_event(end)
    assert not loc.evaluate("e => e.classList.contains('pressed')"), (sel, end)


def test_pressed_state_on_now_controls(page):
    for sel in (".transport .tb", ".transport .vb", ".transport .mutebtn", ".transport .qbtn"):
        press_cycle(page, sel)
    press_cycle(page, "[data-tab=src]", "pointercancel")


def test_pressed_state_on_rows_chips_tabs_segments(page):
    tab(page, "sys")
    press_cycle(page, ".sysmenu .row")
    page.locator(".sysmenu .row").nth(2).click()               # SETTINGS display: segmented rows
    page.wait_for_timeout(350)
    press_cycle(page, ".row .seg .btn")
    press_cycle(page, ".row .arr, .row .btn", "pointercancel")


def test_pressed_state_on_dsp_chip_and_sheet_buttons(page):
    tab(page, "dsp")
    press_cycle(page, ".dsp .chip")
    page.click("[data-act=save]")
    page.wait_for_selector(".sheet.top .sfield")
    press_cycle(page, ".sheet.top .sbtn:not(.btok)")
    press_cycle(page, "[data-act=confirm-save]", "pointercancel")


def test_pressed_state_on_list_rows_and_sheet_item(page):
    tab(page, "src")
    page.get_by_text("SPOTIFY").first.click()
    page.wait_for_selector(".brow")
    page.wait_for_timeout(350)
    press_cycle(page, ".brow")
    press_cycle(page, ".brow", "pointercancel")


def test_only_one_pressed_at_a_time(page):
    page.locator(".transport .tb").first.dispatch_event("pointerdown")
    page.locator("[data-tab=src]").dispatch_event("pointerdown")
    assert page.evaluate("document.querySelectorAll('.pressed').length") == 1


def hue(rgb):
    return colorsys.rgb_to_hsv(*(c / 255 for c in rgb))[0] * 360


def parse(color):
    c = color.strip()
    if c.startswith("#"):
        return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))
    return tuple(int(x) for x in re.findall(r"\d+", c)[:3])


@pytest.mark.parametrize("contrast", [False, True])
def test_dim_mode_keeps_amber_hues(page, contrast):
    page.evaluate("c => { if (c) document.documentElement.dataset.contrast = 'high'; document.body.dataset.power = 'dim'; }", contrast)
    page.evaluate("document.getElementById('app').style.setProperty('--dimmask', '.65')")
    for name in ("--a", "--d", "--b", "--hair"):
        raw = page.evaluate(f"getComputedStyle(document.getElementById('app')).getPropertyValue('{name}')")
        rgb = parse(raw)
        dimmed = tuple(round(c * .35) for c in rgb)                     # what the black #dim layer leaves
        lo, hi = (22, 32) if name == "--a" else (10, 20)                # the panel loses red at low levels: dark tokens sit at 12-18 deg (UX2-36 round 2)
        assert lo <= hue(dimmed) <= hi, (name, raw, dimmed, hue(dimmed))
    # the actual painted NOW volume-bar stripe colour (a pixel of the screenshot) is orange, not olive
    page.wait_for_timeout(1300)                                         # the #dim layer fades in over 1 s
    box = page.locator(".volbox").bounding_box()
    page.evaluate("document.querySelector('.volbox i').style.clipPath = 'none'")
    png = page.screenshot(clip=box)
    import base64
    px = page.evaluate("""async b64 => {
      const img = new Image(); img.src = 'data:image/png;base64,' + b64; await img.decode();
      const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
      const x = c.getContext('2d'); x.drawImage(img, 0, 0);
      const out = []; for (let i = 10; i < 150; i++) { const d = x.getImageData(i, 30, 1, 1).data; if (d[0] > 20) out.push([d[0], d[1], d[2]]); }
      return out; }""", base64.b64encode(png).decode())
    assert px
    assert all(10 <= hue(p) <= 32 for p in px[:40]), px[:5]


@pytest.mark.parametrize("contrast", [False, True])
def test_dim_mode_painted_borders_and_outlines_stay_orange(page, contrast):
    """Every border, divider and focus/pressed outline colour that applies in dim mode, as painted (after the #dim layer), is orange, not olive."""
    page.evaluate("c => { if (c) document.documentElement.dataset.contrast = 'high'; document.body.dataset.power = 'dim'; }", contrast)
    page.evaluate("document.getElementById('app').style.setProperty('--dimmask', '.65')")
    page.evaluate("document.querySelector('.transport .tb').classList.add('focus', 'pressed')")
    page.wait_for_timeout(1300)
    seen = {}
    for t in ("now", "src", "sys"):
        tab(page, t)
        for el in page.evaluate("""() => { const out = [];
          for (const e of document.querySelectorAll('#app *')) { const c = getComputedStyle(e);
            for (const [k, w] of [['borderTopColor', 'borderTopWidth'], ['borderLeftColor', 'borderLeftWidth'], ['borderBottomColor', 'borderBottomWidth'],
                                  ['outlineColor', 'outlineWidth']])
              if (parseFloat(c[w]) > 0 && c[k.replace('Color', 'Style')] !== 'none') out.push(c[k]);
            for (const m of c.boxShadow.matchAll(/rgba?\\([^)]*\\)/g)) out.push(m[0]); }
          return out; }"""):
            rgb = parse(el)
            if sum(rgb) > 0 and not (rgb[0] == rgb[1] == rgb[2]):
                seen[el] = tuple(round(c * .35) for c in rgb)
    assert seen
    bad = {k: (v, hue(v)) for k, v in seen.items() if v[0] > 8 and not 10 <= hue(v) <= 32}
    assert not bad, bad


def test_focused_list_row_wanders_and_others_keep_ellipsis(page):
    tab(page, "src")
    page.get_by_text("SPOTIFY").first.click()
    page.wait_for_selector(".brow")
    page.wait_for_timeout(350)
    page.evaluate("""() => { for (const n of document.querySelectorAll('.brow .nm')) n.textContent = 'A very long title that cannot possibly fit in the row of the list at all, really, ' + n.textContent; }""")
    rows = page.locator(".brow")
    rows.nth(1).dispatch_event("pointerdown")
    rows.nth(1).dispatch_event("pointerup")
    page.wait_for_timeout(200)
    assert rows.nth(1).locator(".nm.mq.go").count() == 1
    assert page.evaluate("document.getAnimations().filter(a => a.animationName === 'mq').length") == 1
    rows.nth(2).dispatch_event("pointerdown")
    page.wait_for_timeout(200)
    assert rows.nth(1).locator(".nm.mq").count() == 0 and rows.nth(2).locator(".nm.mq.go").count() == 1
    assert page.evaluate("document.getAnimations().filter(a => a.animationName === 'mq').length") == 1
    # dimmed: nothing wanders
    page.evaluate("document.body.dataset.power = 'dim'")
    page.wait_for_timeout(200)
    assert page.evaluate("document.getAnimations().filter(a => a.animationName === 'mq').length") == 0
    assert rows.nth(2).locator("[data-mqw]").count() == 0 and rows.nth(2).locator(".mq").count() == 0      # unwrapped: the ellipsis is back
    assert rows.nth(2).locator(".nm").evaluate("e => e.scrollWidth > e.clientWidth && getComputedStyle(e).textOverflow === 'ellipsis'")
    page.evaluate("document.body.dataset.power = 'on'")
    page.wait_for_function("document.querySelectorAll('.brow .nm.mq.go').length === 1")      # and wanders again when the display is back on


def test_now_lines_wander_when_long_and_stop_when_dim(page):
    page.evaluate("""() => { const m = window.amberMock; Object.assign(m.state.now, { title: 'A really quite long song title that will certainly not fit at seventy-two pixels', artist: 'An artist with an extraordinarily long name that needs a lot of room to show', album: 'An album title that is also far too long for one line of this display panel' }); m.push?.(); }""")
    page.wait_for_function("document.querySelectorAll('.now .mq.go').length === 2", timeout=8000)   # title and artist; the album line wraps (UX2-21)
    assert page.evaluate("document.getAnimations().filter(a => a.animationName === 'mq').length") == 2
    page.evaluate("document.body.dataset.power = 'dim'")
    page.wait_for_timeout(300)
    assert page.evaluate("document.getAnimations().filter(a => a.animationName === 'mq').length") == 0


def test_marquee_cost_every_row_vs_one(page):
    """Measure: every overflowing row scrolling at once vs the chosen one-row policy (animation count and main-thread task time over 3 s)."""
    tab(page, "src")
    page.get_by_text("SPOTIFY").first.click()
    page.wait_for_selector(".brow")
    page.wait_for_timeout(350)
    page.evaluate("""() => { for (const n of document.querySelectorAll('.brow .nm')) n.textContent = 'A very long title that cannot possibly fit in the row of the list at all, really, ' + n.textContent; }""")
    page.locator(".brow").nth(1).dispatch_event("pointerdown")
    page.wait_for_timeout(300)
    cdp = page.context.new_cdp_session(page)
    cdp.send("Performance.enable")

    def task_time():
        m = {x["name"]: x["value"] for x in cdp.send("Performance.getMetrics")["metrics"]}
        return m["TaskDuration"]
    t0 = task_time(); page.wait_for_timeout(3000); one = task_time() - t0
    n_one = page.evaluate("document.getAnimations().filter(a => a.animationName === 'mq').length")
    page.evaluate("""() => { for (const e of document.querySelectorAll('.brow .nm')) { e.classList.add('mq', 'go'); const sp = document.createElement('span'); sp.append(...e.childNodes); e.append(sp); e.style.setProperty('--dx', '-400px'); e.style.setProperty('--dur', '12s'); } }""")
    page.wait_for_timeout(300)
    n_all = page.evaluate("document.getAnimations().filter(a => a.animationName === 'mq').length")
    t0 = task_time(); page.wait_for_timeout(3000); allr = task_time() - t0
    print(f"marquee cost: one row {n_one} animation, {one:.3f}s main-thread task time per 3 s; all rows {n_all} animations, {allr:.3f}s")
    assert n_one == 1 and n_all > n_one
    assert allr < 0.5 and one < 0.5      # loose ceiling (10 % of one core over 3 s); measured about 0.01 s


def test_queue_row_wanders_when_touched(page, server):
    page.goto(server + "/index.html?mock=1&source=spotify")
    page.wait_for_selector(".now .title")
    page.click(".transport .qbtn")
    page.wait_for_timeout(350)
    page.wait_for_selector(".qrow")
    page.evaluate("""() => { for (const n of document.querySelectorAll('.qrow .nm')) n.textContent = 'A very long queue entry that cannot possibly fit in the row of the list, ' + n.textContent; }""")
    page.locator(".qrow").nth(1).dispatch_event("pointerdown")
    page.wait_for_function("document.querySelectorAll('.qrow .nm.mq.go').length === 1")
    assert page.locator(".qrow").nth(1).locator(".nm.mq.go").count() == 1
