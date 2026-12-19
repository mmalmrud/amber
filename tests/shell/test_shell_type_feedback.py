"""Type scale (five sizes as CSS variables) and action feedback (in-place queue cue, NOW volume readout), in mock mode at 960x544."""
import functools
import http.server
import re
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
SIZES = {22, 26, 32, 44, 72}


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


def set_language(pg, value):
    tab(pg, "sys")
    pg.locator(".sysmenu .row").nth(4).click()
    pg.wait_for_timeout(350)
    pg.locator("[data-key='display.language']").locator(f"[data-val={value}]").click()
    pg.wait_for_timeout(400)


# ------------------------------------------------------------------------------------------------ type scale

def test_css_uses_only_the_scale_variables():
    base = (SHELL / "css/base.css").read_text()
    m = re.search(r"--fs-s:(\d+)px;--fs-m:(\d+)px;--fs-l:(\d+)px;--fs-xl:(\d+)px;--fs-hero:(\d+)px", base)
    assert m and {int(x) for x in m.groups()} == SIZES
    for f in ("css/base.css", "css/screens.css"):
        css = (SHELL / f).read_text()
        raw = re.findall(r"font-size:\s*\d+px", css)
        assert not raw, f"{f}: font-size outside the scale: {raw}"
        assert not re.search(r"font:\s*\d+px", css)
    for f in (SHELL / "js").rglob("*.js"):
        assert not re.search(r"font-size:\s*\d+px", f.read_text()), f


SIZES_JS = """() => { const out = {}; const w = document.createTreeWalker(document.getElementById('view'), NodeFilter.SHOW_TEXT);
  for (let n; (n = w.nextNode());) { if (!n.textContent.trim()) continue; const e = n.parentElement; if (!e.offsetParent && e.tagName !== 'BODY') continue;
    const fs = parseFloat(getComputedStyle(e).fontSize); (out[fs] = out[fs] || []).push(n.textContent.trim().slice(0, 20)); }
  return out; }"""
FIT_JS = "() => { const v = document.getElementById('view').firstElementChild; return [v.scrollHeight, v.clientHeight]; }"


@pytest.mark.parametrize("lang", ["en", "sv"])
def test_every_screen_uses_only_the_five_sizes_and_src_fits(page, lang):
    set_language(page, lang)
    seen = set()
    for name in ("now", "src", "dsp", "sys"):
        tab(page, name)
        sizes = page.evaluate(SIZES_JS)
        bad = {k: v[:3] for k, v in sizes.items() if int(float(k)) not in SIZES}
        assert not bad, f"{lang} {name}: {bad}"
        seen |= {int(float(k)) for k in sizes}
        if name == "src":
            sh, ch = page.evaluate(FIT_JS)
            assert sh <= ch, f"SRC does not fit in {lang}: {sh} > {ch}"
    assert min(seen) >= 22
    tab(page, "now")
    assert float(page.evaluate("parseFloat(getComputedStyle(document.querySelector('.now .title')).fontSize)")) == 72                    # NOW's title keeps 72 px


# ------------------------------------------------------------------------------------------------ feedback

def open_chill_sheet(page):
    tab(page, "src")
    page.get_by_text("SPOTIFY").first.click()
    page.wait_for_selector(".brow")
    page.wait_for_timeout(350)
    page.locator(".brow.all", has_text=re.compile("SEE ALL PLAYLISTS|VISA ALLA SPELLISTOR")).first.click()
    page.locator(".tile", has_text="Chill").first.click()
    page.wait_for_selector(".bdetail")
    page.locator(".brow.br-t").nth(2).locator(".more").click()
    page.wait_for_selector(".sheet")


def test_no_toast_element_after_dsp_preset_and_source_select(page):
    tab(page, "dsp")
    page.locator("[data-preset]").nth(1).click()
    page.wait_for_timeout(300)
    assert page.locator("#toast").count() == 0 and page.evaluate("document.getElementById('note').hidden")
    tab(page, "src")
    page.locator(".srow .row").nth(2).click()
    page.wait_for_timeout(300)
    assert page.locator("#toast").count() == 0


@pytest.mark.parametrize("lang,word", [("en", "IN QUEUE (1)"), ("sv", "I KÖN (1)")])
def test_add_to_queue_cue_is_on_the_pressed_sheet_button(page, lang, word):
    import os
    set_language(page, lang)
    open_chill_sheet(page)
    btn = page.locator(".sbtn").nth(3)
    d = os.environ.get("AMBER_SHOTS")
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(d) / f"queue-cue-before-{lang}.png"))
    btn.click()
    page.wait_for_function("document.querySelector('.sbtn.done')")
    assert page.locator(".sbtn.done").inner_text() == word and page.locator("#toast").count() == 0
    assert page.evaluate("document.getElementById('note').hidden")
    if d:
        page.screenshot(path=str(Path(d) / f"queue-cue-after-{lang}.png"))
    page.click(".sheet .sx")
    page.wait_for_selector(".sheet", state="detached")


@pytest.mark.parametrize("name", ["now", "src", "dsp", "sys"])
def test_volume_change_is_visible_on_every_screen_and_fades(page, name):
    """NOW's volume bar is a permanent readout; on the other screens the top-bar chip (#st-vol, VOL <dB>) shows while the volume changes and goes after 1.5 s."""
    tab(page, name)
    page.evaluate("window.amberMock.event('volume', {})")
    page.wait_for_selector("#st-vol:not([hidden])")
    assert "dB" in page.inner_text("#st-vol") or "MUTE" in page.inner_text("#st-vol")
    page.wait_for_selector("#st-vol", state="hidden", timeout=4000)
