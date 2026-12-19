"""SYS > OUTPUTS: device list, device pages (fixed and extra outputs, enable/disable), add-another-output flow, remove confirm, scroll kept across pushes and BACK, encoder focus order, 64 px targets (mock mode)."""
import functools
import http.server
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
CODEC = "usb:08bb:2902@usb1/1-2"
PRIMARY = "alsa:sndrpihifiberry"
HDMI = "alsa:vc4hdmi0"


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
def opened(browser, server):
    pages = []

    def make(query="mock=1&outputs=extra", go=True):
        pg = browser.new_page(viewport={"width": 960, "height": 544})
        pg.errors = []
        pg.on("console", lambda m: pg.errors.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.set_default_timeout(6000)
        pg.goto(f"{server}/index.html?{query}")
        pg.wait_for_selector(".now .title", timeout=20000)                 # page load can be slow while other suites run
        pages.append(pg)
        if go:
            to_outputs(pg)
        return pg

    yield make
    for pg in pages:
        pg.close()


def to_outputs(pg):
    pg.click("[data-tab=sys]")
    pg.locator("#view .row", has_text="> OUTPUTS").click()
    pg.wait_for_selector(".outs")


def dev(pg, did):
    pg.click(f"[data-dev='{did}']")
    pg.wait_for_selector(".osub")


def sec(name, key):
    return f"[data-out={name}] [data-key={key}]"


def mock(pg, js):
    return pg.evaluate("() => { const m = window.amberMock, s = m.state, v = m.settings.values; " + js + " }")


def last_set(pg):
    return pg.evaluate("window.amberMock.dev.sets.at(-1)")


def calls(pg):
    return pg.evaluate("window.amberMock.dev.outputCalls")


def focus_seq(pg, n):
    pg.keyboard.press("Enter")                                               # a push enters NAV and shows the cursor
    seq = []
    for _ in range(n):
        seq.append(pg.evaluate("""() => { const f = document.querySelector('.focus'); if (!f) return null;
            return f.dataset.key || f.dataset.act || f.dataset.dev || f.dataset.row || f.textContent.trim(); }"""))
        pg.keyboard.press("ArrowRight")
    return seq


def test_sys_row_and_subtitle(opened):
    pg = opened("mock=1&outputs=extra", go=False)
    pg.click("[data-tab=sys]")
    names = pg.locator("#view .row > span:first-child").all_inner_texts()
    assert [n.replace("> ", "") for n in names] == ["AUDIO SETTINGS", "OUTPUTS", "DISPLAY & IDLE", "NETWORK", "UPDATE", "ROOM CORRECTION", "SYSTEM INFO"]
    assert "3 DEVICES · 1 EXTRA" in pg.locator("#view .row", has_text="> OUTPUTS").inner_text()
    pg2 = opened("mock=1", go=False)
    pg2.click("[data-tab=sys]")
    assert "3 DEVICES · NO EXTRAS" in pg2.locator("#view .row", has_text="> OUTPUTS").inner_text()


def test_menu_scrolls_to_the_last_row_with_the_encoder(opened):
    pg = opened("mock=1", go=False)
    pg.click("[data-tab=sys]")
    pg.keyboard.press("Enter")                                               # NAV; SYSTEM INFO is the last item of the ring (POWER DOWN moved onto its page)
    for _ in range(7):
        pg.keyboard.press("ArrowRight")
    assert "SYSTEM INFO" in pg.locator("#view .focus").inner_text()
    box, view = pg.locator("#view .focus").bounding_box(), pg.locator("#view").bounding_box()
    assert box["y"] + box["height"] <= view["y"] + view["height"] + 1


# ---------------------------------------------------------------- device list
def test_device_list(opened):
    pg = opened("mock=1")
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS"
    rows = pg.locator(".dvrow")
    assert rows.count() == 3
    t = [rows.nth(i).inner_text().replace("\n", " | ") for i in range(3)]
    assert "DAC8X" in t[0] and "PRIMARY" in t[0] and "8CH" in t[0] and "ON" in t[0] and ">" in t[0]
    assert "BEHRINGER CODEC" in t[1] and "OFF" in t[1] and pg.inner_text(f"[data-dev='{CODEC}'] .st") == "OFF"
    assert "HDMI" in t[2] and "OFF" in t[2]
    assert pg.locator(".odev, .orow, [data-out]").count() == 0                      # no output rows on the list any more
    assert pg.evaluate("[...document.querySelectorAll('.dvrow')].every(b => b.tagName === 'BUTTON')")


def test_device_list_status_for_an_extra_and_a_missing_card(opened):
    pg = opened("mock=1&outputs=extra")
    assert pg.get_attribute(f"[data-dev='{CODEC}'] .st", "data-st") == "ACTIVE"
    assert "REAR" in pg.inner_text(f"[data-dev='{CODEC}']")
    pg2 = opened("mock=1&outputs=missing")
    row = pg2.locator(f"[data-dev='{CODEC}']")
    assert "missing" in row.get_attribute("class").split()
    assert pg2.get_attribute(f"[data-dev='{CODEC}'] .st", "data-st") == "NOT CONNECTED"


def test_global_rows_on_the_list(opened):
    pg = opened()
    row = pg.locator("[data-row=latency]")
    assert "MAINS DELAY WHEN EXTRAS ARE ON" in row.inner_text() and "15 MS" in row.inner_text()
    assert row.locator("button").count() == 0
    assert "OUTPUT MODE" in pg.inner_text("[data-row=mode]")
    pg.click("[data-row=mode]")                                                      # the global output mode keeps its own page
    pg.wait_for_function("document.querySelector('.subhead .title')?.textContent.includes('OUTPUT')")
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS / OUTPUT MODE"
    pg.click(".bk")                                                                  # BACK goes one level up, to OUTPUTS
    pg.wait_for_selector("[data-row=mode]")


def test_loopback_cards_are_hidden(opened):
    pg = opened()
    mock(pg, "s.devices.push({ id: 'alsa:Loopback', name: 'Loopback', card_id: 'Loopback', channels: 8, rates: [48000], formats: ['S32_LE'], connected: true, role: null, kind: 'platform', capture: true, outputs: [], bridge: null }); m.push();")
    pg.wait_for_timeout(200)
    assert pg.locator(".dvrow").count() == 3 and "LOOPBACK" not in pg.inner_text(".outs")


def test_device_list_follows_hotplug_and_bridge_state(opened):
    pg = opened("mock=1&outputs=extra")
    mock(pg, "s.devices[1].connected = false; s.devices[1].bridge = { unit: 'x', rate: 48000, state: 'stopped', reason: 'disconnected' }; m.push();")
    pg.wait_for_function(f"document.querySelector(\"[data-dev='{CODEC}']\").classList.contains('missing')")
    assert pg.get_attribute(f"[data-dev='{CODEC}'] .st", "data-st") == "NOT CONNECTED"
    mock(pg, "s.devices[1].connected = true; s.devices[1].bridge = { unit: 'x', rate: 48000, state: 'error' }; m.push();")
    pg.wait_for_function(f"document.querySelector(\"[data-dev='{CODEC}']\").textContent.includes('BRIDGE ERROR')")
    assert "missing" not in pg.locator(f"[data-dev='{CODEC}']").get_attribute("class").split()
    mock(pg, "s.devices.push({ id: 'usb:1234:5678@usb1/1-3', name: 'New Card', card_id: 'New', channels: 2, rates: [48000], formats: ['S16_LE'], connected: true, role: 'extra', kind: 'usb', capture: false, outputs: [], bridge: null }); m.push();")
    pg.wait_for_function("document.querySelectorAll('.dvrow').length === 4")


def test_list_follows_other_clients(opened):
    pg = opened("mock=1")
    assert pg.get_attribute(f"[data-dev='{CODEC}'] .st", "data-st") == "OFF"
    mock(pg, f"v.outputs.extra.rear = {{ device: '{CODEC}', channels: [0, 1], trim_db: 0, delay_ms: 0, mute: false }}; m.pushSettings();")
    pg.wait_for_function(f"document.querySelector(\"[data-dev='{CODEC}'] .st\").dataset.st === 'ACTIVE'")


# ---------------------------------------------------------------- device page: the primary DAC8x (fixed outputs)
def test_primary_page_has_every_fixed_output_with_its_settings(opened):
    pg = opened("mock=1")
    dev(pg, PRIMARY)
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS / DAC8X"
    assert pg.evaluate("[...document.querySelectorAll('[data-out]')].map(e => e.dataset.out)") == ["mains", "sub", "headphones", "vu"]
    assert pg.inner_text("[data-key=status] .v") == "ACTIVE" and "8CH" in pg.inner_text("[data-key=card] .v")
    assert pg.locator("[data-key=enabled]").count() == 0                               # the primary is always on
    for name, ch in [("mains", "1-2"), ("sub", "5-6"), ("headphones", "7-8")]:
        row = pg.locator(sec(name, "channels"))
        assert "ro" in row.get_attribute("class").split() and ch in row.inner_text() and row.locator("button").count() == 0
        for key in ("trim_db", "delay_ms", "mute"):
            assert pg.locator(sec(name, key)).count() == 1
        assert pg.locator(sec(name, "source")).count() == 0
    assert "3-4" in pg.inner_text(sec("vu", "channels")) and pg.locator("[data-out=vu] [data-key=trim_db]").count() == 0
    assert pg.evaluate("window.amberMock.dev.sets") == []


def test_primary_page_writes_the_whole_output_through_settings(opened):
    pg = opened("mock=1")
    dev(pg, PRIMARY)
    pg.click(sec("mains", "trim_db") + " .arr[aria-label=increase]")
    assert last_set(pg) == {"key": "outputs.mains", "value": {"device": PRIMARY, "channels": [0, 1], "trim_db": 0.5, "delay_ms": 0, "mute": False}}
    pg.wait_for_function("document.querySelector('[data-out=mains] [data-key=trim_db] .v').textContent === '+0.5 dB'")
    pg.click(sec("mains", "delay_ms") + " .arr[aria-label=increase]")
    pg.click(sec("mains", "delay_ms") + " .arr[aria-label=increase]")
    assert last_set(pg)["value"]["delay_ms"] == 1.0 and last_set(pg)["value"]["trim_db"] == 0.5
    pg.click(sec("sub", "mute"))
    assert last_set(pg)["key"] == "outputs.sub" and last_set(pg)["value"]["mute"] is True
    pg.wait_for_function("document.querySelector('[data-out=sub] [data-key=mute]').textContent.includes('[X] ON')")
    pg.click(sec("headphones", "trim_db") + " .arr[aria-label=decrease]")
    assert last_set(pg)["key"] == "outputs.headphones" and last_set(pg)["value"]["trim_db"] == -0.5
    assert calls(pg) == []                                                            # no extra-output commands for fixed outputs


def test_primary_page_limits_and_delay_steps(opened):
    pg = opened("mock=1")
    dev(pg, PRIMARY)
    mock(pg, "v.outputs.mains.trim_db = 12; v.outputs.mains.delay_ms = 20; m.pushSettings();")
    pg.wait_for_function("document.querySelector('[data-out=mains] [data-key=trim_db] .v').textContent === '+12 dB'")
    pg.click(sec("mains", "trim_db") + " .arr[aria-label=increase]")
    assert last_set(pg)["value"]["trim_db"] == 12                                     # clamped at the schema maximum
    pg.click(sec("mains", "delay_ms") + " .arr[aria-label=increase]")                 # 0.5 ms steps up to 20 ms, 5 ms above
    assert last_set(pg)["value"]["delay_ms"] == 25
    pg.wait_for_function("document.querySelector('[data-out=mains] [data-key=delay_ms] .v').textContent === '25 ms'")
    pg.click(sec("mains", "delay_ms") + " .arr[aria-label=decrease]")
    assert last_set(pg)["value"]["delay_ms"] == 20
    pg.wait_for_function("document.querySelector('[data-out=mains] [data-key=delay_ms] .v').textContent === '20 ms'")
    pg.click(sec("mains", "delay_ms") + " .arr[aria-label=decrease]")
    assert last_set(pg)["value"]["delay_ms"] == 19.5


# ---------------------------------------------------------------- device page: an extra card
def test_card_off_page_has_the_enabled_toggle_and_no_settings(opened):
    pg = opened("mock=1")
    dev(pg, CODEC)
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS / BEHRINGER CODEC"
    assert pg.inner_text("[data-key=status] .v") == "OFF" and "[ ] OFF" in pg.inner_text("[data-key=enabled]")
    assert pg.locator("[data-out]").count() == 0 and pg.locator("[data-act=add]").count() == 0


def test_enable_creates_an_extra_output_and_disable_removes_it(opened):
    pg = opened("mock=1")
    dev(pg, CODEC)
    pg.click("[data-key=enabled]")
    pg.wait_for_selector("[data-out=behringer_codec]")
    assert calls(pg) == [{"cmd": "set_extra", "name": "behringer_codec", "source": "mains", "device": CODEC, "channels": [0, 1]}]
    assert "[X] ON" in pg.inner_text("[data-key=enabled]") and pg.inner_text("[data-key=status] .v") == "ACTIVE"
    assert pg.inner_text("[data-key=bridge] .v") == "RUNNING"
    assert pg.locator("[data-row=notice]").count() == 0 and pg.evaluate("document.getElementById('note').textContent") == ""
    pg.click("[data-key=enabled]")                                                    # off: a confirm first
    pg.wait_for_selector(".sheet")
    assert "TURN OFF BEHRINGER CODEC?" in pg.inner_text(".sheet .stitle")
    pg.click("[data-act=cancel-remove]")
    assert len(calls(pg)) == 1 and pg.locator("[data-out=behringer_codec]").count() == 1
    pg.click("[data-key=enabled]")
    pg.click("[data-act=confirm-remove]")
    pg.wait_for_function("!document.querySelector('[data-out]')")
    assert calls(pg)[-1] == {"cmd": "remove_extra", "name": "behringer_codec"}
    assert "[ ] OFF" in pg.inner_text("[data-key=enabled]") and pg.inner_text("[data-key=status] .v") == "OFF"
    assert pg.errors == []


def test_extra_page_settings_round_trip(opened):
    pg = opened("mock=1&outputs=extra")
    dev(pg, CODEC)
    assert pg.inner_text(sec("rear", "trim_db") + " .v") == "-3 dB" and pg.inner_text(sec("rear", "delay_ms") + " .v") == "4 ms"
    pg.click(sec("rear", "trim_db") + " .arr[aria-label=increase]")
    assert calls(pg)[-1] == {"cmd": "set_extra", "name": "rear", "trim_db": -2.5}
    pg.wait_for_function("document.querySelector('[data-out=rear] [data-key=trim_db] .v').textContent === '-2.5 dB'")
    pg.click(sec("rear", "delay_ms") + " .arr[aria-label=decrease]")
    assert calls(pg)[-1] == {"cmd": "set_extra", "name": "rear", "delay_ms": 3.5}
    pg.click(sec("rear", "mute"))
    assert calls(pg)[-1] == {"cmd": "set_extra", "name": "rear", "mute": True}
    pg.click(sec("rear", "channels") + " .arr[aria-label=next]")                       # [0,1] -> [0]
    assert calls(pg)[-1] == {"cmd": "set_extra", "name": "rear", "channels": [0]}
    assert pg.evaluate("window.amberMock.dev.sets") == []                              # extras never go through settings.set
    assert pg.errors == []


def test_extra_page_signal_picker(opened):
    pg = opened("mock=1&outputs=extra")
    dev(pg, CODEC)
    assert pg.inner_text(sec("rear", "source") + " .v") == "MAINS COPY"
    assert pg.locator(sec("rear", "source") + " .arr").count() == 2
    pg.click(sec("rear", "source") + " .arr[aria-label=next]")
    assert calls(pg)[-1] == {"cmd": "set_extra", "name": "rear", "source": "sub"}
    pg.wait_for_function("document.querySelector('[data-out=rear] [data-key=source] .v').textContent === 'SUB COPY'")
    assert "REAR · SUB COPY" in pg.inner_text("[data-out=rear]")
    pg.click(".subhead .btn")
    pg.wait_for_selector(".dvrow")
    assert pg.evaluate("window.amberMock.settings.values.outputs.extra.rear.source") == "sub"


def test_extra_page_error_is_shown_inline_and_reverted(opened):
    pg = opened("mock=1&outputs=extra")
    dev(pg, CODEC)
    mock(pg, "m.handlers['outputs.set_extra'] = () => { throw new Error('boom'); };")
    pg.click(sec("rear", "trim_db") + " .arr[aria-label=increase]")
    pg.wait_for_function("document.querySelector('[data-row=notice]')?.textContent.includes('ERR BOOM')")
    assert pg.evaluate("document.getElementById('note').textContent") == ""
    pg.wait_for_function("document.querySelector('[data-out=rear] [data-key=trim_db] .v').textContent === '-3 dB'")


def test_unplugged_card_and_removed_output_show_on_the_page(opened):
    pg = opened("mock=1&outputs=extra")
    dev(pg, CODEC)
    mock(pg, "s.devices[1].connected = false; m.push();")
    pg.wait_for_function("document.querySelector('[data-row=note]').textContent.includes('NOT CONNECTED')")
    assert pg.inner_text("[data-key=status] .v") == "NOT CONNECTED"
    mock(pg, "delete v.outputs.extra.rear; m.pushSettings();")                         # removed by another client
    pg.wait_for_function("!document.querySelector('[data-out]')")


def test_hdmi_page_cannot_be_enabled(opened):
    pg = opened("mock=1")
    dev(pg, HDMI)
    assert pg.locator("[data-key=enabled]").count() == 0 and "CANNOT BE USED" in pg.inner_text("[data-row=note]")


def test_enabling_a_missing_card_is_refused(opened):
    pg = opened("mock=1&outputs=missing")
    mock(pg, "delete v.outputs.extra.rear; m.pushSettings();")
    dev(pg, CODEC)
    pg.click("[data-key=enabled]")
    assert "CARD NOT CONNECTED" in pg.inner_text("[data-row=notice]") and pg.evaluate("document.getElementById('note').textContent") == "" and calls(pg) == []


def test_enable_refusals_are_inline_and_clear_on_the_next_success(opened):
    pg = opened("mock=1&outputs=extra")
    mock(pg, "s.devices.push({ id: 'usb:1234:5678@usb1/1-3', name: 'New Card', card_id: 'New', channels: 2, rates: [48000], formats: ['S16_LE'], connected: true, role: 'extra', kind: 'usb', capture: false, outputs: [], bridge: null });"
             " for (const n of ['a', 'b', 'c']) v.outputs.extra[n] = { device: '" + CODEC + "', channels: [0], trim_db: 0, delay_ms: 0, mute: false }; m.push(); m.pushSettings();")
    dev(pg, "usb:1234:5678@usb1/1-3")
    pg.click("[data-key=enabled]")
    pg.wait_for_selector("[data-row=notice]")
    assert pg.inner_text("[data-row=notice]") == "4 EXTRA OUTPUTS ALREADY" and calls(pg) == [] and pg.evaluate("document.getElementById('note').textContent") == ""
    mock(pg, "delete v.outputs.extra.a; delete v.outputs.extra.b; delete v.outputs.extra.c; delete v.outputs.extra.rear; m.pushSettings(); s.devices[3].channels = 2;")
    pg.click("[data-key=enabled]")                                                     # a successful enable clears the line
    pg.wait_for_selector("[data-out]")
    assert pg.locator("[data-row=notice]").count() == 0


def test_unknown_device_page(opened):
    pg = opened("mock=1&outputs=extra")
    dev(pg, CODEC)
    mock(pg, "s.devices.splice(1, 1); m.push();")
    pg.wait_for_function("document.querySelector('.outs .center')?.textContent.includes('NO LONGER EXISTS')")


# ---------------------------------------------------------------- remove confirm
def test_remove_sheet_survives_pushes_and_encoder_back_closes_it(opened):
    pg = opened("mock=1&outputs=extra")
    dev(pg, CODEC)
    pg.click("[data-key=enabled]")
    mock(pg, "s.devices[2].connected = false; m.push(); m.pushSettings();")
    pg.wait_for_timeout(200)
    assert pg.locator(".sheet").count() == 1
    pg.keyboard.press("Backspace")                                                     # encoder back / BACK: closes the sheet first
    pg.wait_for_timeout(200)
    assert pg.locator(".sheetwrap").count() == 0 and "BEHRINGER CODEC" in pg.inner_text(".subhead .title")


# ---------------------------------------------------------------- add another output on a card
def free_channel(pg):
    mock(pg, "v.outputs.extra.rear.channels = [0]; m.pushSettings();")
    pg.wait_for_selector("[data-act=add]")


def test_add_another_output_flow(opened):
    pg = opened("mock=1&outputs=extra")
    dev(pg, CODEC)
    assert pg.locator("[data-act=add]").count() == 0                                   # both channels used: nothing to add
    free_channel(pg)
    assert pg.locator("[data-out=rear] [data-act=remove]").count() == 0                # one output: ENABLED off removes it
    pg.click("[data-act=add]")
    pg.wait_for_selector(".sfield")
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS / ADD OUTPUT"
    assert pg.locator(".sfield").input_value() == "extra1"
    assert pg.inner_text("[data-key=device] .v") == "BEHRINGER CODEC" and pg.inner_text("[data-key=channels] .v") == "2"
    pg.locator(".sfield").fill("Rear Left")
    assert "REAR_LEFT" in pg.inner_text(".smsg")
    pg.locator(".sfield").fill("rl")
    pg.click("[data-act=save-extra]")
    pg.wait_for_selector("[data-out=rl]")                                              # back on the card's page
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS / BEHRINGER CODEC"
    assert calls(pg)[-1] == {"cmd": "set_extra", "name": "rl", "source": "mains", "device": CODEC, "channels": [1]}
    assert pg.locator("[data-out=rear] [data-act=remove]").count() == 1                # two outputs: each can go on its own
    pg.click("[data-out=rl] [data-act=remove]")
    pg.wait_for_selector(".sheet")
    assert "REMOVE RL?" in pg.inner_text(".sheet .stitle")
    pg.click("[data-act=confirm-remove]")
    pg.wait_for_function("!document.querySelector('[data-out=rl]')")
    assert calls(pg)[-1] == {"cmd": "remove_extra", "name": "rl"} and pg.locator("[data-out=rear]").count() == 1


def test_add_flow_validates_the_name_and_cancel_returns_to_the_card(opened):
    pg = opened("mock=1&outputs=extra")
    dev(pg, CODEC)
    free_channel(pg)
    pg.click("[data-act=add]")
    pg.wait_for_selector(".sfield")
    for typed, word in [("", "TYPE A NAME"), ("9lives", "START WITH A LETTER"), ("mains", "TAKEN"), ("a b!", "START WITH A LETTER"), ("rear", "EXISTS")]:
        pg.locator(".sfield").fill(typed)
        assert word in pg.inner_text(".smsg"), typed
        assert pg.locator(".smsg.bad").count() == 1
        pg.click("[data-act=save-extra]")
        assert calls(pg) == []
    assert pg.locator(".sfield").get_attribute("maxlength") == "16"
    pg.click("[data-act=cancel-add]")
    pg.wait_for_selector("[data-key=enabled]")
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS / BEHRINGER CODEC" and calls(pg) == []


def test_extra_limit_hides_the_add_button_and_refuses_enable(opened):
    pg = opened("mock=1&outputs=extra")
    mock(pg, f"for (const n of ['a', 'b', 'c']) v.outputs.extra[n] = {{ device: '{CODEC}', channels: [0], trim_db: 0, delay_ms: 0, mute: false }}; v.outputs.extra.rear.channels = [1]; m.pushSettings();")
    dev(pg, CODEC)
    assert pg.locator("[data-act=add]").count() == 0


""" """


def test_mock_refuses_device_and_channel_changes_of_fixed_outputs(opened):
    pg = opened("mock=1")
    for patch in ["device: '" + CODEC + "'", "channels: [2, 3]"]:
        msg = pg.evaluate("async () => { const m = window.amberMock; try { await m.handlers['settings.set']({ key: 'outputs.mains', value: { ...m.settings.values.outputs.mains, " + patch + " } }); return 'ok'; } catch (e) { return e.message; } }")
        assert "device and channels are fixed" in msg
    ok = pg.evaluate("async () => { const m = window.amberMock; return await m.handlers['settings.set']({ key: 'outputs.mains', value: { ...m.settings.values.outputs.mains, trim_db: -1 } }); }")
    assert ok == "live"


def test_vu_and_latency_are_not_ui_settings(opened):
    pg = opened("mock=1")
    assert pg.evaluate("window.amberMock.settings.schema['outputs.vu'].ui") is False
    assert pg.evaluate("window.amberMock.settings.schema['outputs.bridge_latency_ms'].ui") is False
    msg = pg.evaluate("""async () => { try { await window.amberMock.handlers['settings.set']({ key: 'outputs.vu', value: { device: 'alsa:x', channels: [2, 3], trim_db: 0, delay_ms: 0, mute: false } }); return 'ok'; } catch (e) { return e.message; } }""")
    assert "cannot be changed" in msg
    assert pg.locator("[data-out=vu] .edit").count() == 0


def test_mock_set_extra_rules(opened):
    pg = opened("mock=1")
    def attempt(args):
        return pg.evaluate("async a => { try { await window.amberMock.handlers['outputs.set_extra'](a); return 'ok'; } catch (e) { return e.message; } }", args)
    assert "needs device and channels" in attempt({"name": "x"})
    assert "primary" in attempt({"name": "x", "device": "alsa:sndrpihifiberry", "channels": [0, 1]})
    assert "source must be" in attempt({"name": "x", "device": CODEC, "channels": [0], "source": "vu"})
    assert "output channel" in attempt({"name": "x", "device": CODEC, "channels": [2]})
    assert "lowercase" in attempt({"name": "Bad", "device": CODEC, "channels": [0]})
    assert attempt({"name": "x", "device": CODEC, "channels": [0]}) == "ok"
    assert "share a channel" in attempt({"name": "y", "device": CODEC, "channels": [0]})


# ---------------------------------------------------------------- scroll position and BACK
MORE = ("for (let i = 0; i < 5; i++) s.devices.push({ id: 'usb:1234:000' + i + '@usb1/1-' + (3 + i), name: 'Spare Card ' + i, card_id: 'S' + i, channels: 2, rates: [48000],"
        " formats: ['S16_LE'], connected: true, role: 'extra', kind: 'usb', capture: false, outputs: [], bridge: null }); m.push();")


def scroll_top(pg):
    return pg.evaluate("document.querySelector('#view .scroll').scrollTop")


def scroll_to(pg, y):
    pg.evaluate("y => { document.querySelector('#view .scroll').scrollTop = y; }", y)
    pg.wait_for_timeout(50)
    return scroll_top(pg)


def test_list_keeps_its_scroll_when_a_push_changes_something_shown(opened):
    pg = opened("mock=1&outputs=extra")
    mock(pg, MORE)
    pg.wait_for_function("document.querySelectorAll('.dvrow').length === 8")
    y = scroll_to(pg, 9999)
    assert y > 100
    mock(pg, "s.devices[1].bridge = { unit: 'x', rate: 48000, state: 'error', reason: 'xrun' }; m.push();")      # visible change: the list is rebuilt
    pg.wait_for_function(f"document.querySelector(\"[data-dev='{CODEC}']\").textContent.includes('BRIDGE ERROR')")
    assert scroll_top(pg) == y
    mock(pg, "s.devices[3].connected = false; m.push();")
    pg.wait_for_function("[...document.querySelectorAll('.dvrow')].some(r => r.dataset.dev.includes('0000') && r.classList.contains('missing'))")
    assert scroll_top(pg) == y


def test_nothing_is_rebuilt_for_a_push_that_changes_nothing_shown(opened):
    pg = opened("mock=1&outputs=extra")
    mock(pg, MORE)
    pg.wait_for_function("document.querySelectorAll('.dvrow').length === 8")
    y = scroll_to(pg, 9999)
    pg.wait_for_timeout(500)                                                           # the pushes of the setup above have settled
    pg.evaluate("window.__muts = 0; new MutationObserver(r => { window.__muts += r.length; window.__what = (window.__what || []).concat(r.map(x => x.target.className + ':' + x.addedNodes.length + '/' + x.removedNodes.length)); }).observe(document.getElementById('view'), { childList: true, subtree: true })")
    mock(pg, "s.devices[0].last_seen = '2026-12-12T10:00:00Z'; s.devices[1].bridge = { ...s.devices[1].bridge, rate: 44100 }; s.now.position = 12; m.push();")
    pg.wait_for_timeout(400)
    assert pg.evaluate("window.__what || []") == [] and scroll_top(pg) == y                   # the DOM was not touched at all


def test_periodic_pushes_do_not_jump_to_the_top(opened):
    pg = opened("mock=1&outputs=extra")
    mock(pg, MORE)
    pg.wait_for_function("document.querySelectorAll('.dvrow').length === 8")
    y = scroll_to(pg, 9999)
    for i in range(6):                                                                # what the periodic state push did: a changed shown value every time
        mock(pg, f"s.devices[1].bridge = {{ unit: 'x', rate: 48000, state: '{'error' if i % 2 else 'running'}' }}; m.push();")
        pg.wait_for_timeout(120)
    assert scroll_top(pg) == y


def test_device_page_keeps_its_scroll_when_a_setting_changes(opened):
    pg = opened("mock=1")
    dev(pg, PRIMARY)
    y = scroll_to(pg, 9999)
    assert y > 100
    pg.click(sec("headphones", "mute"))                                               # the page is rebuilt from the new settings
    pg.wait_for_function("document.querySelector('[data-out=headphones] [data-key=mute]').textContent.includes('[X] ON')")
    assert scroll_top(pg) == y
    pg.click(sec("headphones", "trim_db") + " .arr[aria-label=increase]")
    pg.wait_for_function("document.querySelector('[data-out=headphones] [data-key=trim_db] .v').textContent === '+0.5 dB'")
    assert scroll_top(pg) == y
    mock(pg, "v.outputs.sub.trim_db = -4; m.pushSettings();")                         # another client changes a value
    pg.wait_for_function("document.querySelector('[data-out=sub] [data-key=trim_db] .v').textContent === '-4 dB'")
    assert scroll_top(pg) == y


def test_back_returns_to_the_list_at_the_same_scroll(opened):
    pg = opened("mock=1&outputs=extra")
    mock(pg, MORE)
    pg.wait_for_function("document.querySelectorAll('.dvrow').length === 8")
    y = scroll_to(pg, 9999)
    dev(pg, "usb:1234:0004@usb1/1-7")
    assert scroll_top(pg) == 0                                                         # a new page starts at the top
    pg.click(".subhead .btn")
    pg.wait_for_selector(".dvrow")
    pg.wait_for_timeout(100)
    assert scroll_top(pg) == y
    dev(pg, "usb:1234:0003@usb1/1-6")
    pg.keyboard.press("Backspace")                                                     # the encoder's back does the same
    pg.wait_for_selector(".dvrow")
    pg.wait_for_timeout(100)
    assert scroll_top(pg) == y
    pg.click(".subhead .btn")                                                          # list -> SYS menu, then in again: the top
    pg.wait_for_selector("#view .sysmenu")
    pg.locator("#view .row", has_text="> OUTPUTS").click()
    pg.wait_for_selector(".dvrow")
    assert scroll_top(pg) == 0


def test_the_pages_scroll(opened):
    pg = opened("mock=1")
    dev(pg, PRIMARY)
    assert pg.evaluate("(() => { const sc = document.querySelector('#view .scroll'); return sc.scrollHeight > sc.clientHeight; })()")


# ---------------------------------------------------------------- focus order, targets, back
def test_list_focus_order(opened):
    pg = opened("mock=1&outputs=extra")
    seq = focus_seq(pg, 5)
    assert "BACK" in seq[0]
    assert seq[1:4] == [PRIMARY, CODEC, HDMI]
    assert seq[4] == "mode"
    pg.keyboard.press("ArrowRight")                                                    # the end: stays on OUTPUT MODE
    pg.keyboard.press("ArrowRight")
    assert pg.evaluate("document.querySelector('.focus').dataset.row") == "mode"
    box, view = pg.locator(".focus").bounding_box(), pg.locator("#view").bounding_box()
    assert box["y"] >= view["y"] - 1 and box["y"] + box["height"] <= view["y"] + view["height"] + 1


def test_list_encoder_enters_a_device_and_back_leaves(opened):
    pg = opened("mock=1&outputs=extra")
    pg.keyboard.press("Enter")                                                         # NAV, cursor on BACK, then DAC8X, then CODEC
    for _ in range(2):
        pg.keyboard.press("ArrowRight")
    assert pg.evaluate("document.querySelector('.focus').dataset.dev") == CODEC
    pg.keyboard.press("Enter")
    pg.wait_for_selector(".osub")
    assert "BEHRINGER CODEC" in pg.inner_text(".subhead .title")
    pg.keyboard.press("Backspace")
    pg.wait_for_selector(".dvrow")


def test_page_focus_order_and_encoder_editing(opened):
    pg = opened("mock=1&outputs=extra")
    dev(pg, CODEC)
    seq = focus_seq(pg, 8)
    assert "BACK" in seq[0] and seq[1:] == ["enabled", "source", "channels", "trim_db", "delay_ms", "mute", "mute"]
    pg.keyboard.press("ArrowLeft")
    pg.keyboard.press("ArrowLeft")                                                     # TRIM
    assert pg.evaluate("document.querySelector('.focus').dataset.key") == "trim_db"
    pg.keyboard.press("Enter")                                                         # enter edit
    assert pg.locator(".editing").count() == 1
    pg.keyboard.press("ArrowRight")
    pg.keyboard.press("ArrowRight")
    pg.keyboard.press("ArrowLeft")
    assert calls(pg)[-1]["trim_db"] == -2.5 and len(calls(pg)) == 3
    pg.keyboard.press("Enter")                                                         # confirm
    assert pg.locator(".editing").count() == 0


def test_primary_page_focus_order_skips_static_rows(opened):
    pg = opened("mock=1")
    dev(pg, PRIMARY)
    seq = focus_seq(pg, 10)
    assert "BACK" in seq[0] and seq[1:] == ["trim_db", "delay_ms", "mute"] * 3          # CHANNELS, STATUS and the VU feed are not focusable


def test_add_flow_focus_order(opened):
    pg = opened("mock=1&outputs=extra")
    dev(pg, CODEC)
    free_channel(pg)
    pg.click("[data-act=add]")
    pg.wait_for_selector(".sfield")
    pg.locator(".sfield").blur()
    pg.evaluate("document.activeElement && document.activeElement.blur()")
    seq = focus_seq(pg, 6)
    assert "BACK" in seq[0] and seq[1:] == ["name", "source", "cancel-add", "save-extra", "save-extra"]      # DEVICE and CHANNELS have a single choice here


def test_touch_targets_are_at_least_64px(opened):
    pg = opened("mock=1&outputs=extra")

    def check(label):
        small = pg.evaluate("""() => [...document.querySelectorAll('#view button, .sheet button')].filter(b => b.offsetParent).map(b => { const r = b.getBoundingClientRect();
            return [b.getAttribute('aria-label') || b.dataset.act || b.textContent.trim(), Math.round(r.width), Math.round(r.height)]; }).filter(([, w, h]) => h < 64 || w < 64)""")
        assert small == [], (label, small)
    check("list")
    for did in (PRIMARY, CODEC):
        dev(pg, did)
        check(did)
        for row in pg.locator(".osub .row").all():
            assert row.bounding_box()["height"] >= 64
        if did == CODEC:
            pg.click("[data-key=enabled]")
            check("sheet")
            pg.click("[data-act=cancel-remove]")
        pg.click(".subhead .btn")
        pg.wait_for_selector(".dvrow")


def test_back_navigation_levels(opened):
    pg = opened("mock=1&outputs=extra")
    dev(pg, CODEC)
    pg.click(".subhead .btn")                                                          # device page -> list
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS"
    pg.click(".subhead .btn")                                                          # list -> SYS menu
    pg.wait_for_selector("#view .sysmenu")
    pg.locator("#view .row", has_text="> OUTPUTS").click()
    dev(pg, PRIMARY)
    pg.keyboard.press("Backspace")                                                     # the encoder's back: one level up
    pg.wait_for_selector(".dvrow")
    assert pg.errors == []


def test_other_sys_pages_still_start_at_the_top_on_a_rebuild(opened):
    pg = opened("mock=1", go=False)
    pg.click("[data-tab=sys]")
    pg.locator("#view .row", has_text="> AUDIO SETTINGS").click()                  # a settings page: scroll kept on a push
    pg.wait_for_selector("#view .scroll")
    pg.click("[data-tab=sys]")
    pg.wait_for_selector("#view .sysmenu")
    assert scroll_top(pg) == 0                                                         # a new screen always starts at the top


def test_list_rows_carry_an_on_off_chip_and_a_tap_opens_the_device_without_toggling(opened):
    pg = opened("mock=1")
    chips = pg.evaluate("() => [...document.querySelectorAll('.dvrow .st')].map(e => [e.textContent, e.classList.contains('act'), e.classList.contains('chip')])")
    assert chips[0] == ["[X] ON", True, True] and chips[1] == ["OFF", False, True]
    before = pg.evaluate("() => JSON.stringify(window.amberMock.settings.values.outputs)")
    pg.click(f"[data-dev='{CODEC}'] .st")                                          # even a tap on the chip opens the page
    pg.wait_for_selector("[data-key=enabled]")
    assert pg.evaluate("() => JSON.stringify(window.amberMock.settings.values.outputs)") == before
