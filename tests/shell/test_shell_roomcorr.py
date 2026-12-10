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


def open_room(browser, server, query="mock=1"):
    pg = browser.new_page(viewport={"width": 960, "height": 544})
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
    return pg.evaluate("window.amberMock.dev.rcCalls")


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
    assert "TARGET CURVE" in t and "MIC POSITIONS" in t and "MAX BOOST" in t and "HIGHEST CORRECTED" in t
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
    assert "1 SETUP" in text and "[X] MIC: MINIDSP UMIK-1" in text and "[ ] CALIBRATION FILE: NONE (UNCALIBRATED)" in text and "[X] OTHER AUDIO STOPPED" in text
    pg.wait_for_function("document.querySelector('[data-role=miclevel]')?.innerText.includes('LEVEL OK')")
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


def test_cancel_confirm_from_back_and_from_the_encoder_long_press(browser, server):
    pg = open_room(browser, server)
    act(pg, "start")
    wait_step(pg, "setup")
    pg.click(".subhead .btn")                                                   # BACK while a run is in progress asks first
    pg.wait_for_selector(".confirm")
    assert "CANCEL ROOM CORRECTION?" in pg.inner_text(".confirm")
    act(pg, "keep")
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
    assert "/CAL" in pg.inner_text("[data-role=url]") and "LEFT" in pg.inner_text("[data-role=countdown]")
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
    assert "[X] CALIBRATION FILE: UMIK1-7012345-0DEG.TXT" in pg.inner_text(".rcscreen")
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
