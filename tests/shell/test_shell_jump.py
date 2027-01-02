"""NOW > jump to the playing album / artist (UX2-22): Spotify and NAS open that page in browse, BACK returns to NOW, YouTube has no jump and no affordance,
the lines are >= 56 px, reachable by the encoder, and the NOW layout (transport band ends at 944 px) holds. EN and SV, mock mode."""
import functools
import http.server
import os
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
LANGS = ("en", "sv")
GO = {"en": ("GO TO ARTIST", "GO TO ALBUM"), "sv": ("GÅ TILL ARTIST", "GÅ TILL ALBUM")}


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
def open_now(browser, server):
    pages = []

    def make(query="source=spotify", lang="en"):
        pg = browser.new_page(viewport={"width": 960, "height": 544})
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.set_default_timeout(6000)
        pg.goto(f"{server}/index.html?mock=1&{query}")
        pg.wait_for_selector(".now .title")
        if lang == "sv":
            mock(pg, "m.settings.values.display.language = 'sv'; m.pushSettings();")
        pg.wait_for_timeout(500)
        pages.append(pg)
        return pg

    yield make
    for pg in pages:
        assert pg.errors == []
        pg.close()


def mock(pg, js):
    return pg.evaluate("() => { const m = window.amberMock; " + js + " }")


def encoder(pg, name, **data):
    pg.evaluate("([n, d]) => window.amberMock.event(n, d)", [name, data])


def shot(pg, name):
    d = os.environ.get("AMBER_SHOTS")
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(Path(d) / f"{name}.png"))


def play_nas(pg, uri="nas:album:fileserver:Miles%20Davis:Kind%20of%20Blue"):
    mock(pg, f"m.handlers['browse.play']({{ uri: '{uri}', action: 'now' }});")
    pg.wait_for_function("document.querySelector('.now .artist').textContent.includes('MILES') && document.querySelector('.now .artist').classList.contains('jump')")
    pg.wait_for_timeout(300)


def on_now(pg):
    return pg.locator(".now").count() == 1 and pg.locator(".br").count() == 0


def crumb(pg):
    pg.wait_for_selector(".br")
    pg.wait_for_timeout(350)
    return pg.locator(".br .crumb").inner_text().upper()


def back(pg):
    pg.click(".br .bk")
    pg.wait_for_selector(".now .title")
    pg.wait_for_timeout(350)


@pytest.mark.parametrize("lang", LANGS)
def test_spotify_album_and_artist_jump_and_back_returns_to_now(open_now, lang):
    pg = open_now("source=spotify", lang)
    ga, gb = GO[lang]
    assert pg.locator(".artist.jump").get_attribute("aria-label") == ga and pg.locator(".album.jump").get_attribute("aria-label") == gb
    shot(pg, f"after-now-spotify-{lang}")
    pg.click(".album.jump")
    assert "KIND OF BLUE" in crumb(pg)
    back(pg)
    assert on_now(pg)
    pg.click(".artist.jump")
    assert "MILES DAVIS" in crumb(pg)
    shot(pg, f"after-artist-page-{lang}")
    back(pg)
    assert on_now(pg) and pg.locator(".transport").count() == 1


def test_src_after_a_jump_does_not_resume_the_jumped_page(open_now):
    pg = open_now("source=spotify")
    pg.click(".album.jump")
    crumb(pg)
    pg.click("[data-tab=src]")
    pg.wait_for_selector(".srow")
    pg.wait_for_timeout(350)
    pg.locator(".srow", has_text="SPOTIFY").first.click()
    pg.wait_for_selector(".br")
    pg.wait_for_timeout(350)
    assert crumb(pg) == "SRC > SPOTIFY"                                      # the source root, not the album
    pg.click(".br .bk")
    pg.wait_for_selector(".srow")                                            # and its BACK goes to SRC as before


@pytest.mark.parametrize("lang", LANGS)
def test_nas_album_and_artist_jump(open_now, lang):
    pg = open_now("nas=1", lang)
    play_nas(pg)
    pg.wait_for_function("document.querySelector('.now .album').classList.contains('jump')")
    shot(pg, f"after-now-nas-{lang}")
    pg.click(".album.jump")
    assert "KIND OF BLUE" in crumb(pg) and pg.locator(".brow").count() >= 5
    back(pg)
    assert on_now(pg)
    pg.click(".artist.jump")
    assert "MILES DAVIS" in crumb(pg)
    back(pg)
    assert on_now(pg)


def test_youtube_has_no_jump_and_no_affordance(open_now):
    pg = open_now("source=youtube")
    mock(pg, "m.handlers['browse.play']({ uri: 'youtube:video:mockvid0001', action: 'now' });")
    pg.wait_for_function("document.querySelector('.now .srcbadge').textContent === 'YOUTUBE'")
    pg.wait_for_timeout(300)
    assert pg.locator(".jump").count() == 0 and pg.locator(".artist[role=button]").count() == 0
    pg.click(".artist")
    pg.wait_for_timeout(300)
    assert on_now(pg)
    encoder(pg, "encoder_long")
    pg.wait_for_timeout(100)
    assert pg.locator(".artist.focus, .album.focus").count() == 0 and pg.locator(".now .focus").count() == 1


def test_no_target_means_a_plain_line(open_now):
    pg = open_now("source=spotify")
    mock(pg, "m.state.now.artist_uri = null; m.state.now.album_uri = null; m.push();")
    pg.wait_for_function("!document.querySelector('.now .artist').classList.contains('jump')")
    assert pg.locator(".jump").count() == 0
    mock(pg, "m.state.now.source = 'usb'; m.push();")
    pg.wait_for_timeout(200)
    assert pg.locator(".jump").count() == 0


@pytest.mark.parametrize("lang", LANGS)
def test_hit_areas_and_layout(open_now, lang):
    pg = open_now("source=spotify", lang)
    for sel in (".artist.jump", ".album.jump"):
        assert pg.locator(sel).bounding_box()["height"] >= 56
    tb = pg.locator(".transport").bounding_box()
    assert tb["x"] + tb["width"] <= 944 and tb["y"] + tb["height"] <= 544
    # a long album still stops short of the seek bar and the artist line stays above it
    mock(pg, "m.state.now.album = 'A VERY LONG ALBUM NAME '.repeat(12); m.push();")
    pg.wait_for_timeout(500)
    album, pgb, art = (pg.locator(s).bounding_box() for s in (".album", ".pg", ".artist"))
    assert album["y"] + album["height"] <= pgb["y"] + 1 and art["y"] + art["height"] <= album["y"] + 1
    assert pgb["y"] + pgb["height"] <= tb["y"]
    shot(pg, f"after-now-long-album-{lang}")


@pytest.mark.parametrize("lang", LANGS)
def test_encoder_reaches_both_lines_and_long_press_returns_to_now(open_now, lang):
    pg = open_now("source=spotify", lang)
    encoder(pg, "encoder_long")                                              # on NOW a long-press enters NAV: the cursor is on the first item = the artist line
    pg.wait_for_selector(".artist.jump.focus")
    encoder(pg, "encoder", delta=1)
    pg.wait_for_selector(".album.jump.focus")
    encoder(pg, "encoder", delta=1)
    assert pg.locator(".album.focus").count() == 0                          # the next item is the transport
    encoder(pg, "encoder", delta=-1)
    encoder(pg, "encoder_push")                                              # a push opens the album page
    assert "KIND OF BLUE" in crumb(pg)
    encoder(pg, "encoder_long")                                              # long-press: back to NOW
    pg.wait_for_selector(".now .title")
    pg.wait_for_timeout(350)
    assert on_now(pg)


def test_encoder_nas(open_now):
    pg = open_now("nas=1")
    play_nas(pg)
    encoder(pg, "encoder_long")
    pg.wait_for_selector(".artist.jump.focus")
    encoder(pg, "encoder_push")
    assert "MILES DAVIS" in crumb(pg)
    back(pg)
    assert on_now(pg)


def test_youtube_screenshot(open_now):
    pg = open_now("source=youtube")
    mock(pg, "m.handlers['browse.play']({ uri: 'youtube:video:mockvid0001', action: 'now' });")
    pg.wait_for_function("document.querySelector('.now .srcbadge').textContent === 'YOUTUBE'")
    shot(pg, "after-now-youtube-en")


# ---- GO TO ALBUM in the queue sheet
def open_queue(pg):
    pg.click(".qbtn")
    pg.wait_for_selector(".qcur")
    pg.wait_for_timeout(450)


@pytest.mark.parametrize("lang", LANGS)
def test_queue_sheet_go_to_album_nas_row_and_playing_row(open_now, lang):
    pg = open_now("nas=1", lang)
    mock(pg, "m.handlers['browse.play']({ uri: 'nas:album:fileserver:Miles%20Davis:Kind%20of%20Blue', action: 'now' });")
    pg.wait_for_function("document.querySelector('.now .album').classList.contains('jump')")
    open_queue(pg)
    label = "GÅ TILL ALBUM" if lang == "sv" else "GO TO ALBUM"
    pg.locator(".qrow").first.click()                                        # an up-next row
    pg.wait_for_selector(".sheet")
    assert label in [b.inner_text() for b in pg.locator(".sheet .sbtn").all()]
    shot(pg, f"after-queue-sheet-nas-{lang}")
    pg.locator(".sheet .sbtn", has_text=label).click()
    assert "KIND OF BLUE" in crumb(pg)
    back(pg)
    assert on_now(pg)                                                       # BACK returns to NOW, not to the queue
    open_queue(pg)
    pg.click(".qcur")                                                       # the playing row too
    pg.wait_for_selector(".sheet")
    pg.locator(".sheet .sbtn", has_text=label).click()
    assert "KIND OF BLUE" in crumb(pg)


def test_queue_sheet_go_to_album_spotify_playing_row_only_and_encoder(open_now):
    pg = open_now("source=spotify")
    open_queue(pg)
    pg.click(".qcur")
    pg.wait_for_selector(".sheet")
    assert [b.inner_text() for b in pg.locator(".sheet .sbtn").all()] == ["GO TO ALBUM"]
    pg.click(".sheet .sx")
    pg.wait_for_timeout(200)
    pg.locator(".qrow").first.click()                                        # an up-next Spotify row has no album uri: no GO TO ALBUM
    pg.wait_for_selector(".sheet")
    assert "GO TO ALBUM" not in [b.inner_text() for b in pg.locator(".sheet .sbtn").all()]
    pg.click(".sheet .sx")
    pg.wait_for_timeout(200)
    encoder(pg, "encoder_push")                                              # a push enters NAV on the first up-next row; the playing row is the item before it
    pg.wait_for_selector(".qrow.focus")
    encoder(pg, "encoder", delta=-1)
    pg.wait_for_selector(".qcur.focus")
    encoder(pg, "encoder_push")
    pg.wait_for_selector(".sheet")
    pg.wait_for_timeout(300)                                                 # (two pushes closer than 250 ms are a double push = BACK)
    encoder(pg, "encoder_push")                                              # the first sheet button: GO TO ALBUM
    assert "KIND OF BLUE" in crumb(pg)


def test_queue_sheet_youtube_has_no_go_to_album(open_now):
    pg = open_now("source=youtube")
    mock(pg, "m.handlers['browse.play']({ uri: 'youtube:video:mockvid0001', action: 'now' }); m.handlers['browse.play']({ uri: 'youtube:video:mockvid0002', action: 'queue' });")
    pg.wait_for_function("document.querySelector('.now .srcbadge').textContent === 'YOUTUBE'")
    open_queue(pg)
    assert not pg.locator(".qcur.jumpable").count()
    rows = pg.locator(".qrow")
    if rows.count():
        rows.first.click()
        pg.wait_for_timeout(300)
        assert "GO TO ALBUM" not in [b.inner_text() for b in pg.locator(".sheet .sbtn").all()]
