"""UX2-36: whatever is painted in the dimmed state keeps the amber hue (orange, 22-32 deg), not just the CSS colour tokens.
Canvas art (the dithered cover / logo placeholder), glows and fills use fixed 34-41 deg ambers that read olive green once the black #dim layer darkens them."""
import colorsys
import collections
import functools
import http.server
import threading
from io import BytesIO
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from PIL import Image  # noqa: E402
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
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    yield pg
    pg.close()


def hue(px):
    return colorsys.rgb_to_hsv(*(c / 255 for c in px))[0] * 360


def dim(pg, mask):
    pg.evaluate("m => { document.getElementById('app').style.setProperty('--dimmask', m); document.body.dataset.power = 'dim'; }", mask)
    pg.wait_for_timeout(1300)                                  # #dim fades in over 1 s


def off_hue(pg, clip=None, floor=10):
    img = Image.open(BytesIO(pg.screenshot(clip=clip))).convert("RGB")
    bad = collections.Counter()
    for px in img.getdata():
        if max(px) >= floor and not px[0] == px[1] == px[2]:
            if not (px[0] > px[1] >= px[2] and 8 <= hue(px) <= 34):
                bad[px] += 1
    return bad


@pytest.mark.parametrize("mask", ["0.65", "0.9", "0.5"])
def test_dimmed_now_screen_has_no_olive_pixels(page, mask):
    """Every painted pixel (cover art, bars, text, glow) of the dimmed NOW screen is orange."""
    dim(page, mask)
    bad = off_hue(page)
    assert not bad, bad.most_common(6)


@pytest.mark.parametrize("tabname", ["src", "dsp", "sys"])
def test_dimmed_tabs_have_no_olive_pixels(page, tabname):
    page.click(f"[data-tab={tabname}]")
    page.wait_for_timeout(400)
    dim(page, "0.65")
    bad = off_hue(page)
    assert not bad, bad.most_common(6)


def test_filter_applies_to_dimmed_cover_only(page):
    """The hue shift is for the dimmed state only: undimmed the cover canvas has no filter and keeps the 41 deg ramp."""
    sel = "document.querySelector('.cover canvas')"
    assert page.evaluate(f"getComputedStyle({sel}).filter") == "none"
    img = Image.open(BytesIO(page.screenshot(clip={"x": 24, "y": 90, "width": 280, "height": 280}))).convert("RGB")
    assert any(35 <= hue(p) <= 45 for p in img.getdata() if max(p) > 150)
    dim(page, "0.65")
    assert "dimhue" in page.evaluate(f"getComputedStyle({sel}).filter")
    page.evaluate("document.body.dataset.power = 'on'")
    assert page.evaluate(f"getComputedStyle({sel}).filter") == "none"


def test_dark_shades_are_red_heavy(page):
    """UX2-36 round 2: the dimmed dark shades the user saw green on the panel (unselected tab border, volume meter fill, source chip border) sit at <= 20 deg."""
    page.evaluate("document.querySelector('.volbox i').style.clipPath = 'none'")
    dim(page, "0.65")
    img = Image.open(BytesIO(page.screenshot())).convert("RGB")

    def edge(sel, dx, dy):
        b = page.locator(sel).first.bounding_box()
        return img.getpixel((int(b["x"] + dx), int(b["y"] + dy)))
    samples = {"tab border": edge("[data-tab=src]", 1, 30), "chip border": edge(".now .srcbadge", 1, 8), "volume fill": None}
    b = page.locator(".volbox").bounding_box()
    fill = [img.getpixel((int(b["x"]) + x, int(b["y"] + 32))) for x in range(4, 60)]
    fill = [p for p in fill if max(p) > 10]
    assert fill
    samples["volume fill"] = min(fill, key=hue)
    samples["volume fill hi"] = max(fill, key=hue)
    for name, px in samples.items():
        if px and max(px) > 10:
            assert hue(px) <= 20, (name, px, hue(px))


def test_dimmed_bluetooth_logo_has_no_olive_pixels(page, server):
    """UX2-41: the Bluetooth NOW screen shows the Amber logo; dimmed it stays orange too."""
    page.goto(f"{server}/index.html?mock=1&source=bluetooth")
    page.wait_for_selector(".now .cover canvas")
    page.wait_for_timeout(900)
    dim(page, "0.65")
    bad = off_hue(page)
    assert not bad, bad.most_common(6)
