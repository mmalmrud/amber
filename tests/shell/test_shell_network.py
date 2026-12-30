"""SYS > NETWORK: status, scan list, connect with a password, confirm sheets for everything that may cut the connection (mock mode)."""
import functools
import http.server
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


def to_net(pg):
    pg.click("[data-tab=sys]")
    pg.get_by_text("NETWORK").or_(pg.get_by_text("NÄTVERK")).first.click()
    pg.wait_for_selector(".netscreen, .netoff")


def details(pg):
    if pg.query_selector(".netgrid") is None:
        pg.click("[data-act=details]")
        pg.wait_for_selector(".netgrid")


def calls(pg):
    return pg.evaluate("window.amberMock.dev.netCalls.map(c => c.cmd)")


def row(ssid):
    return f".netrow[data-ssid='{ssid}']"


@pytest.fixture()
def page(browser, server):
    pg = open_page(browser, server)
    yield pg
    pg.close()


def test_menu_subtitle_shows_ssid_ethernet_or_offline(browser, server):
    for query, expect in [("mock=1", "MOCK HOME"), ("mock=1&net=eth", "ETHERNET"), ("mock=1&net=none", "OFFLINE")]:
        pg = open_page(browser, server, query)
        pg.click("[data-tab=sys]")
        pg.wait_for_selector(".sysmenu")
        text = pg.locator(".sysmenu .row", has_text="NETWORK").inner_text()
        assert expect in text, (query, text)
        pg.close()


def test_status_and_scan_list(page):
    to_net(page)
    page.wait_for_selector(row("Mock Home"))
    assert page.inner_text(".netsum .line") == "CONNECTED · MOCK HOME · 192.168.1.50 · 82%"
    assert page.query_selector(".netgrid") is None                                        # the full list is behind DETAILS
    details(page)
    status = page.inner_text(".netgrid")
    for needle in ("CONNECTED", "MOCK HOME", "192.168.1.50/24", "192.168.1.1", "DHCP", "AA:BB:CC:DD:EE:01", "82%"):
        assert needle in status, needle
    ssids = page.eval_on_selector_all(".netrow", "els => els.map(e => e.dataset.ssid)")
    assert ssids == ["Mock Home", "Neighbour", "Cafe Guest", "Far Away"]               # strongest first
    assert "CONNECTED" in page.inner_text(row("Mock Home")) and "SAVED" not in page.inner_text(row("Neighbour"))
    assert page.get_attribute(f"{row('Neighbour')} .lk", "data-lock") == "1" and page.get_attribute(f"{row('Cafe Guest')} .lk", "data-lock") == "0"
    page.click("[data-act=scan]")
    page.wait_for_function("window.amberMock.dev.netCalls.filter(c => c.cmd === 'scan').length >= 2")
    assert page.errors == []


def test_unavailable_network_manager_says_so(browser, server):
    pg = open_page(browser, server, "mock=1&net=off")
    to_net(pg)
    assert "NETWORK MANAGER NOT AVAILABLE" in pg.inner_text("#view")
    assert calls(pg) == [] and pg.errors == []
    pg.click("[data-tab=sys]")
    pg.close()


def test_connect_new_network_with_password(page):
    to_net(page)
    page.wait_for_selector(row("Neighbour"))
    page.click(row("Neighbour"))
    page.click(".sheet [data-act=connect]")
    # another network is active: switching asks first
    assert "SWITCH TO NEIGHBOUR?" in page.inner_text(".sheet") and "LOSE THE NETWORK" in page.inner_text(".sheet")
    assert calls(page) == ["scan"]
    page.click(".sheet [data-act=confirm]")
    page.wait_for_selector(".netpw input")
    assert page.get_attribute(".netpw input", "type") == "password"
    page.fill(".netpw input", "short")
    page.click(".netpw [data-act=connect]")                                               # too short: stays open, nothing sent
    assert "8-63" in page.inner_text(".netpw .smsg") and "connect" not in calls(page)
    page.fill(".netpw input", "wrong-password")
    page.click(".netpw [data-act=connect]")
    page.wait_for_function("document.getElementById('note').textContent.includes('WRONG PASSWORD')")
    page.click(row("Neighbour"))
    page.click(".sheet [data-act=connect]")
    page.click(".sheet [data-act=confirm]")
    page.fill(".netpw input", "neighbourpw")
    page.press(".netpw input", "Enter")
    page.wait_for_function("window.amberMock.state.network.wifi.ssid === 'Neighbour'")
    last = page.evaluate("window.amberMock.dev.netCalls.filter(c => c.cmd === 'connect').pop()")
    assert last["ssid"] == "Neighbour" and last["psk"] == "neighbourpw"
    page.wait_for_function("document.querySelector('.netsum .line').textContent.includes('NEIGHBOUR')")
    assert "Neighbour" in page.evaluate("window.amberMock.state.network.known")
    assert page.errors == []


def test_open_network_connects_without_password(page):
    to_net(page)
    page.wait_for_selector(row("Cafe Guest"))
    page.click(row("Cafe Guest"))
    page.click(".sheet [data-act=connect]")
    page.click(".sheet [data-act=confirm]")                                                # switching from Mock Home
    page.wait_for_function("window.amberMock.state.network.wifi.ssid === 'Cafe Guest'")
    assert not any(c.get("psk") for c in page.evaluate("window.amberMock.dev.netCalls.filter(c => c.cmd === 'connect')"))


def test_disconnect_asks_first(page):
    to_net(page)
    page.wait_for_selector(row("Mock Home"))
    page.click(row("Mock Home"))
    page.click(".sheet [data-act=disconnect]")
    assert "DISCONNECT MOCK HOME?" in page.inner_text(".sheet") and "LOSE THE NETWORK" in page.inner_text(".sheet")
    assert "disconnect" not in calls(page)
    page.click(".sheet [data-act=cancel]")
    assert "disconnect" not in calls(page)
    page.click(row("Mock Home"))
    page.click(".sheet [data-act=disconnect]")
    page.click(".sheet [data-act=confirm]")
    page.wait_for_function("window.amberMock.state.network.wifi.ssid === null")
    assert "disconnect" in calls(page)


def test_forget_active_asks_forget_other_does_not(page):
    to_net(page)
    page.wait_for_selector(row("Mock Home"))
    page.click(row("Mock Home"))
    page.click(".sheet [data-act=forget]")
    assert "FORGET MOCK HOME?" in page.inner_text(".sheet")
    assert "forget" not in calls(page)
    page.click(".sheet [data-act=confirm]")
    page.wait_for_function("window.amberMock.state.network.known.length === 0")
    assert page.errors == []


def test_forget_inactive_known_network_is_immediate(browser, server):
    pg = open_page(browser, server, "mock=1&net=none")
    to_net(pg)
    pg.wait_for_selector(row("Mock Home"))
    assert "SAVED" in pg.inner_text(row("Mock Home"))
    pg.click(row("Mock Home"))
    pg.click(".sheet [data-act=forget]")
    pg.wait_for_function("window.amberMock.state.network.known.length === 0")
    assert "forget" in calls(pg) and pg.errors == []
    pg.close()


def test_wifi_off_asks_first_and_on_does_not(page):
    to_net(page)
    page.wait_for_selector(row("Mock Home"))
    page.click("[data-act=wifi-toggle]")
    assert "TURN WI-FI OFF?" in page.inner_text(".sheet") and "LOSE THE NETWORK" in page.inner_text(".sheet")
    assert "wifi_enabled" not in calls(page)
    page.click(".sheet [data-act=confirm]")
    page.wait_for_function("window.amberMock.state.network.wifi.enabled === false")
    page.wait_for_function("document.querySelector('[data-act=wifi-toggle]').textContent === '[ ] WI-FI'")
    assert "WI-FI IS OFF" in page.inner_text(".netlist")
    page.click("[data-act=wifi-toggle]")                                                   # on: no confirmation
    page.wait_for_function("window.amberMock.state.network.wifi.enabled === true")
    assert page.query_selector(".sheet") is None
    page.wait_for_selector(row("Neighbour"))
    assert page.errors == []


def test_back_closes_sheet_then_screen(page):
    to_net(page)
    page.wait_for_selector(row("Neighbour"))
    page.click(row("Neighbour"))
    page.wait_for_selector(".sheet")
    page.click(".scrim")
    assert page.query_selector(".sheet") is None and page.query_selector(".netscreen")
    page.click(".subhead .btn")
    page.wait_for_selector(".sysmenu")


def test_wifi_disconnect_button_asks_first(page):
    to_net(page)
    page.wait_for_selector(row("Mock Home"))
    page.click("[data-act=wifi-disconnect]")
    assert "DISCONNECT MOCK HOME?" in page.inner_text(".sheet") and "disconnect" not in calls(page)
    page.click(".sheet [data-act=confirm]")
    page.wait_for_function("window.amberMock.state.network.wifi.ssid === null")
    assert page.query_selector("[data-act=wifi-disconnect]") is None


def test_ethernet_tab_connect_status_and_disconnect(page):
    to_net(page)
    page.click("[data-tab-net=eth]")
    page.wait_for_selector("[data-act=eth-connect]")
    assert "DISCONNECTED" in page.inner_text(".netsum .line")
    page.click("[data-act=eth-connect]")
    page.wait_for_function("window.amberMock.state.network.ethernet.connected === true")
    page.wait_for_selector("[data-act=eth-disconnect]")
    assert "192.168.1.60" in page.inner_text(".netsum .line")
    details(page)
    grid = page.inner_text(".netgrid")
    assert "192.168.1.60/24" in grid and "AA:BB:CC:DD:EE:02" in grid and "WIRED CONNECTION 1" in grid
    assert page.evaluate("window.amberMock.dev.netCalls.find(c => c.cmd === 'connect')") == {"cmd": "connect", "iface": "ethernet"}
    page.click("[data-act=eth-disconnect]")
    assert "DISCONNECT ETHERNET?" in page.inner_text(".sheet") and "LOSE THE NETWORK" in page.inner_text(".sheet")
    assert "disconnect" not in calls(page)
    page.click(".sheet [data-act=confirm]")
    page.wait_for_function("window.amberMock.state.network.ethernet.connected === false")
    assert page.evaluate("window.amberMock.dev.netCalls.find(c => c.cmd === 'disconnect').iface") == "ethernet"
    assert page.errors == []


def open_ip(pg, tab="wifi"):
    to_net(pg)
    pg.click(f"[data-tab-net={tab}]")
    pg.wait_for_selector("[data-act=ipconfig]")
    pg.click("[data-act=ipconfig]")
    pg.wait_for_selector(".netip")


BAD_STATIC = [("192.168.1", "24", "", "", "ADDRESS"), ("192.168.01.5", "24", "", "", "ADDRESS"), ("192.168.1.300", "24", "", "", "ADDRESS"), ("192.168.1.50", "40", "", "", "PREFIX"),
              ("192.168.1.50", "24", "10.0.0.1", "", "SAME SUBNET"), ("192.168.1.50", "24", "192.168.1.1", "1.1.1.1 x", "DNS"),
              ("192.168.1.50", "24", "192.168.1.1", "1.1.1.1 2.2.2.2 3.3.3.3 4.4.4.4", "AT MOST 3"), ("192.168.1.255", "24", "", "", "BROADCAST")]


def test_ipconfig_static_validates_confirms_and_applies(page):
    open_ip(page)
    assert page.get_attribute("[data-act=m-dhcp]", "class").count("on") == 1
    assert page.is_disabled(".netip [data-f=address]")                                  # DHCP: fields are locked
    page.click(".netip [data-act=m-static]")
    assert page.input_value(".netip [data-f=address]") == "192.168.1.50" and page.input_value(".netip [data-f=prefix]") == "24"
    for addr, pre, gw, dns, err in BAD_STATIC:
        page.fill(".netip [data-f=address]", addr)
        page.fill(".netip [data-f=prefix]", pre)
        page.fill(".netip [data-f=gateway]", gw)
        page.fill(".netip [data-f=dns]", dns)
        assert err in page.inner_text(".netip .smsg"), (addr, pre, gw, dns)
        page.click(".netip [data-act=apply]")
        assert page.query_selector(".netconfirm") is None and "ipconfig" not in calls(page)
    page.fill(".netip [data-f=address]", "192.168.1.77")
    page.fill(".netip [data-f=prefix]", "24")
    page.fill(".netip [data-f=gateway]", "192.168.1.1")
    page.fill(".netip [data-f=dns]", "192.168.1.1, 9.9.9.9")
    page.click(".netip [data-act=apply]")
    sheet = page.inner_text(".netconfirm")
    assert "APPLY IP SETTINGS?" in sheet and "CUT REMOTE ACCESS" in sheet and "192.168.1.77/24" in sheet
    assert "ipconfig" not in calls(page)
    page.click(".netconfirm [data-act=confirm]")
    page.wait_for_function("window.amberMock.state.network.wifi.method === 'static'")
    c = page.evaluate("window.amberMock.dev.netCalls.find(c => c.cmd === 'ipconfig')")
    assert c == {"cmd": "ipconfig", "iface": "wifi", "method": "static", "address": "192.168.1.77", "prefix": 24, "gateway": "192.168.1.1", "dns": ["192.168.1.1", "9.9.9.9"]}
    page.wait_for_function("document.querySelector('.netsum .line').textContent.includes('192.168.1.77')")
    details(page)
    assert "STATIC" in page.inner_text(".netgrid") and "9.9.9.9" in page.inner_text(".netgrid")
    assert page.errors == []


def test_ipconfig_back_to_dhcp_on_ethernet_asks_first(browser, server):
    pg = open_page(browser, server, "mock=1&net=eth")
    pg.evaluate("window.amberMock.handlers['net.ipconfig']({iface: 'ethernet', method: 'static', address: '192.168.1.99', prefix: 24, gateway: '192.168.1.1', dns: []})")
    pg.evaluate("window.amberMock.dev.netCalls.length = 0")
    open_ip(pg, "eth")
    assert pg.get_attribute("[data-act=m-static]", "class").count("on") == 1
    pg.click(".netip [data-act=m-dhcp]")
    pg.click(".netip [data-act=apply]")
    assert "APPLY IP SETTINGS?" in pg.inner_text(".netconfirm") and "ipconfig" not in calls(pg)
    pg.click(".netconfirm [data-act=confirm]")
    pg.wait_for_function("window.amberMock.state.network.ethernet.method === 'dhcp'")
    assert pg.evaluate("window.amberMock.dev.netCalls.find(c => c.cmd === 'ipconfig')") == {"cmd": "ipconfig", "iface": "ethernet", "method": "dhcp"}
    assert pg.errors == []
    pg.close()


def test_static_ip_on_an_ethernet_without_link_or_dhcp(page):
    open_ip(page, "eth")                                    # eth is not connected: IP CONFIG is offered all the same
    page.click(".netip [data-act=m-static]")
    page.fill(".netip [data-f=address]", "192.168.77.2")
    page.fill(".netip [data-f=prefix]", "24")
    page.click(".netip [data-act=apply]")
    assert "CUT REMOTE ACCESS" in page.inner_text(".netconfirm")
    page.click(".netconfirm [data-act=confirm]")
    page.wait_for_function("window.amberMock.dev.netCalls.some(c => c.cmd === 'ipconfig')")
    c = page.evaluate("window.amberMock.dev.netCalls.find(c => c.cmd === 'ipconfig')")
    assert c["iface"] == "ethernet" and c["address"] == "192.168.77.2" and c["prefix"] == 24
    assert page.errors == []


def test_details_toggle_frees_room_for_the_wifi_list(page):
    to_net(page)
    page.wait_for_selector(row("Mock Home"))
    top_closed = page.evaluate("() => document.querySelector('.netrow').getBoundingClientRect().top")
    assert page.evaluate("() => document.querySelectorAll('.netrow')[3].getBoundingClientRect().bottom") <= 544          # four networks fully visible without scrolling (one before; UX2-33)
    page.click("[data-act=details]")
    page.wait_for_selector(".netgrid")
    assert "is-on" in page.get_attribute("[data-act=details]", "class").split() and "on" not in page.get_attribute("[data-act=details]", "class").split()
    assert page.evaluate("() => document.querySelector('.netrow').getBoundingClientRect().top") > top_closed + 100
    page.click("[data-act=details]")
    page.wait_for_selector(".netgrid", state="detached")
    h = page.evaluate("() => document.querySelector('[data-act=details]').getBoundingClientRect().height")
    assert h >= 48
    # an unconnected link still has a summary line
    page.click("[data-tab-net=eth]")
    page.wait_for_selector("[data-act=eth-connect]")
    assert page.inner_text(".netsum .line").startswith("DISCONNECTED")


def set_lang(pg, value):
    pg.click("[data-tab=sys]")
    pg.wait_for_timeout(350)
    pg.locator(".sysmenu .row").nth(2).click()
    pg.wait_for_timeout(350)
    pg.locator("[data-key='display.language']").locator(f"[data-val={value}]").click()
    pg.wait_for_timeout(400)


def open_pw_sheet(pg):
    to_net(pg)
    pg.wait_for_selector(row("Neighbour"))
    pg.click(row("Neighbour"))
    pg.click(".sheet [data-act=connect]")
    pg.click(".sheet [data-act=confirm]")
    pg.wait_for_selector(".netpw input")


@pytest.mark.parametrize("lang", ["en", "sv"])
def test_password_show_button_is_aligned_with_the_field(browser, server, lang):
    pg = open_page(browser, server)
    try:
        if lang == "sv":
            set_lang(pg, "sv")
        open_pw_sheet(pg)
        f = pg.locator(".netpw input").bounding_box()
        b = pg.locator(".netpw [data-act=show]").bounding_box()
        assert abs(f["y"] - b["y"]) <= 0.5 and abs(f["height"] - b["height"]) <= 0.5, (f, b)
        assert abs((f["y"] + f["height"] / 2) - (b["y"] + b["height"] / 2)) <= 0.5
    finally:
        pg.close()


@pytest.mark.parametrize("height", [330, 272])
def test_password_sheet_stays_above_the_keyboard(browser, server, height):
    """The keyboard's exclusive zone shrinks the window (html.short): field, SHOW, CANCEL and CONNECT must all be inside it."""
    pg = open_page(browser, server)
    try:
        open_pw_sheet(pg)
        pg.set_viewport_size({"width": 960, "height": height})
        pg.wait_for_timeout(250)
        assert pg.evaluate("document.documentElement.classList.contains('short')")
        pg.focus(".netpw input")
        pg.wait_for_timeout(150)
        for sel in (".netpw input", ".netpw [data-act=show]", ".netpw [data-act=cancel]", ".netpw [data-act=connect]"):
            b = pg.locator(sel).bounding_box()
            assert b["y"] >= 0 and b["y"] + b["height"] <= height, (sel, b, height)
        f, b = pg.locator(".netpw input").bounding_box(), pg.locator(".netpw [data-act=show]").bounding_box()
        assert abs(f["y"] - b["y"]) <= 0.5 and abs(f["height"] - b["height"]) <= 0.5      # still aligned when compact
    finally:
        pg.close()


def test_top_bar_shows_connecting_and_the_failed_attempt(browser, server):
    pg = open_page(browser, server, "mock=1&net=none")
    try:
        pg.evaluate("window.amberMock.dev.netDelay = 800")
        to_net(pg)
        pg.wait_for_selector(row("Neighbour"))
        pg.click(row("Neighbour"))
        pg.click(".sheet [data-act=connect]")
        pg.fill(".netpw input", "wrong-password")
        pg.click(".netpw [data-act=connect]")
        pg.wait_for_function("document.getElementById('st-net').textContent === 'WIFI CONNECTING...'")
        assert "CONNECTING" in pg.inner_text(".netsum .line")
        pg.wait_for_function("document.getElementById('st-net').textContent === 'OFFLINE'")
        pg.wait_for_selector(".neterr")
        assert "WRONG PASSWORD" in pg.inner_text(".neterr") and "NEIGHBOUR" in pg.inner_text(".neterr")
        assert pg.evaluate("window.amberMock.state.network.wifi.error.reason") == "WRONG PASSWORD"
        assert pg.errors == []
    finally:
        pg.close()


def test_connecting_in_swedish(browser, server):
    pg = open_page(browser, server, "mock=1&net=none")
    try:
        set_lang(pg, "sv")
        pg.evaluate("window.amberMock.dev.netDelay = 600")
        to_net(pg)
        pg.wait_for_selector(row("Cafe Guest"))
        pg.click(row("Cafe Guest"))
        pg.click(".sheet [data-act=connect]")
        pg.wait_for_function("document.getElementById('st-net').textContent === 'WIFI ANSLUTER...'")
    finally:
        pg.close()


@pytest.mark.parametrize("lang", ["en", "sv"])
def test_scan_list_shows_four_rows_and_scrolls_to_the_last(browser, server, lang):          # UX2-33
    pg = open_page(browser, server, "mock=1&nets=many")
    if lang == "sv":
        set_lang(pg, "sv")
    to_net(pg)
    pg.wait_for_selector(".netrow")
    assert pg.locator(".netrow").count() >= 8
    box = pg.evaluate("() => { const r = document.querySelector('.netlist').getBoundingClientRect(); return [r.top, r.bottom]; }")
    rows = pg.evaluate("() => [...document.querySelectorAll('.netrow')].map(e => { const r = e.getBoundingClientRect(); return [r.top, r.bottom, r.height]; })")
    full = [r for r in rows if r[0] >= box[0] - 0.5 and r[1] <= box[1] + 0.5]
    assert len(full) >= 4, (box, rows[:6])
    assert all(r[2] >= 56 for r in rows)
    assert box[1] - box[0] >= 4 * 56
    for sel in (".netbar .btn", ".nettabs .btn", ".netsum .line"):
        for hgt in pg.eval_on_selector_all(sel, "els => els.map(e => e.getBoundingClientRect().height)"):
            assert hgt >= 28 and (hgt >= 56 or "line" in sel), (sel, hgt)
    pg.eval_on_selector(".netlist", "e => { e.scrollTop = e.scrollHeight; }")
    last = pg.evaluate("() => { const l = document.querySelector('.netlist').getBoundingClientRect(); const rs = [...document.querySelectorAll('.netrow')]; const r = rs[rs.length - 1].getBoundingClientRect(); return r.top >= l.top - 0.5 && r.bottom <= l.bottom + 0.5; }")
    assert last, "the last network is reachable by scrolling"
    assert pg.errors == []
    pg.close()


def test_encoder_order_follows_the_visual_order_on_the_network_page(page):          # UX2-33: BACK, tabs, then the actions, then the list
    to_net(page)
    page.wait_for_selector(row("Mock Home"))
    page.keyboard.press("Enter")
    seen = []
    for _ in range(7):
        seen.append(page.evaluate("() => { const f = document.querySelector('.focus'); return f ? (f.dataset.act || f.dataset.tabNet || f.className.split(' ').includes('bk') && 'back' || f.dataset.ssid) : null; }"))
        page.keyboard.press("ArrowRight")
    assert seen[:3] == ["back", "wifi", "eth"], seen
    assert seen[3:6] == ["wifi-toggle", "scan", "ipconfig"], seen


def test_ethernet_tab_keeps_details_and_disconnect_confirm(browser, server):
    pg = open_page(browser, server, "mock=1&net=eth")
    to_net(pg)
    pg.click("[data-tab-net=eth]")
    pg.wait_for_selector("[data-act=eth-disconnect]")
    pg.click("[data-act=details]")
    pg.wait_for_selector(".netgrid")
    pg.click("[data-act=eth-disconnect]")
    assert "DISCONNECT ETHERNET?" in pg.inner_text(".netconfirm")
    pg.click(".netconfirm [data-act=cancel]")
    assert pg.errors == []
    pg.close()
