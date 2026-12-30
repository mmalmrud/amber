"""UX2-24: NAS root and category rows are plain rows (no repeated placeholder tile, no '+', no '...'); REVERSE only on lists of more than 8 rows, never on an album."""
import re

from test_shell_nas import server, browser, page, nas, go_src, open_album  # noqa: F401  (fixtures)
from test_shell_browse import open_chill


def open_server(pg):
    go_src(pg)
    pg.locator(".src .row", has_text=re.compile("NAS")).first.click()          # the row's label is translated
    pg.wait_for_selector(".brow")
    pg.locator(".brow").first.click()                                         # FILESERVER (the first of two servers)
    pg.wait_for_selector(".brow[data-uri^='nas:artists']")


def rows(pg):
    return pg.locator(".blist .brow")


def check_categories(pg):
    n = rows(pg).count()
    assert n == 3
    for i in range(n):
        r = rows(pg).nth(i)
        assert r.locator("canvas.cv").count() == 0           # no AMBER placeholder tile
        assert r.locator(".plus").count() == 0 and r.locator(".more").count() == 0
        assert r.locator(".rt").count() == 1                 # the '>' remains: it is a way in
    assert pg.locator("[data-act=reverse]").is_hidden()      # REVERSE for a 3-item list is noise
    # the text starts at the left inset, where the tile used to be
    assert rows(pg).nth(0).locator(".nm").bounding_box()["x"] < 40


def test_category_rows_are_plain_and_reverse_is_hidden_en(nas):
    open_server(nas)
    check_categories(nas)
    assert nas.errors == []


def test_category_rows_are_plain_and_reverse_is_hidden_sv(nas):
    nas.evaluate("import('/js/i18n.js').then(m => m.setLang('sv'))")
    open_server(nas)
    check_categories(nas)
    assert nas.errors == []


def test_artist_and_album_lists_have_no_reverse_and_albums_keep_plus_on_tracks(nas):
    open_album(nas)
    assert nas.locator("[data-act=reverse]").is_hidden()      # disc order: REVERSE has no meaning on an album
    assert nas.locator(".brow .plus").count() == 5 and nas.locator(".brow .more").count() == 5
    nas.locator("[data-act=back], .bk").first.click()         # artist page (a short list)
    nas.wait_for_selector(".blist .brow.br-b")
    assert nas.locator("[data-act=reverse]").is_hidden()
    assert nas.locator(".brow .plus").count() == 0            # collections never get '+'


def test_reverse_stays_on_long_lists(page):
    open_chill(page)                                          # a 60 track playlist
    assert page.locator("[data-act=reverse]").is_visible()
