"""SYS > OUTPUTS: device list, output rows, output editor (fixed and extra), add-extra flow, remove confirm, encoder focus order, 64 px targets (mock mode)."""
import functools
import http.server
import threading
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

SHELL = Path(__file__).resolve().parents[2] / "shell"
CODEC = "usb:08bb:2902@usb1/1-2"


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
        pg.wait_for_selector(".now .title")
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


def edit(pg, name):
    pg.click(f"[data-out={name}] .edit")
    pg.wait_for_selector(".osub")


def mock(pg, js):
    return pg.evaluate("() => { const m = window.amberMock, s = m.state, v = m.settings.values; " + js + " }")


def last_set(pg):
    return pg.evaluate("window.amberMock.dev.sets.at(-1)")


def calls(pg):
    return pg.evaluate("window.amberMock.dev.outputCalls")


def focus_seq(pg, n):
    pg.keyboard.press("ArrowRight")                                          # the first turn only reveals the cursor
    seq = []
    for _ in range(n):
        seq.append(pg.evaluate("""() => { const f = document.querySelector('.focus'); if (!f) return null;
            return f.dataset.key || f.dataset.act || (f.classList.contains('edit') ? 'EDIT:' + f.closest('[data-out]').dataset.out : f.textContent.trim()); }"""))
        pg.keyboard.press("ArrowRight")
    return seq


# ---------------------------------------------------------------- SYS row and device list
def test_sys_row_and_subtitle(opened):
    pg = opened("mock=1&outputs=extra", go=False)
    pg.click("[data-tab=sys]")
    names = pg.locator("#view .row > span:first-child").all_inner_texts()
    assert [n.replace("> ", "") for n in names] == ["ROOM CORRECTION", "OUTPUT MODE", "OUTPUTS", "AUDIO SETTINGS", "DISPLAY & IDLE", "NETWORK", "UPDATE", "POWER DOWN"]
    assert "3 DEVICES · 1 EXTRA" in pg.locator("#view .row", has_text="> OUTPUTS").inner_text()
    pg2 = opened("mock=1", go=False)
    pg2.click("[data-tab=sys]")
    assert "3 DEVICES · NO EXTRAS" in pg2.locator("#view .row", has_text="> OUTPUTS").inner_text()


def test_menu_scrolls_to_power_down_with_the_encoder(opened):
    pg = opened("mock=1", go=False)
    pg.click("[data-tab=sys]")
    pg.keyboard.press("ArrowRight")
    for _ in range(7):
        pg.keyboard.press("ArrowRight")
    assert "POWER DOWN" in pg.locator("#view .focus").inner_text()
    box, view = pg.locator("#view .focus").bounding_box(), pg.locator("#view").bounding_box()
    assert box["y"] + box["height"] <= view["y"] + view["height"] + 1


def test_device_list(opened):
    pg = opened()
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS"
    rows = pg.locator(".odev")
    assert rows.count() == 3
    t = [rows.nth(i).inner_text().replace("\n", " | ") for i in range(3)]
    assert "DAC8X" in t[0] and "PRIMARY" in t[0] and "8CH" in t[0] and "44.1-192K" in t[0] and "BRIDGE RUNNING" in t[0]
    assert "BEHRINGER CODEC" in t[1] and "EXTRA" in t[1] and "2CH" in t[1] and "32-48K" in t[1] and "BRIDGE RUNNING" in t[1]
    assert "HDMI" in t[2] and "BRIDGE" not in t[2]


def test_missing_device_is_dimmed_with_stopped_bridge(opened):
    pg = opened("mock=1&outputs=missing")
    codec = pg.locator(f"[data-dev='{CODEC}']")
    assert "missing" in codec.get_attribute("class").split()
    text = codec.inner_text()
    assert "MISSING" in text and "BRIDGE STOPPED" in text and "DISCONNECTED" in text
    assert "MISSING" in pg.locator("[data-out=rear]").inner_text()                 # the output row says so too


def test_loopback_cards_are_hidden(opened):
    pg = opened()
    mock(pg, "s.devices.push({ id: 'alsa:Loopback', name: 'Loopback', card_id: 'Loopback', channels: 8, rates: [48000], formats: ['S32_LE'], connected: true, role: null, kind: 'platform', capture: true, outputs: [], bridge: null }); m.push();")
    pg.wait_for_timeout(200)
    assert pg.locator(".odev").count() == 3 and "LOOPBACK" not in pg.inner_text(".outs")


def test_device_list_follows_hotplug_and_bridge_state(opened):
    pg = opened("mock=1&outputs=extra")
    mock(pg, "s.devices[1].connected = false; s.devices[1].bridge = { unit: 'x', rate: 48000, state: 'stopped', reason: 'disconnected' }; m.push();")
    pg.wait_for_function(f"document.querySelector(\"[data-dev='{CODEC}']\").classList.contains('missing')")
    mock(pg, "s.devices[1].connected = true; s.devices[1].bridge = { unit: 'x', rate: 48000, state: 'error' }; m.push();")
    pg.wait_for_function(f"document.querySelector(\"[data-dev='{CODEC}']\").textContent.includes('BRIDGE ERROR')")
    assert "missing" not in pg.locator(f"[data-dev='{CODEC}']").get_attribute("class").split()
    mock(pg, "s.devices.push({ id: 'usb:1234:5678@usb1/1-3', name: 'New Card', card_id: 'New', channels: 2, rates: [48000], formats: ['S16_LE'], connected: true, role: 'extra', kind: 'usb', capture: false, outputs: [], bridge: null }); m.push();")
    pg.wait_for_function("document.querySelectorAll('.odev').length === 4")
    assert "3 DEVICES" not in pg.inner_text(".outs")


# ---------------------------------------------------------------- output rows
def test_output_rows_and_badges(opened):
    pg = opened()
    assert pg.locator("[data-out]").evaluate_all("els => els.map(e => e.dataset.out)") == ["mains", "sub", "headphones", "vu", "rear"]
    assert "DAC8X · 1-2" in pg.locator("[data-out=mains]").inner_text()
    assert "DAC8X · 5-6" in pg.locator("[data-out=sub]").inner_text()
    assert "DAC8X · 7-8" in pg.locator("[data-out=headphones]").inner_text()
    assert "BEHRINGER CODEC · MAINS COPY" in pg.locator("[data-out=rear]").inner_text()
    assert pg.locator("[data-out=mains] .bdg").count() == 0                       # neutral: no badges
    assert pg.locator("[data-out=rear] [data-b=trim]").inner_text() == "-3 dB"
    assert pg.locator("[data-out=rear] [data-b=delay]").inner_text() == "4 ms"
    assert pg.locator("[data-out=rear] [data-b=mute]").count() == 0
    mock(pg, "v.outputs.extra.rear.mute = true; m.pushSettings();")
    pg.wait_for_selector("[data-out=rear] [data-b=mute]")
    assert pg.locator("[data-out=vu] .edit").count() == 0 and "FIXED" in pg.locator("[data-out=vu]").inner_text()


def test_latency_row_is_read_only_and_note_explains_extras(opened):
    pg = opened()
    row = pg.locator("[data-row=latency]")
    assert "MAINS DELAY WHEN EXTRAS ARE ON" in row.inner_text() and "15 MS" in row.inner_text()
    assert row.locator("button").count() == 0
    note = pg.inner_text(".outs .note")
    assert "SHARE ITS EQ AND VOLUME" in note and "LATENCY" in note and "BRIDGE" in note


def test_list_follows_other_clients(opened):
    pg = opened("mock=1")
    assert pg.locator("[data-out=rear]").count() == 0
    mock(pg, f"v.outputs.extra.rear = {{ device: '{CODEC}', channels: [0, 1], trim_db: 0, delay_ms: 0, mute: false }}; m.pushSettings();")
    pg.wait_for_selector("[data-out=rear]")
    mock(pg, "v.outputs.mains.trim_db = -6; m.pushSettings();")
    pg.wait_for_function("document.querySelector('[data-out=mains] [data-b=trim]')?.textContent === '-6 dB'")


# ---------------------------------------------------------------- editor: fixed outputs
def test_fixed_editor_writes_the_whole_output_through_settings(opened):
    pg = opened("mock=1")
    edit(pg, "mains")
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS / MAINS"
    assert pg.locator("[data-act=remove]").count() == 0                           # fixed outputs cannot be removed
    pg.click("[data-key=trim_db] .arr[aria-label=increase]")
    assert last_set(pg) == {"key": "outputs.mains", "value": {"device": "alsa:sndrpihifiberry", "channels": [0, 1], "trim_db": 0.5, "delay_ms": 0, "mute": False}}
    pg.wait_for_function("document.querySelector('[data-key=trim_db] .v').textContent === '+0.5 dB'")
    pg.click("[data-key=delay_ms] .arr[aria-label=increase]")
    pg.click("[data-key=delay_ms] .arr[aria-label=increase]")
    assert last_set(pg)["value"]["delay_ms"] == 1.0 and last_set(pg)["value"]["trim_db"] == 0.5
    pg.click("[data-key=mute]")
    assert last_set(pg)["value"]["mute"] is True
    pg.wait_for_function("document.querySelector('[data-key=mute]').textContent.includes('[X] ON')")
    assert calls(pg) == []                                                        # no extra-output commands for a fixed output


def test_fixed_editor_limits_and_delay_steps(opened):
    pg = opened("mock=1")
    edit(pg, "mains")
    mock(pg, "v.outputs.mains.trim_db = 12; v.outputs.mains.delay_ms = 20; m.pushSettings();")
    pg.wait_for_function("document.querySelector('[data-key=trim_db] .v').textContent === '+12 dB'")
    pg.click("[data-key=trim_db] .arr[aria-label=increase]")
    assert last_set(pg)["value"]["trim_db"] == 12                                 # clamped at the schema maximum
    pg.click("[data-key=delay_ms] .arr[aria-label=increase]")                     # 0.5 ms steps up to 20 ms, 5 ms above
    assert last_set(pg)["value"]["delay_ms"] == 25
    pg.wait_for_function("document.querySelector('[data-key=delay_ms] .v').textContent === '25 ms'")
    pg.click("[data-key=delay_ms] .arr[aria-label=decrease]")
    assert last_set(pg)["value"]["delay_ms"] == 20
    pg.wait_for_function("document.querySelector('[data-key=delay_ms] .v').textContent === '20 ms'")
    pg.click("[data-key=delay_ms] .arr[aria-label=decrease]")
    assert last_set(pg)["value"]["delay_ms"] == 19.5


def test_fixed_outputs_are_locked_to_the_dac8x(opened):
    pg = opened("mock=1")                                                          # even with a free CODEC: no device or channel choice
    for name, ch in [("mains", "1-2"), ("sub", "5-6"), ("headphones", "7-8")]:
        edit(pg, name)
        for key, text in [("device", "DAC8X"), ("channels", ch)]:
            row = pg.locator(f"[data-key={key}]")
            assert "ro" in row.get_attribute("class").split() and "locked" in row.get_attribute("class").split()
            assert row.locator("button").count() == 0 and pg.inner_text(f"[data-key={key}] .v") == text
        assert pg.locator("[data-key=source]").count() == 0
        assert pg.locator("[data-key=trim_db]").count() == 1 and pg.locator("[data-key=delay_ms]").count() == 1 and pg.locator("[data-key=mute]").count() == 1
        assert "FIXED" in pg.inner_text("[data-row=note]")
        pg.click(".subhead .btn")
        pg.wait_for_selector("[data-act=add]")
    assert pg.evaluate("window.amberMock.dev.sets") == []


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


# ---------------------------------------------------------------- editor: extra outputs
def test_extra_editor_uses_set_extra(opened):
    pg = opened()
    edit(pg, "rear")
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS / REAR"
    assert pg.inner_text("[data-key=trim_db] .v") == "-3 dB" and pg.inner_text("[data-key=delay_ms] .v") == "4 ms"
    pg.click("[data-key=trim_db] .arr[aria-label=increase]")
    assert calls(pg)[-1] == {"cmd": "set_extra", "name": "rear", "trim_db": -2.5}
    pg.wait_for_function("document.querySelector('[data-key=trim_db] .v').textContent === '-2.5 dB'")
    pg.click("[data-key=delay_ms] .arr[aria-label=decrease]")
    assert calls(pg)[-1] == {"cmd": "set_extra", "name": "rear", "delay_ms": 3.5}
    pg.click("[data-key=mute]")
    assert calls(pg)[-1] == {"cmd": "set_extra", "name": "rear", "mute": True}
    assert pg.evaluate("window.amberMock.dev.sets") == []                          # extras never go through settings.set
    pg.click("[data-key=channels] .arr[aria-label=next]")                          # [0,1] -> [0]
    assert calls(pg)[-1] == {"cmd": "set_extra", "name": "rear", "channels": [0]}
    assert pg.errors == []


def test_extra_editor_signal_picker(opened):
    pg = opened()
    edit(pg, "rear")
    assert pg.inner_text("[data-key=source] .v") == "MAINS COPY"
    assert pg.locator("[data-key=source] .arr").count() == 2
    pg.click("[data-key=source] .arr[aria-label=next]")
    assert calls(pg)[-1] == {"cmd": "set_extra", "name": "rear", "source": "sub"}
    pg.wait_for_function("document.querySelector('[data-key=source] .v').textContent === 'SUB COPY'")
    assert "SUB SIGNAL" in pg.inner_text("[data-row=note]")
    pg.click(".subhead .btn:not(.rm)")
    pg.wait_for_selector("[data-act=add]")
    assert "BEHRINGER CODEC · SUB COPY" in pg.inner_text("[data-out=rear]")
    assert pg.evaluate("window.amberMock.settings.values.outputs.extra.rear.source") == "sub"
    assert pg.errors == []


def test_extra_editor_error_is_toasted_and_reverted(opened):
    pg = opened()
    edit(pg, "rear")
    mock(pg, "const real = m.handlers['outputs.set_extra']; m.handlers['outputs.set_extra'] = () => { throw new Error('boom'); };")
    pg.click("[data-key=trim_db] .arr[aria-label=increase]")
    pg.wait_for_function("document.getElementById('toast').textContent.includes('ERR BOOM')")
    pg.wait_for_function("document.querySelector('[data-key=trim_db] .v').textContent === '-3 dB'")      # the optimistic value is rolled back


def test_removed_output_and_unplugged_card_show_up_in_the_editor(opened):
    pg = opened()
    edit(pg, "rear")
    mock(pg, "s.devices[1].connected = false; m.push();")
    pg.wait_for_function("document.querySelector('[data-row=note]').textContent.includes('NOT CONNECTED')")
    assert "(MISSING)" in pg.inner_text("[data-key=device] .v")
    mock(pg, "delete v.outputs.extra.rear; m.pushSettings();")                     # removed by another client
    pg.wait_for_function("document.querySelector('.outs .center')?.textContent.includes('NO LONGER EXISTS')")
    pg.click(".subhead .btn")
    pg.wait_for_selector("[data-act=add]")
    assert pg.locator("[data-out=rear]").count() == 0


# ---------------------------------------------------------------- remove confirm
def test_remove_confirm_cancel_keeps_and_confirm_removes(opened):
    pg = opened()
    edit(pg, "rear")
    pg.click("[data-act=remove]")
    pg.wait_for_selector(".sheet")
    assert "REMOVE REAR?" in pg.inner_text(".sheet .stitle")
    pg.click("[data-act=cancel-remove]")
    assert pg.locator(".sheetwrap").count() == 0 and calls(pg) == []
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS / REAR"
    pg.click("[data-act=remove]")
    pg.click("[data-act=confirm-remove]")
    pg.wait_for_selector("[data-act=add]")
    assert calls(pg) == [{"cmd": "remove_extra", "name": "rear"}]
    assert pg.locator("[data-out=rear]").count() == 0 and pg.locator(".sheetwrap").count() == 0
    assert "REMOVED REAR" in pg.inner_text("#toast")
    assert pg.evaluate("window.amberMock.state.devices[1].bridge") is None          # no mapping: no bridge


def test_remove_sheet_survives_pushes_and_encoder_back_closes_it(opened):
    pg = opened()
    edit(pg, "rear")
    pg.click("[data-act=remove]")
    mock(pg, "s.devices[2].connected = false; m.push(); m.pushSettings();")
    pg.wait_for_timeout(200)
    assert pg.locator(".sheet").count() == 1
    pg.keyboard.press("Backspace")                                                 # encoder back / BACK: closes the sheet first
    pg.wait_for_timeout(200)
    assert pg.locator(".sheetwrap").count() == 0 and "REAR" in pg.inner_text(".subhead .title")


# ---------------------------------------------------------------- add flow
def test_add_flow_saves_an_extra_output(opened):
    pg = opened("mock=1")
    pg.click("[data-act=add]")
    pg.wait_for_selector(".sfield")
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS / ADD EXTRA"
    assert pg.locator(".sfield").input_value() == "extra1"
    assert pg.locator(".sfield").evaluate("e => getComputedStyle(e).textTransform") == "uppercase"       # lowercase value, shown uppercase
    assert pg.inner_text("[data-key=device] .v") == "BEHRINGER CODEC" and pg.inner_text("[data-key=channels] .v") == "1-2"
    assert pg.inner_text("[data-key=source] .v") == "MAINS COPY"
    pg.click("[data-key=source] .arr[aria-label=next]")                           # SUB
    assert "SUB COPY" in pg.inner_text(".smsg")
    pg.click("[data-key=source] .arr[aria-label=previous]")
    pg.locator(".sfield").fill("Rear Left")
    assert "→" in pg.inner_text(".smsg") and "REAR_LEFT" in pg.inner_text(".smsg")
    pg.locator(".sfield").fill("REAR")
    pg.click("[data-act=save-extra]")
    pg.wait_for_selector("[data-out=rear]")
    assert calls(pg) == [{"cmd": "set_extra", "name": "rear", "source": "mains", "device": CODEC, "channels": [0, 1]}]
    assert "DAC8X" not in pg.inner_text("[data-out=rear]") and "BEHRINGER CODEC · MAINS COPY" in pg.inner_text("[data-out=rear]")
    assert "ADDED REAR" in pg.inner_text("#toast")
    assert "BRIDGE RUNNING" in pg.locator(f"[data-dev='{CODEC}']").inner_text()
    assert pg.evaluate("window.amberMock.state.devices[0].outputs") == ["mains", "vu", "sub", "headphones"]


def test_add_flow_validates_the_name(opened):
    pg = opened("mock=1")
    pg.click("[data-act=add]")
    pg.wait_for_selector(".sfield")
    for typed, word in [("", "TYPE A NAME"), ("9lives", "START WITH A LETTER"), ("mains", "TAKEN"), ("a b!", "START WITH A LETTER")]:
        pg.locator(".sfield").fill(typed)
        assert word in pg.inner_text(".smsg"), typed
        assert pg.locator(".smsg.bad").count() == 1
        pg.click("[data-act=save-extra]")
        assert calls(pg) == []
    assert pg.locator(".sfield").get_attribute("maxlength") == "16"                 # the field itself stops at 16 characters
    pg.locator(".sfield").fill("ok_1")
    assert pg.locator(".smsg.bad").count() == 0


def test_add_flow_refuses_existing_name_and_cancel_leaves_nothing(opened):
    pg = opened("mock=1&outputs=extra")
    mock(pg, f"v.outputs.extra.rear.channels = [0]; m.pushSettings();")           # one channel of the CODEC is free again
    pg.wait_for_function("document.querySelector('[data-out=rear]').textContent.includes('1')")
    pg.click("[data-act=add]")
    pg.wait_for_selector(".sfield")
    assert pg.inner_text("[data-key=channels] .v") == "2"                          # only the free channel is offered
    pg.locator(".sfield").fill("rear")
    assert "EXISTS" in pg.inner_text(".smsg")
    pg.click("[data-act=cancel-add]")
    pg.wait_for_selector("[data-act=add]")
    assert calls(pg) == [] and pg.inner_text(".subhead .title") == "SYS / OUTPUTS"


def test_add_is_refused_without_a_free_card_or_at_the_limit(opened):
    pg = opened("mock=1&outputs=extra")                                            # the only extra card is used up
    pg.click("[data-act=add]")
    assert "NO FREE USB CARD" in pg.inner_text("#toast") and pg.locator(".sfield").count() == 0
    pg2 = opened("mock=1")
    mock(pg2, f"for (const n of ['a', 'b', 'c', 'd']) v.outputs.extra[n] = {{ device: '{CODEC}', channels: [0], trim_db: 0, delay_ms: 0, mute: false }}; m.pushSettings();")
    pg2.wait_for_selector("[data-out=d]")
    pg2.click("[data-act=add]")
    assert "AT MOST 4" in pg2.inner_text("#toast") and pg2.locator(".sfield").count() == 0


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


# ---------------------------------------------------------------- focus order, targets, back



def test_list_focus_order(opened):
    pg = opened()
    seq = focus_seq(pg, 6)
    assert "BACK" in seq[0]
    assert seq[1:] == ["EDIT:mains", "EDIT:sub", "EDIT:headphones", "EDIT:rear", "add"]
    pg.keyboard.press("ArrowRight")                                                # the end: stays on ADD
    assert pg.evaluate("document.querySelector('.focus').dataset.act") == "add"
    box, view = pg.locator(".focus").bounding_box(), pg.locator("#view").bounding_box()
    assert box["y"] >= view["y"] - 1 and box["y"] + box["height"] <= view["y"] + view["height"] + 1      # scrolled into view


def test_editor_focus_order_and_encoder_editing(opened):
    pg = opened()
    edit(pg, "rear")
    seq = focus_seq(pg, 8)
    assert "BACK" in seq[0] and seq[1:] == ["source", "channels", "trim_db", "delay_ms", "mute", "remove", "remove"]
    pg.keyboard.press("ArrowLeft")
    pg.keyboard.press("ArrowLeft")
    pg.keyboard.press("ArrowLeft")                                                 # TRIM
    assert pg.evaluate("document.querySelector('.focus').dataset.key") == "trim_db"
    pg.keyboard.press("Enter")                                                     # enter edit
    assert pg.locator(".editing").count() == 1
    pg.keyboard.press("ArrowRight")
    pg.keyboard.press("ArrowRight")
    pg.keyboard.press("ArrowLeft")
    assert calls(pg)[-1]["trim_db"] == -2.5 and len(calls(pg)) == 3
    pg.keyboard.press("Enter")                                                     # confirm
    assert pg.locator(".editing").count() == 0


def test_fixed_editor_focus_order_skips_static_rows(opened):
    pg = opened("mock=1&outputs=extra")
    edit(pg, "mains")
    seq = focus_seq(pg, 4)
    assert "BACK" in seq[0] and seq[1:] == ["trim_db", "delay_ms", "mute"]          # DEVICE and CHANNELS are locked


def test_add_flow_focus_order(opened):
    pg = opened("mock=1")
    pg.click("[data-act=add]")
    pg.wait_for_selector(".sfield")
    pg.locator(".sfield").blur()
    pg.evaluate("document.activeElement && document.activeElement.blur()")
    seq = focus_seq(pg, 6)
    assert "BACK" in seq[0] and seq[1:] == ["name", "source", "channels", "cancel-add", "save-extra"]       # DEVICE has a single choice here


def test_touch_targets_are_at_least_64px(opened):
    pg = opened()
    def check(label):
        small = pg.evaluate("""() => [...document.querySelectorAll('#view button, .sheet button')].filter(b => b.offsetParent).map(b => { const r = b.getBoundingClientRect();
            return [b.getAttribute('aria-label') || b.dataset.act || b.textContent.trim(), Math.round(r.width), Math.round(r.height)]; }).filter(([, w, h]) => h < 64 || w < 64)""")
        assert small == [], (label, small)
    check("list")
    for name in ("mains", "rear"):
        pg.click(f"[data-out={name}] .edit")
        pg.wait_for_selector(".osub")
        check(name)
        for row in pg.locator(".osub .row").all():
            assert row.bounding_box()["height"] >= 64
        if name == "rear":
            pg.click("[data-act=remove]")
            check("remove sheet")
            pg.click("[data-act=cancel-remove]")
        pg.click(".subhead .btn")
        pg.wait_for_selector("[data-act=add]")
    pg2 = opened("mock=1")
    pg2.click("[data-act=add]")
    pg2.wait_for_selector(".sfield")
    pg2.locator(".sfield").blur()
    pg2.evaluate("document.activeElement && document.activeElement.blur()")
    small = pg2.evaluate("() => [...document.querySelectorAll('#view button, #view input')].map(b => [b.dataset.act || b.className, b.getBoundingClientRect().height]).filter(([, h]) => h < 52)")
    assert small == []
    check_add = pg2.evaluate("() => [...document.querySelectorAll('#view button')].map(b => [b.dataset.act || b.textContent.trim(), Math.round(b.getBoundingClientRect().height)]).filter(([, h]) => h < 64)")
    assert check_add == []


def test_back_navigation_levels(opened):
    pg = opened()
    edit(pg, "rear")
    pg.click(".subhead .btn")                                                      # editor -> list
    assert pg.inner_text(".subhead .title") == "SYS / OUTPUTS"
    pg.click(".subhead .btn")                                                      # list -> SYS menu
    pg.wait_for_selector("#view .sysmenu")
    pg.locator("#view .row", has_text="> OUTPUTS").click()
    edit(pg, "mains")
    pg.keyboard.press("Backspace")                                                 # the encoder's back: one level up
    pg.wait_for_selector("[data-act=add]")
    assert pg.errors == []
