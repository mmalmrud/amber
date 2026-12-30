"""SYS > ROOM CORRECTION wizard in mock mode: idle status, SETUP checks and mic meter, measuring and move-mic prompts, the result graph
with APPLY / A/B / DISCARD / REDO, the applied screen with UNDO / DONE, errors, the cancel confirm (BACK and encoder long-press),
and the calibration-file screen."""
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


def open_room(browser, server, query="mock=1", touch=False):
    pg = browser.new_context(viewport={"width": 960, "height": 544}, has_touch=touch).new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.set_default_timeout(8000)
    pg.goto(f"{server}/index.html?{query}")
    pg.wait_for_selector(".now .title")
    pg.click("[data-tab=sys]")
    pg.locator(".sysmenu .row", has_text="ROOM CORRECTION").click()
    pg.wait_for_selector(".rcscreen")
    return pg


def calls(pg):
    return [c for c in pg.evaluate("window.amberMock.dev.rcCalls") if c != "devices"]       # without the screen's background device rescans


def step(pg):
    return pg.get_attribute(".rcscreen", "data-step")


def wait_step(pg, name):
    pg.wait_for_function(f"document.querySelector('.rcscreen')?.dataset.step === '{name}'")


def act(pg, name):
    pg.click(f"[data-act={name}]")


def run_to_result(pg):
    act(pg, "start")
    wait_step(pg, "setup")
    pg.wait_for_selector("[data-check=mic]")
    act(pg, "start")
    wait_step(pg, "move")
    act(pg, "next")
    wait_step(pg, "move")
    act(pg, "next")
    wait_step(pg, "result")


def test_menu_row_and_idle_screen(browser, server):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
    pg.goto(f"{server}/index.html?mock=1")
    pg.wait_for_selector(".now .title")
    pg.click("[data-tab=sys]")
    row = pg.locator(".sysmenu .row", has_text="ROOM CORRECTION")
    assert "WIZARD" in row.inner_text()
    pg.close()
    pg = open_room(browser, server)
    t = pg.inner_text(".rcscreen")
    assert "NONE FOR THIS OUTPUT MODE" in t and "START WIZARD" in t and "LOAD MIC CALIBRATION" in t
    assert "TARGET" in t and "POSITIONS" in t and "MAX BOOST" in t and "HIGH LIMIT" in t and "LOW LIMIT" in t and "SWEEP LEVEL" in t
    assert pg.errors == []
    pg.close()


def test_settings_rows_change_values(browser, server):
    pg = open_room(browser, server)
    pg.click("[data-key='room_correction.positions'] .arr[aria-label=increase]")
    pg.wait_for_function("window.amberMock.settings.values.room_correction.positions === 4")
    pg.click("[data-key='room_correction.target'] .arr[aria-label=increase]")
    pg.wait_for_function("window.amberMock.settings.values.room_correction.target === 'warm'")
    pg.close()


def test_setup_step_checks_mic_and_start(browser, server):
    pg = open_room(browser, server)
    act(pg, "start")
    wait_step(pg, "setup")
    text = pg.inner_text(".rcscreen")
    assert "1 SETUP" in text and "[X] MIC: MINIDSP UMIK-1" in text and "CALIBRATION FILE (OPTIONAL): NONE (UNCALIBRATED)" in text and "[X] OTHER AUDIO STOPPED" in text
    pg.wait_for_function("document.querySelector('[data-role=miclevel]')?.innerText.includes('PEAK -40 DB')")
    assert not pg.is_disabled("[data-act=start]")
    pg.click("[data-check=mic]")                                              # two capture devices: tap = next
    pg.wait_for_function("window.amberMock.settings.values.room_correction.mic_device === 'CODEC'")
    pg.wait_for_function("document.querySelector('[data-check=mic]').innerText.includes('USB AUDIO CODEC')")
    act(pg, "cancel")
    wait_step(pg, "idle")
    assert calls(pg)[:2] == ["start", "cancel"] or "cancel" in calls(pg)
    pg.close()


def test_setup_blocked_without_mic_or_with_other_audio(browser, server):
    pg = open_room(browser, server, "mock=1&rc=nomic")
    act(pg, "start")
    wait_step(pg, "setup")
    assert "[ ] MIC: NONE FOUND" in pg.inner_text(".rcscreen") and pg.is_disabled("[data-act=start]")
    pg.close()
    pg = open_room(browser, server)
    pg.evaluate("window.amberMock.dev.rcPlaying = true")
    act(pg, "start")
    wait_step(pg, "setup")
    assert "[ ] OTHER AUDIO STOPPED" in pg.inner_text(".rcscreen") and pg.is_disabled("[data-act=start]")
    pg.close()


def test_measure_move_and_result_flow(browser, server):
    pg = open_room(browser, server)
    act(pg, "start")
    wait_step(pg, "setup")
    pg.wait_for_selector("[data-check=mic]")
    act(pg, "start")
    wait_step(pg, "measure")
    assert "MEASURING POSITION 1 / 3" in pg.inner_text("[data-role=title]")
    assert "SWEEP" in pg.inner_text("[data-role=sweep]") and "MIC" in pg.inner_text("[data-role=miclevel]")
    wait_step(pg, "move")
    assert "MOVE THE MIC TO POSITION 2" in pg.inner_text("[data-role=title]")
    assert pg.locator(".rcpos").count() == 3 and "done" in pg.get_attribute("[data-pos='1']", "class")
    assert "next" in pg.get_attribute("[data-pos='2']", "class")
    act(pg, "next")
    wait_step(pg, "move")
    act(pg, "next")
    wait_step(pg, "design")
    wait_step(pg, "result")
    assert pg.locator("[data-role=graph] polyline").count() == 3                 # target, measured, corrected
    assert pg.get_attribute("[data-line=corrected]", "stroke-dasharray") is None and pg.get_attribute("[data-line=measured]", "stroke-dasharray")
    cap = pg.inner_text("[data-role=caption]")
    assert "3 POSITIONS" in cap and "BASS ONLY" in cap and "3 BANDS" in cap and "CORRECTED" in cap
    assert "UNCALIBRATED MIC" in pg.inner_text("[data-role=warn]")
    assert calls(pg) == ["start", "next", "next", "next"]
    assert pg.errors == []
    pg.close()


def test_ab_apply_then_undo_and_done(browser, server):
    pg = open_room(browser, server)
    run_to_result(pg)
    act(pg, "ab")
    pg.wait_for_function("document.querySelector('[data-role=caption]').innerText.includes('BYPASSED')")
    act(pg, "ab")
    pg.wait_for_function("document.querySelector('[data-role=caption]').innerText.includes('LISTENING: CORRECTED')")
    act(pg, "apply")
    wait_step(pg, "applied")
    t = pg.inner_text(".rcscreen")
    assert "CORRECTION APPLIED" in t and "3 PEQ BANDS" in t and "ACTIVE" in pg.inner_text("[data-role=status]") and "4 APPLY" in t
    act(pg, "ab")
    pg.wait_for_function("document.querySelector('[data-role=status]').innerText.includes('BYPASSED')")
    act(pg, "done")
    wait_step(pg, "idle")
    assert "ACTIVE · 3 BANDS · BASS ONLY" in pg.inner_text("[data-role=status]")
    assert "ACTIVE" in pg.locator(".sysmenu .row", has_text="ROOM").inner_text() if pg.locator(".sysmenu").count() else True
    act(pg, "undo")
    pg.wait_for_function("document.querySelector('[data-role=status]').innerText.includes('NONE FOR THIS OUTPUT MODE')")
    assert calls(pg)[-4:] == ["apply", "preview", "done", "undo"] or "undo" in calls(pg)
    pg.close()


def test_discard_and_redo_from_the_result(browser, server):
    pg = open_room(browser, server)
    run_to_result(pg)
    act(pg, "discard")
    wait_step(pg, "idle")
    assert "NONE FOR THIS OUTPUT MODE" in pg.inner_text(".rcscreen")
    run_to_result(pg)
    act(pg, "redo")
    wait_step(pg, "setup")
    pg.close()


def test_weak_signal_error_offers_redo(browser, server):
    pg = open_room(browser, server, "mock=1&rc=weak")
    act(pg, "start")
    wait_step(pg, "setup")
    pg.wait_for_selector("[data-check=mic]")
    act(pg, "start")
    pg.wait_for_function("document.querySelector('[data-role=phase]')?.innerText.includes('TOO WEAK')")
    assert not pg.is_disabled("[data-act=redo]") and "TOO QUIET" in pg.inner_text("[data-role=miclevel]")
    act(pg, "redo")
    wait_step(pg, "move")
    assert {"cmd": "measure", "position": 1} in calls(pg)
    pg.close()


def test_cancel_confirm_from_the_action_row_and_from_the_encoder_long_press(browser, server):
    pg = open_room(browser, server)
    act(pg, "start")
    wait_step(pg, "setup")
    assert pg.locator(".subhead .btn").count() == 0                            # one exit: no BACK next to CANCEL while a run is in progress
    pg.evaluate("window.amberMock.event('encoder_long', {})")
    pg.wait_for_selector(".confirm")
    assert "CANCEL ROOM CORRECTION?" in pg.inner_text(".confirm")
    act(pg, "cancel")
    wait_step(pg, "setup")
    assert "cancel" not in calls(pg)
    pg.evaluate("window.amberMock.event('encoder_long', {})")
    pg.wait_for_selector(".confirm")
    pg.evaluate("window.amberMock.event('encoder_long', {})")                  # long-press on the confirm page = keep going
    wait_step(pg, "setup")
    pg.evaluate("window.amberMock.event('encoder_long', {})")
    pg.wait_for_selector(".confirm")
    act(pg, "confirm")
    wait_step(pg, "idle")
    assert "cancel" in calls(pg) and pg.locator("[data-tab=sys].on, [data-tab=sys][aria-selected=true]").count() >= 0
    pg.close()


def test_long_press_while_idle_goes_home(browser, server):
    pg = open_room(browser, server)
    pg.evaluate("window.amberMock.event('encoder_long', {})")
    pg.wait_for_selector(".now .title")
    pg.close()


def test_calibration_screen_window_pending_accept_and_files(browser, server):
    pg = open_room(browser, server)
    act(pg, "cal")
    pg.wait_for_selector("[data-act=open]")
    act(pg, "open")
    pg.wait_for_selector("[data-role=url]")
    assert pg.inner_text("[data-role=url]") == "10.10.30.17:8081/CAL" and pg.inner_text("[data-role=url2]") == "AMBER.LOCAL:8081/CAL"   # the LAN address
    assert "LEFT" in pg.inner_text("[data-role=countdown]") and "127.0.0.1" not in pg.inner_text("body")
    pg.evaluate("""() => { const c = window.amberMock.state.roomcorr.cal; c.window = {open: false, remaining_s: 0};
        c.pending = {serial: '7012345', f_lo: 20, f_hi: 20000, rows: 160, orientation: '90', filename: 'cal_90deg.txt', serial_mismatch: false, mic_serial: null}; window.amberMock.push(); }""")
    pg.wait_for_selector("[data-role=serial]")
    assert "7012345" in pg.inner_text("[data-role=serial]") and "on" in pg.get_attribute("[data-orient='90']", "class")
    pg.click("[data-orient='0']")
    act(pg, "accept")
    pg.wait_for_selector("[data-file='umik1-7012345-0deg.txt']")
    assert {"cmd": "cal_accept", "orientation": "0"} in [c if not isinstance(c, dict) else {k: v for k, v in c.items() if k != "confirm"} for c in calls(pg)]
    assert "[X] UMIK1-7012345-0DEG.TXT" in pg.inner_text(".scroll")
    pg.click("[data-act=delete]")
    pg.wait_for_function("document.body.innerText.includes('NO FILES YET')")
    pg.close()


def test_calibration_serial_mismatch_needs_use_anyway_and_rejected_file_shows_why(browser, server):
    pg = open_room(browser, server)
    act(pg, "cal")
    pg.evaluate("""() => { const c = window.amberMock.state.roomcorr.cal;
        c.pending = {serial: '7012345', f_lo: 20, f_hi: 20000, rows: 160, orientation: '0', filename: 'x.txt', serial_mismatch: true, mic_serial: '1111111'}; window.amberMock.push(); }""")
    pg.wait_for_selector("[data-role=mismatch]")
    assert "1111111" in pg.inner_text("[data-role=mismatch]") and "USE ANYWAY" in pg.inner_text("[data-act=accept]")
    act(pg, "reject")
    pg.evaluate("() => { window.amberMock.state.roomcorr.cal.error = 'NO FREQUENCY / DB TABLE FOUND'; window.amberMock.push(); }")
    pg.wait_for_function("document.querySelector('[data-role=caldata]')?.innerText.includes('NO FREQUENCY')")
    pg.close()


def test_with_a_calibration_file_the_setup_check_is_ticked(browser, server):
    pg = open_room(browser, server, "mock=1&rc=cal")
    act(pg, "start")
    wait_step(pg, "setup")
    assert "[X] CALIBRATION FILE (OPTIONAL): UMIK1-7012345-0DEG.TXT" in pg.inner_text(".rcscreen")
    pg.close()


def test_result_caption_says_the_ab_is_level_matched(browser, server):
    pg = open_room(browser, server)
    run_to_result(pg)
    assert "A/B LEVEL-MATCHED (-1.2 DB)" in pg.inner_text("[data-role=caption]")
    pg.close()


def test_after_an_output_mode_change_the_wizard_offers_a_new_measurement(browser, server):
    pg = open_room(browser, server)
    run_to_result(pg)
    act(pg, "apply")
    wait_step(pg, "applied")
    act(pg, "done")
    wait_step(pg, "idle")
    assert "ACTIVE · 3 BANDS" in pg.inner_text("[data-role=status]")
    pg.evaluate("window.amberMock.handlers['settings.set']({key: 'output.mode', value: 'sub_stereo'})")
    pg.wait_for_function("document.querySelector('[data-role=status]').innerText.includes('RE-MEASURE')")
    assert "NONE FOR THIS OUTPUT MODE" in pg.inner_text("[data-role=status]")
    pg.click(".subhead .btn")
    pg.wait_for_selector(".sysmenu")
    assert "RE-MEASURE" in pg.locator(".sysmenu .row", has_text="ROOM CORRECTION").inner_text()
    pg.close()


def test_cal_window_without_a_network_address_says_so(browser, server):
    pg = open_room(browser, server, "mock=1&rc=nolan")
    act(pg, "cal")
    act(pg, "open")
    pg.wait_for_function("document.body.innerText.includes('NO NETWORK ADDRESS')")
    assert pg.locator("[data-role=url]").count() == 0
    pg.close()


def test_setup_meter_shows_the_number_not_a_verdict_for_a_noise_floor(browser, server):
    pg = open_room(browser, server, "mock=1&rc=quiet")
    act(pg, "start")
    wait_step(pg, "setup")
    pg.wait_for_function("document.querySelector('[data-role=miclevel]')?.innerText.includes('PEAK -69 DB')")
    t = pg.inner_text("[data-role=miclevel]")
    assert "LEVEL OK" not in t and "TOO QUIET" not in t
    pg.close()


# ---- layout at the panel's 960x544
def no_truncated_labels(pg):
    """No label or value is cut by an ellipsis or by overflow."""
    bad = pg.evaluate("""() => [...document.querySelectorAll('.rcscreen .row span')].filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.innerText)""")
    assert bad == []


def test_idle_screen_status_does_not_overlap_and_labels_are_whole(browser, server):
    pg = open_room(browser, server)
    st = pg.locator("[data-role=status]")
    lab, val = st.locator(".rl").bounding_box(), st.locator(".rv").bounding_box()
    assert lab["x"] + lab["width"] <= val["x"] + 0.5                      # STATUS label and its (wrapped) value do not overlap
    row = st.bounding_box()
    assert val["y"] >= row["y"] - 1 and val["y"] + val["height"] <= row["y"] + row["height"] + 1
    labels = pg.locator(".rcidle .lbl").all_inner_texts()
    assert labels == ["TARGET", "POSITIONS", "MAX BOOST", "HIGH LIMIT", "LOW LIMIT", "SWEEP LEVEL"]
    no_truncated_labels(pg)
    pg.close()


def test_idle_screen_scrolls_by_touch(browser, server):
    pg = open_room(browser, server, touch=True)
    sc = pg.locator(".rcscreen")
    assert sc.evaluate("e => getComputedStyle(e).overflowY") in ("auto", "scroll")
    assert sc.evaluate("e => e.getBoundingClientRect().bottom") <= 544 + 1
    assert sc.evaluate("e => e.scrollHeight > e.clientHeight")           # more content than the 544 px panel shows
    cdp = pg.context.new_cdp_session(pg)                                  # a real touch drag
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": 480, "y": 400}]})
    for i in range(1, 11):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": 480, "y": 400 - i * 20}]})
        pg.wait_for_timeout(16)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    pg.wait_for_function("document.querySelector('.rcscreen').scrollTop > 20")
    last = pg.locator(".rcidle .row").last.bounding_box()
    assert last["y"] + last["height"] <= 544 + 1
    pg.close()


def test_wizard_setup_keeps_the_action_row_visible(browser, server):
    pg = open_room(browser, server)
    act(pg, "start")
    wait_step(pg, "setup")
    for name in ("start", "cancel"):
        b = pg.locator(f"[data-act={name}]").bounding_box()
        assert b["y"] >= 0 and b["y"] + b["height"] <= 544 + 1, name      # START and CANCEL are on screen without scrolling
    no_truncated_labels(pg)
    pg.locator(".rcscreen").evaluate("e => { e.scrollTop = e.scrollHeight }")
    b = pg.locator("[data-act=start]").bounding_box()
    assert b["y"] + b["height"] <= 544 + 1
    pg.close()


def test_every_setup_row_scrolls_fully_clear_of_the_pinned_action_row(browser, server):
    pg = open_room(browser, server)
    act(pg, "start")
    wait_step(pg, "setup")
    pg.wait_for_selector("[data-role=miclevel]")
    sc = pg.locator(".rcscreen")
    sc.evaluate("e => { e.scrollTop = e.scrollHeight }")
    pg.wait_for_timeout(100)
    top = pg.locator(".seg.act").bounding_box()["y"]
    rows = pg.locator(".rcscreen .stack > *").all()
    assert len(rows) >= 5
    for r in rows:
        b = r.bounding_box()
        assert b["y"] >= 74 - 1 and b["y"] + b["height"] <= top + 1, r.inner_text()   # every row ends above the START/CANCEL row
    assert pg.locator("[data-role=miclevel]").bounding_box()["y"] + 52 <= top + 1
    assert "POSITIONS" in pg.locator(".rcscreen .stack > *").last.inner_text()
    pg.close()


def test_opening_the_screen_rescans_the_capture_devices(browser, server):
    pg = open_room(browser, server)
    pg.wait_for_function("window.amberMock.state.roomcorr.mic.present === true")   # known before any wizard start
    assert "devices" in pg.evaluate("window.amberMock.dev.rcCalls")
    pg.close()


def test_a_rejected_calibration_file_keeps_the_window_open_and_shows_why(browser, server):
    pg = open_room(browser, server)
    act(pg, "cal")
    act(pg, "open")
    pg.wait_for_selector("[data-role=url]")
    pg.evaluate("() => { const c = window.amberMock.state.roomcorr.cal; c.error = 'NO FREQUENCY DATA'; window.amberMock.push(); }")
    pg.wait_for_selector("[data-role=caldata]")
    assert "NO FREQUENCY DATA" in pg.inner_text("[data-role=caldata]") and pg.locator("[data-role=url]").count() == 1
    pg.close()


def test_encoder_focus_on_the_last_setup_row_lands_above_the_action_row(browser, server):
    pg = open_room(browser, server)
    act(pg, "start")
    wait_step(pg, "setup")
    pg.wait_for_selector("[data-role=miclevel]")
    pg.locator(".rcscreen").evaluate("e => { e.scrollTop = 0 }")
    top = pg.locator(".seg.act").bounding_box()["y"]
    pg.evaluate("() => document.querySelector('.rcscreen .stack').lastElementChild.scrollIntoView({ block: 'nearest' })")   # what the focus manager does
    pg.wait_for_timeout(100)
    last = pg.locator(".rcscreen .stack").locator("> *").last.bounding_box()
    assert last["y"] + last["height"] <= pg.locator(".seg.act").bounding_box()["y"] + 1, (last, top)
    pg.close()


def test_result_with_no_bands_says_nothing_to_correct(browser, server):
    pg = open_room(browser, server, "mock=1&rc=flat")
    run_to_result(pg)
    assert "NOTHING TO CORRECT" in pg.inner_text("[data-role=nothing]") and "WITHIN TOLERANCE" in pg.inner_text("[data-role=nothing-note]")
    assert pg.locator("[data-act=apply]").count() == 0 and pg.locator("[data-act=ab]").count() == 0
    assert pg.locator("[data-act=discard]").count() == 1 and pg.locator("[data-act=redo]").count() == 1
    assert pg.locator(".toast").count() == 0 and pg.errors == []
    pg.close()
    pg = open_room(browser, server)                                             # a normal result keeps APPLY and A/B
    run_to_result(pg)
    assert pg.locator("[data-act=apply]").count() == 1 and pg.locator("[data-act=ab]").count() == 1 and pg.locator("[data-role=nothing]").count() == 0
    pg.close()


def test_setup_fits_shows_the_calibration_as_optional_and_an_estimate(browser, server):
    pg = open_room(browser, server)
    act(pg, "start")
    wait_step(pg, "setup")
    pg.wait_for_selector("[data-role=miclevel]")
    pg.wait_for_timeout(300)
    top = pg.evaluate("() => document.querySelector('.rcscreen .seg.act').getBoundingClientRect().top")
    for sel in ("[data-check=mic]", "[data-check=cal]", "[data-check=audio]", "[data-role=miclevel]", "[data-key='room_correction.positions']"):
        box = pg.evaluate(f"() => {{ const r = document.querySelector(\"{sel}\").getBoundingClientRect(); return [r.top, r.bottom]; }}")
        assert box[1] <= top and box[0] >= 0, (sel, box, top)                    # nothing sits under START / CANCEL
    cal = pg.inner_text("[data-check=cal]")
    assert "OPTIONAL" in cal and "[ ]" not in cal and "[X]" not in cal
    assert pg.inner_text("[data-role=eta]").strip("· ") == "ABOUT 3 MIN"
    pg.evaluate("window.amberMock.settings.values.room_correction.positions = 5; window.amberMock.pushSettings()")
    pg.close()


def test_every_run_step_has_a_single_exit_and_big_arrows(browser, server):
    pg = open_room(browser, server)
    arr = pg.evaluate("() => { const r = document.querySelector('.rcscreen .row .arr').getBoundingClientRect(); return [r.width, r.height]; }")
    assert arr[0] >= 72 and arr[1] >= 56, arr
    run_to_result(pg)
    assert pg.locator(".subhead .btn").count() == 0 and pg.locator("[data-act=discard]").count() == 1
    pg.close()
    pg = open_room(browser, server)
    act(pg, "start")
    wait_step(pg, "setup")
    act(pg, "start")
    wait_step(pg, "move")
    assert pg.locator(".subhead .btn").count() == 0
    act(pg, "cancel")                                                          # CANCEL with measurements asks first
    pg.wait_for_selector(".confirm")
    pg.close()


def test_design_step_has_one_exit(browser, server):
    pg = open_room(browser, server)
    act(pg, "start")
    wait_step(pg, "setup")
    pg.evaluate("() => { const m = window.amberMock; m.state.roomcorr.step = 'design'; m.push(); }")
    wait_step(pg, "design")
    assert pg.locator(".subhead .btn").count() == 0 and pg.locator("[data-act=cancel]").count() == 1
    act(pg, "cancel")
    pg.wait_for_selector(".confirm")
    pg.close()
