"""NAS in mock mode: the server list, the ADD NAS flow (SAMBA / NFS / DLNA), the SRC row, browsing, search and the MPD queue with its play modes."""
import functools
import http.server
import json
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


def open_page(browser, server, query="mock=1"):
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


@pytest.fixture()
def nas(browser, server):
    pg = open_page(browser, server, "mock=1&nas=1")
    yield pg
    pg.close()


def go_src(pg):
    pg.click("[data-tab=src]")
    pg.wait_for_selector(".srow")
    pg.wait_for_timeout(350)                                            # the tab wipe clips hit-testing while it runs


def title(pg):
    return pg.locator(".subhead .title").inner_text()


def start_add(pg, kind):
    go_src(pg)
    pg.locator(".srow", has_text="NAS").locator(".edit").click()
    pg.click("[data-act=add]")
    pg.click(f"[data-type={kind}]")


def calls(pg):
    return pg.evaluate("window.amberMock.dev.nasCalls")


def type_in(pg, key, text):
    f = pg.locator(f"[data-key={key}] input")
    f.fill(text)


# ------------------------------------------------------------------ add flow
def test_add_samba_server_end_to_end(page):
    start_add(page, "smb")
    assert title(page) == "SRC > NAS > ADD > SAMBA"
    page.wait_for_selector(".nsrv")                                      # discovered servers
    assert page.locator(".nsrv").count() == 2 and "ENTER MANUALLY" in page.inner_text("#view")
    page.locator(".nsrv", has_text="FILESERVER").click()
    assert page.locator("[data-key=host] input").input_value() == "192.168.1.20"
    type_in(page, "username", "me")
    type_in(page, "password", "hunter2")
    page.click("[data-act=pick]")                                        # share picker
    page.wait_for_selector(".nopt")
    assert page.locator(".nopt").count() == 2 and title(page) == "SRC > NAS > SHARES"
    page.locator(".nopt", has_text="Music").click()
    assert page.locator("[data-key=share] input").input_value() == "Music"
    assert page.locator("[data-key=password] input").get_attribute("type") == "password"
    page.click("[data-act=test]")
    page.wait_for_function("document.querySelector('[data-row=msg]').textContent === 'SHARE OPENED'")
    page.click("[data-act=save]")
    page.wait_for_selector("[data-server=fileserver]")
    assert title(page) == "SRC > NAS" and "ONLINE" in page.locator("[data-server=fileserver]").inner_text()
    add = [c for c in calls(page) if c["cmd"] == "add"][0]
    assert add["type"] == "smb" and add["host"] == "192.168.1.20" and add["share"] == "Music" and add["username"] == "me" and add["password"] == "hunter2"
    state = json.dumps(page.evaluate("window.amberMock.state"))
    assert "hunter2" not in state                                        # the password never reaches the state
    page.click(".subhead .btn")
    row = page.locator(".src .row", has_text="NAS LIBRARY")
    assert "1 SERVER" in row.inner_text() and "nas" not in (row.get_attribute("class") or "").split()
    assert page.errors == []


def test_test_failure_is_shown_and_save_still_possible_after_fix(page):
    start_add(page, "smb")
    page.wait_for_selector(".nsrv")
    page.click("[data-act=manual]")
    type_in(page, "host", "nas.lan")
    type_in(page, "share", "Music")
    type_in(page, "password", "wrong")
    page.click("[data-act=test]")
    page.wait_for_function("document.querySelector('[data-row=msg]').textContent.includes('WRONG USERNAME')")
    assert "bad" in page.locator("[data-row=msg]").get_attribute("class").split()
    type_in(page, "password", "right")
    assert page.locator("[data-row=msg]").inner_text() == ""            # editing a field clears the old result
    page.click("[data-act=save]")
    page.wait_for_selector("[data-server=music]")


def test_add_nfs_with_export_picker_and_dlna_discovered(page):
    start_add(page, "nfs")
    page.wait_for_selector(".nsrv")
    page.locator(".nsrv").first.click()
    page.click("[data-act=pick]")
    page.wait_for_selector(".nopt")
    page.locator(".nopt", has_text="/export/music").click()
    assert page.locator("[data-key=path] input").input_value() == "/export/music"
    page.click("[data-act=save]")
    page.wait_for_selector("[data-server]")
    assert "NFS" in page.locator("[data-server]").inner_text()
    page.click("[data-act=add]")
    page.click("[data-type=dlna]")
    page.wait_for_selector(".nsrv")
    page.locator(".nsrv", has_text="LIVING ROOM").click()
    assert page.locator("[data-key=location]").count() == 0             # a discovered device needs no address
    assert "upper" in page.locator("[data-field=name]").get_attribute("class").split()       # the name is kept as the server gave it, shown upper-case like everywhere
    page.click("[data-act=save]")
    page.wait_for_function("document.querySelectorAll('[data-server]').length === 2")
    add = [c for c in calls(page) if c["cmd"] == "add"][-1]
    assert add["type"] == "dlna" and add["udn"] == "uuid:abc-123" and add["location"].endswith("rootDesc.xml")


def test_back_walks_up_the_flow_and_nothing_found_still_allows_manual(page):
    start_add(page, "dlna")
    page.wait_for_selector(".nsrv")
    page.locator(".nsrv").first.click()
    assert title(page) == "SRC > NAS > ADD > DLNA" and page.locator("[data-act=save]").count() == 1
    page.click(".subhead .btn")                                          # details > server
    page.wait_for_selector(".nsrv")
    page.click(".subhead .btn")                                          # server > type
    page.wait_for_selector("[data-type=smb]")
    page.click(".subhead .btn")                                          # type > list
    page.wait_for_selector("[data-act=add]")
    assert title(page) == "SRC > NAS"
    page.evaluate("window.amberMock.dev.nasNone = true")
    page.click("[data-act=add]")
    page.click("[data-type=dlna]")
    page.wait_for_function("document.querySelector('.lab')?.textContent === 'NOTHING FOUND'")
    page.click("[data-act=manual]")
    assert page.locator("[data-key=location]").count() == 1
    page.keyboard.press("Backspace")
    page.wait_for_selector("[data-act=manual]")


def test_remove_needs_confirmation_and_rescan(nas):
    go_src(nas)
    nas.locator(".srow", has_text="NAS").locator(".edit").click()
    assert nas.locator("[data-server]").count() == 2
    nas.locator("[data-server=fileserver] [data-act=rescan]").click()
    assert any(c["cmd"] == "rescan" and c["id"] == "fileserver" for c in calls(nas))
    nas.locator("[data-server=minidlna] [data-act=remove]").click()
    nas.click("[data-act=cancel-remove]")
    assert nas.locator("[data-server]").count() == 2
    nas.locator("[data-server=minidlna] [data-act=remove]").click()
    nas.click("[data-act=confirm-remove]")
    nas.wait_for_function("document.querySelectorAll('[data-server]').length === 1")
    assert any(c["cmd"] == "remove" and c["id"] == "minidlna" for c in calls(nas))
    assert nas.errors == []


def test_offline_server_is_marked_and_browse_says_why(browser, server):
    pg = open_page(browser, server, "mock=1&nas=offline")
    go_src(pg)
    pg.locator(".srow", has_text="NAS").locator(".edit").click()
    row = pg.locator("[data-server=fileserver]")
    assert "OFFLINE" in row.inner_text() and "CANNOT REACH" in row.inner_text()
    pg.click(".subhead .btn")
    pg.locator(".src .row", has_text="NAS LIBRARY").click()
    pg.wait_for_selector(".neterr")
    assert "CANNOT REACH THE SERVER" in pg.inner_text(".neterr") and "SPOTIFY" not in pg.inner_text(".neterr")
    pg.close()


def test_src_tab_from_a_browsed_page_goes_to_the_source_list(nas):
    go_src(nas)
    nas.locator(".src .row", has_text="NAS LIBRARY").click()
    nas.wait_for_function("document.querySelector('#view').innerText.includes('FILESERVER')")
    nas.click("[data-tab=src]")
    nas.wait_for_selector(".src")
    assert nas.locator(".src .row", has_text="NAS LIBRARY").count() == 1


# ------------------------------------------------------------------ browse, play, queue
def open_album(pg):
    go_src(pg)
    pg.locator(".src .row", has_text="NAS LIBRARY").click()
    pg.wait_for_selector(".brow")
    pg.locator(".brow", has_text="FILESERVER").click()                   # two servers: the list
    pg.locator(".brow", has_text="ARTISTS").click()
    pg.locator(".brow", has_text="Miles Davis").click()
    pg.locator(".brow", has_text="Kind of Blue").click()
    pg.wait_for_selector(".bdetail")


def test_browse_servers_artists_album_with_play_header(nas):
    open_album(nas)
    assert nas.locator(".crumb").inner_text().endswith("Kind of Blue")
    assert nas.locator(".bdetail .dn").inner_text() == "Kind of Blue" and nas.locator(".brow").count() == 5
    assert nas.get_by_text("PLAY", exact=True).count() == 1 and nas.get_by_text("SHUFFLE", exact=True).count() == 1
    assert nas.evaluate("window.amberMock.state.now.source") == "nas"
    nas.get_by_text("PLAY", exact=True).click()
    nas.wait_for_selector(".now .title")
    assert nas.evaluate("window.amberMock.dev.plays.at(-1).uri").startswith("nas:album:fileserver:Miles")
    assert nas.errors == []


def test_track_sheet_offers_play_from_here_and_queue_actions_edit_the_mpd_queue(nas):
    open_album(nas)
    nas.locator(".brow", has_text="Blue in Green").locator(".more").click()
    labels = nas.locator(".sheet .sbtn").all_inner_texts()
    assert labels == ["PLAY FROM HERE", "ONLY THIS TRACK", "PLAY NEXT", "ADD TO QUEUE"]
    nas.get_by_text("PLAY FROM HERE").click()
    nas.wait_for_selector(".now .title")
    nas.evaluate("document.querySelector('[data-tab=now]').click()")
    nas.wait_for_timeout(350)
    nas.locator(".qbtn").click()
    nas.wait_for_selector(".qcur")
    assert "Blue in Green" in nas.locator(".qcur").inner_text()
    rows = nas.locator(".brow")
    assert rows.count() == 2 and nas.locator(".qlab").inner_text() == "NOW > NAS QUEUE"
    rows.first.click()
    labels = nas.locator(".sheet .sbtn").all_inner_texts()
    assert labels == ["JUMP HERE", "MOVE DOWN", "REMOVE", "GO TO ALBUM"]   # GO TO ALBUM: UX2-22
    nas.get_by_text("MOVE DOWN").click()
    nas.wait_for_function("document.querySelector('.brow .nm').textContent === 'Flamenco Sketches'")
    nas.locator(".brow").first.click()
    nas.get_by_text("REMOVE", exact=True).click()
    nas.wait_for_function("document.querySelectorAll('.brow').length === 1")
    nas.locator(".qclear").click()
    nas.get_by_text("CLEAR QUEUE", exact=True).click()
    nas.wait_for_selector(".qempty")
    assert [c["cmd"] for c in nas.evaluate("window.amberMock.dev.queueCalls")] == ["move", "remove", "clear"]
    assert nas.errors == []


def test_queue_shuffle_and_repeat_buttons(nas):
    open_album(nas)
    nas.get_by_text("PLAY", exact=True).click()
    nas.wait_for_selector(".now .title")
    nas.evaluate("document.querySelector('[data-tab=now]').click()")
    nas.wait_for_timeout(350)
    nas.locator(".qbtn").click()
    nas.wait_for_selector("[data-act=shuffle]")
    assert nas.locator("[data-act=shuffle]").inner_text() == "[ ] SHUFFLE" and nas.locator("[data-act=repeat]").inner_text() == "[ ] REPEAT"
    nas.click("[data-act=shuffle]")
    nas.wait_for_function("document.querySelector('[data-act=shuffle]').textContent === '[X] SHUFFLE'")
    for expect in ("[X] REPEAT ALL", "[X] REPEAT ONE", "[ ] REPEAT"):
        nas.click("[data-act=repeat]")
        nas.wait_for_function(f"document.querySelector('[data-act=repeat]').textContent === '{expect}'")
    calls_ = nas.evaluate("window.amberMock.dev.queueCalls")
    assert [c["cmd"] for c in calls_] == ["shuffle", "repeat", "repeat", "repeat"] and calls_[0]["on"] is True


def test_search_nas_and_dlna_album_header(nas):
    go_src(nas)
    nas.locator(".src .row", has_text="NAS LIBRARY").click()
    nas.wait_for_selector(".brow")
    nas.click("text=SEARCH")
    nas.wait_for_selector(".sfield")
    nas.fill(".sfield", "blue")
    nas.wait_for_selector(".bsec")
    nas.locator(".stog", has_text="NAS").click()
    nas.wait_for_function("document.querySelector('.blist')?.textContent.includes('ALBUMS')")
    assert "Kind of Blue" in nas.inner_text(".blist") and nas.evaluate("window.amberMock.dev.searches.at(-1).source") == "nas"
    nas.click(".bk")                                                     # back out to the servers
    nas.locator(".brow", has_text="MINIDLNA").click()
    nas.locator(".brow", has_text="Albums").click()
    nas.locator(".brow", has_text="Blue Train").click()
    nas.wait_for_selector(".bdetail")
    assert nas.locator(".brow").count() == 2 and nas.locator(".bdetail .ds").inner_text() == "John Coltrane"
    assert nas.errors == []


def test_test_and_save_are_pinned_above_the_fields(page):
    start_add(page, "smb")
    page.wait_for_selector(".nsrv")
    page.click("[data-act=manual]")
    page.wait_for_selector(".nasact")
    pos = page.evaluate("""() => { const a = document.querySelector('.nasact').getBoundingClientRect(), f = document.querySelector('[data-key=name]').getBoundingClientRect();
        return [a.bottom, f.top]; }""")
    assert pos[0] <= pos[1]                                              # above the first field, so the on-screen keyboard (at the bottom) never covers them
    page.evaluate("() => { const v = document.querySelector('.nasv'); v.style.height = '200px'; v.scrollTop = v.scrollHeight; }")   # a short view, scrolled to the last field: the keyboard's situation
    page.wait_for_timeout(100)
    box = page.evaluate("""() => { const v = document.querySelector('.nasv').getBoundingClientRect(), a = document.querySelector('[data-act=save]').getBoundingClientRect(); return [v.top, v.bottom, a.top, a.bottom]; }""")
    assert box[2] >= box[0] and box[3] <= box[1]                         # SAVE is still inside the view


def test_every_add_field_and_the_action_buttons_stay_visible_with_the_keyboard_up(page):
    start_add(page, "smb")
    page.wait_for_selector(".nsrv")
    page.click("[data-act=manual]")
    page.wait_for_selector(".nasact")
    page.set_viewport_size({"width": 960, "height": 284})             # squeekboard's exclusive zone: the window is what is left above it
    page.wait_for_timeout(250)
    keys = page.evaluate("[...document.querySelectorAll('.nasv [data-key] input')].map(i => i.closest('[data-key]').dataset.key)")
    assert len(keys) >= 3
    for k in keys:
        page.locator(f"[data-key={k}] input").focus()
        page.wait_for_timeout(120)
        for sel in (f"[data-key={k}] input", "[data-act=save]", "[data-act=test]"):
            b = page.locator(sel).bounding_box()
            assert b["y"] >= 0 and b["y"] + b["height"] <= 284, (k, sel, b)
