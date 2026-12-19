"""UX2-08/09/10: the apply sub-menu note wraps, one name (SETTINGS / INSTÄLLNINGAR) for the source-row button, and the Swedish leftovers
(mixed CLIP/KLIPP, 'backend', LOUDNESS, SEE ALL <name>, RECORDED) are gone."""
import functools
import http.server
import json
import re
import threading
from pathlib import Path

import pytest
from test_i18n import pairs

ROOT = Path(__file__).resolve().parents[2]
SV = dict(pairs())

# ------------------------------------------------------------------------------------------------ the table


def test_swedish_wording_fixed():
    assert SV["SETTINGS"] == "INSTÄLLNINGAR"
    assert SV["SEE ALL RECENT"] == "VISA ALLA SENAST SPELADE"
    assert SV["SEE ALL PLAYLISTS"] == "VISA ALLA SPELLISTOR" and SV["SEE ALL SAVED ALBUMS"] == "VISA ALLA SPARADE ALBUM"
    assert SV["QUEUED BY YOU"] == "TILLAGD AV DIG"
    assert SV["Headphone volume cap"] == "Hörlursvolymens tak"
    assert SV["FORMAT & LIMITS"] == "FORMAT & GRÄNSVÄRDEN" and SV["FORMAT · LIMITS"] == "FORMAT · GRÄNSVÄRDEN"
    assert SV["RESTART PLAYER"] == "STARTA OM LJUDSPELAREN" and SV["RESTART PLAYER?"] == "STARTA OM LJUDSPELAREN?"


def test_no_english_words_left_in_swedish_values():
    bad = {k: v for k, v in SV.items() if re.search(r"\b(CLIP|BACKEND|LOUDNESS|RECORDED)\b", v, re.I)}
    assert not bad, bad
    assert SV["CLIP"] == "KLIPP" and SV["CLIP: NONE"].startswith("KLIPP") and SV["CLIP: {n} · LAST {ago}"].startswith("KLIPP")
    assert SV["RESET CLIP"] == "NOLLSTÄLL KLIPP"


def test_one_name_for_the_settings_button():
    for f in ("src", "spotify_settings", "youtube_settings", "nas", "usb", "bluetooth"):
        for line in (ROOT / f"shell/js/screens/{f}.js").read_text().split("\n"):
            if "//" in line and f != "bluetooth":
                assert not re.search(r"> EDIT|an EDIT button|\(EDIT|its EDIT|before EDIT|\(EDIT adds", line.split("//", 1)[1]), (f, line)


# ------------------------------------------------------------------------------------------------ in the browser
pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402


@pytest.fixture(scope="module")
def server():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT / "shell"))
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


def make_page(browser, server, lang):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(8000)
    pg.goto(server + "/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    pg.click("[data-tab=sys]")
    pg.locator(".sysmenu .row").nth(4).click()
    pg.locator(f"[data-key='display.language'] [data-val={lang}]").click()
    pg.wait_for_timeout(400)
    return pg


@pytest.fixture(params=["en", "sv"])
def page(request, browser, server):
    pg = make_page(browser, server, request.param)
    pg.lang = request.param
    yield pg
    assert pg.errors == []
    pg.close()


def apply_keys():
    sch = json.loads((ROOT / "config/schema.json").read_text())["keys"]
    return [k for k, v in sch.items() if v.get("apply") not in (None, "live") and v.get("ui", True)]


NOTE = """() => { const n = document.querySelector('[data-role=apply-text]'), r = n.getBoundingClientRect(), lh = parseFloat(getComputedStyle(n).lineHeight) || 24;
  const btn = [...document.querySelectorAll('.applymenu .btn')].map(b => b.getBoundingClientRect().bottom);
  return { over: n.scrollWidth > n.clientWidth + 1, lines: Math.round(r.height / lh), right: r.right, bottom: Math.max(...btn), ws: getComputedStyle(n).whiteSpace }; }"""


def test_apply_note_wraps_in_every_apply_menu(page):
    for k in apply_keys():
        page.evaluate("k => import('/js/screens/apply.js').then(m => m.openApply(k))", k)
        page.wait_for_selector("[data-role=apply-text]")
        r = page.evaluate(NOTE)
        assert r["ws"] == "normal" and not r["over"] and r["right"] <= 960 and r["bottom"] <= 544, (k, r)
        # a text three times as long (the longest Swedish wording plus margin) wraps onto at most 3 lines, nothing clipped, APPLY still on screen
        page.evaluate("() => { const n = document.querySelector('[data-role=apply-text]'); n.textContent = (n.textContent + ' ').repeat(2) + n.textContent; }")
        r = page.evaluate(NOTE)
        assert not r["over"] and 2 <= r["lines"] <= 3 and r["right"] <= 960 and r["bottom"] <= 544, (k, r)


def test_source_button_has_one_name(page):
    page.click("[data-tab=src]")
    page.wait_for_selector(".srow .edit")
    want = "INSTÄLLNINGAR" if page.lang == "sv" else "SETTINGS"
    texts = page.locator(".srow .edit").all_inner_texts()
    assert texts and set(texts) == {want}, texts
    clipped = page.evaluate("() => [...document.querySelectorAll('.srow .edit')].filter(b => b.scrollWidth > b.clientWidth + 1).length")
    assert clipped == 0
    page.locator(".srow .edit").nth(1).click()          # Spotify settings: the page title says the same word
    page.wait_for_timeout(300)
    assert want in page.inner_text(".subhead .title").upper() or page.lang == "en"
    assert "ÄNDRA" not in page.inner_text("#view").upper()


def test_now_and_dsp_texts(page):
    assert "RECORDED" not in page.inner_text("#view").upper()
    page.click("[data-tab=dsp]")
    page.wait_for_timeout(300)
    txt = page.inner_text("#view").upper()
    if page.lang == "sv":
        assert "CLIP" not in re.sub(r"[^A-Z ]", " ", txt).split() and "KLIPP" in txt


def test_see_all_recent_in_swedish(page):
    page.click("[data-tab=src]")
    page.locator(".srow .row").nth(1).click()           # Spotify home
    page.wait_for_timeout(1200)
    txt = page.inner_text("#view").upper()
    if page.lang == "sv":
        assert "VISA ALLA SENAST SPELADE" in txt and "VISA ALLA SENAST\n" not in txt
    else:
        assert "SEE ALL RECENT" in txt
