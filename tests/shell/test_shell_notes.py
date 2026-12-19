"""Notes pair (UX2-02, UX2-03): no timed note, inline replacements, queue count / QUEUED tag / IN QUEUE (n) in EN and SV."""
import functools
import http.server
import os
import re
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
SHOTS = os.environ.get("AMBER_NOTES_SHOTS")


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


def open_page(browser, server, query="mock=1&source=spotify"):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.errors = []
    pg.on("console", lambda m: pg.errors.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(6000)
    pg.goto(f"{server}/index.html?{query}")
    pg.wait_for_selector(".now .title")
    return pg


@pytest.fixture()
def page(browser, server):
    pg = open_page(browser, server)
    yield pg
    pg.close()




def shot(pg, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        pg.wait_for_timeout(300)
        pg.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def lang(pg, value):
    pg.evaluate("v => import('/js/i18n.js').then(m => m.setLang ? m.setLang(v) : null)", value)


def go_chill_track(pg, n=2):
    pg.click("[data-tab=src]")
    pg.get_by_text("SPOTIFY").first.click()
    pg.wait_for_selector(".brow")
    pg.wait_for_timeout(350)
    pg.locator(".brow.all", has_text=re.compile("SEE ALL PLAYLISTS|VISA ALLA SPELLISTOR")).first.click()
    pg.locator(".tile", has_text="Chill").first.click()
    pg.wait_for_selector(".bdetail")
    return pg.locator(".brow.br-t").nth(n)


def test_unplayable_row_says_so_in_its_subtitle_and_tap_shows_no_note(page):
    page.evaluate("""() => { const h = window.amberMock.handlers['browse.open'];
      window.amberMock.handlers['browse.open'] = async a => { const p = await h(a); if (p.items) p.items.forEach((i, k) => { if (k === 3 && !i.browsable) i.unplayable = true; }); return p; }; }""")
    row = go_chill_track(page, 3)
    assert "NOT PLAYABLE" in row.inner_text() and row.locator(".plus").count() == 0
    row.click()
    page.wait_for_timeout(400)
    assert page.locator("#note").is_hidden() and page.locator(".sheet").count() == 0
    shot(page, "unplayable")


def test_search_without_a_ready_source_leads_to_the_nas_setup_not_a_note(page):
    page.evaluate("import('/js/screens/browse.js').then(m => { m.CAPS.spotify.ready = false; m.CAPS.youtube.ready = false; })")
    page.click("[data-tab=src]")
    page.click("text=SEARCH")
    page.wait_for_function("document.querySelector('.subhead .title')?.textContent.includes('NAS')")
    page.wait_for_timeout(400)
    assert page.locator("#note").is_hidden()


def test_unset_source_chip_and_usb_row_lead_to_their_screen_without_a_note(page):
    page.click("[data-tab=src]")
    page.click("text=SEARCH")
    page.wait_for_selector(".sfield")
    page.locator(".stog.d").click()
    page.wait_for_selector(".src")
    page.wait_for_timeout(400)
    assert page.locator("#note").is_hidden() and page.locator(".stog").count() == 0


def test_notices_never_vanish_on_a_timer_and_state_repeats_are_dropped(page):
    for text in ("HEADPHONES", "SPEAKERS", "SLEEP TIMER: STOPPED", "QUEUED 10 OF 50", "ADDED 50 TRACKS TO QUEUE", "USB AUDIO CODEC DISCONNECTED"):
        page.evaluate("t => window.amberMock.event('notice', { text: t })", text)
        page.wait_for_timeout(120)
        assert page.locator("#note").is_hidden(), text
    page.evaluate("window.amberMock.event('notice', { text: 'SPOTIFY NOT CONNECTED' })")      # a real problem: persistent error state
    page.wait_for_selector("#note:not([hidden])")
    texts = []
    for _ in range(5):
        page.wait_for_timeout(1000)
        texts.append(page.inner_text("#note") if page.locator("#note").is_visible() else None)
    assert texts == ["SPOTIFY NOT CONNECTED"] * 5            # no timer: neither 3.5 s nor 6 s
    page.click("[data-tab=sys]")                             # the next action clears it
    assert page.locator("#note").is_hidden()


@pytest.mark.parametrize("sv", [False, True])
def test_queue_count_row_tag_and_in_queue_label_after_add_and_double_add(page, sv):
    word_q, word_in, word_tag = ("KÖ", "I KÖN", "I KÖN") if sv else ("QUEUE", "IN QUEUE", "QUEUED")
    if sv:
        page.evaluate("localStorage.setItem('amber.lang', 'sv')")
    qb = lambda: page.locator(".qbtn")  # noqa: E731
    if sv:
        page.click("[data-tab=sys]")
        page.locator(".sysmenu .row").nth(2).click()
        page.wait_for_timeout(350)
        page.locator("[data-key='display.language']").locator("[data-val=sv]").click()
        page.wait_for_timeout(400)
    page.click("[data-tab=now]")
    base = qb().inner_text()
    n0 = int(base.split()[-1]) if base.split()[-1].isdigit() else 0
    assert base.split()[0] == word_q
    row = go_chill_track(page, 2)
    row.locator('.more').click()
    page.wait_for_selector(".sheet")
    page.locator(".sbtn").nth(-1).click()                                   # ADD TO QUEUE
    page.wait_for_selector(".sbtn.done")
    assert page.locator(".sbtn.done").inner_text() == f"{word_in} (1)"
    page.locator(".sbtn.done").click()                                      # a double add is visible
    page.wait_for_function(f"document.querySelector('.sbtn.done').textContent === '{word_in} (2)'")
    shot(page, f"sheet-{'sv' if sv else 'en'}")
    page.locator(".sbtn").nth(-2).click()                                   # PLAY NEXT: its own count
    page.wait_for_function(f"document.querySelectorAll('.sbtn.done').length === 2")
    page.click(".sheet .sx")
    page.wait_for_selector(".sheet", state="detached")
    tag = page.locator(".brow.br-t").nth(2).locator(".qdone")
    assert tag.inner_text() == f"{word_tag} x3"                              # persists on the row
    page.click("[data-tab=now]")
    page.wait_for_function(f"document.querySelector('.qbtn').textContent === '{word_q} {n0 + 3}'")
    assert page.locator("#note").is_hidden() and page.locator("#toast").count() == 0
    shot(page, f"now-{'sv' if sv else 'en'}")
    assert page.errors == []
