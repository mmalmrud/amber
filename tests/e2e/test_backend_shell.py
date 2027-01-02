"""End to end: the real backend (--mock-hw) serving the real shell, driven in a browser at 960x544.

Skipped without playwright / a Chromium. Set AMBER_E2E_SHOTS=<dir> to keep screenshots.
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from browser_helper import launch_chromium  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SHOTS = Path(os.environ["AMBER_E2E_SHOTS"]) if os.environ.get("AMBER_E2E_SHOTS") else None


def http(base, path, method="GET"):
    req = urllib.request.Request(base + path, method=method)
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read() or b"null")


DBG = lambda: ""


def wait_for(fn, what, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            v = fn()
        except (KeyError, IndexError, TypeError):             # value not stored yet
            v = None
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}" + DBG())


def act_until(action, check, what, timeout=10.0, each=1.5):
    """Run an idempotent UI action and wait for its effect; repeat it if the click landed on a view that re-rendered meanwhile."""
    end = time.time() + timeout
    while True:
        action()
        try:
            return wait_for(check, what, each)
        except AssertionError:
            if time.time() > end:
                raise


@pytest.fixture(scope="module")
def backend(tmp_path_factory):
    data = tmp_path_factory.mktemp("amber-data")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "AMBER_DATA": str(data), "PYTHONPATH": str(ROOT / "src")}
    proc = subprocess.Popen([sys.executable, "-m", "amber.backend", "--mock-hw", "--port", str(port)],
                            env=env, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_for(lambda: proc.poll() is None and _up(base), "backend start", 10)
        global DBG
        DBG = lambda: " | " + str(saved(data))
        yield base, data
    finally:
        proc.terminate()
        proc.wait(5)


def _up(base):
    try:
        http(base, "/api/state")
        return True
    except OSError:
        return False


@pytest.fixture(scope="module")
def page(backend):
    base, _ = backend
    with pw.sync_playwright() as p:
        browser = launch_chromium(p)
        pg = browser.new_page(viewport={"width": 960, "height": 544})
        pg.errors = []
        pg.on("console", lambda m: pg.errors.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.goto(base + "/?wake=0")                                   # the real backend, not ?mock=1
        pg.wait_for_selector(".now .title")
        yield pg
        browser.close()


def shot(page, name):
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.wait_for_timeout(350)                            # let animations settle
        page.screenshot(path=str(SHOTS / f"{name}.png"))


def saved(data):
    f = data / "settings.json"
    return json.loads(f.read_text())["values"] if f.exists() else {}


def tab(page, name):
    page.click(f"[data-tab={name}]")
    page.wait_for_timeout(350)


def row(page, key):
    return page.locator(f'[data-key="{key}"]')


def power(page):
    return page.evaluate("document.body.dataset.power")


def test_tabs_and_header_in_db(page, backend):
    base, _ = backend
    for name, needle in [("src", "SET UP NAS"), ("dsp", "CROSSOVER / SUB"), ("sys", "DISPLAY & IDLE"), ("now", "CHOOSE A SOURCE")]:
        tab(page, name)
        assert needle in page.inner_text("#view")
        shot(page, f"tab-{name}")
    net = http(base, "/api/state")["network"]                  # the volume is on NOW (the top bar shows it only while it changes); the network chip is always there
    want = "ETH" if net.get("ethernet", {}).get("connected") else (
        "WIFI" + (f" {net['wifi']['signal']}%" if net["wifi"].get("signal") is not None else "") if net["wifi"].get("state") == "connected" else "OFFLINE")
    assert want.startswith(("WIFI", "ETH", "OFFLINE"))
    assert page.inner_text("#st-net") == want


def test_volume_from_encoder(page, backend):
    base, _ = backend
    tab(page, "now")
    before = http(base, "/api/state")["volume"]["db"]
    http(base, "/mock/encoder?delta=3", "POST")
    wait_for(lambda: http(base, "/api/state")["volume"]["db"] == before + 3, "volume +3")
    page.wait_for_function("t => !document.querySelector('#st-vol').hidden && document.querySelector('#st-vol').innerText.includes(t)",
                           arg=f"{round((before + 3) * 2) / 2:g} dB")
    assert page.locator("#vol").count() == 0
    shot(page, "volume-topbar")
    tab(page, "dsp")                                          # a screen with a list: the shell holds the encoder (input.grab) but a turn is still the volume (VOL mode)
    vol = lambda: http(base, "/api/state")["volume"]["db"]
    page.wait_for_timeout(1000)                               # the page sends input.grab after rendering
    http(base, "/mock/encoder?delta=1", "POST")
    wait_for(lambda: vol() == before + 4, "volume +1 on the DSP screen (VOL mode)")
    assert page.query_selector(".focus") is None              # no cursor in VOL mode
    act_until(lambda: http(base, "/mock/push", "POST"),       # a push on a list screen enters NAV: the cursor shows
              lambda: page.query_selector(".focus"), "NAV cursor after a push", each=2.0)
    http(base, "/mock/encoder?delta=1", "POST")               # in NAV a turn moves the cursor, not the volume
    page.wait_for_timeout(600)
    assert vol() == before + 4
    focus_el = page.locator(".focus").first
    assert focus_el.count() == 1                              # the cursor is still there (NAV ends on its own after a few seconds of quiet)


def test_dsp_edits_round_trip(page, backend):
    base, data = backend
    tab(page, "dsp")
    page.wait_for_timeout(700)                               # the screen re-renders once after the page grabs the input
    preset = lambda: http(base, "/api/state")["dsp"]["preset"]
    act_until(lambda: None if preset() == "warm" else page.locator('[data-preset="warm"]').click(),
              lambda: preset() == "warm", "preset warm", each=3.0)
    wait_for(lambda: saved(data).get("dsp", {}).get("preset") == "warm" and saved(data)["dsp"]["bass_db"] == 3,
             "preset saved (settings.json is written ~1 s after the last change)")
    act_until(lambda: row(page, "dsp.bass_db").locator("button.arr").last.click(),
              lambda: http(base, "/api/state")["dsp"]["preset"] == "custom", "preset custom")   # live state: a retry on the slower settings.json would step twice
    wait_for(lambda: saved(data)["dsp"]["bass_db"] == 3.5, "bass 3.5")
    page.wait_for_timeout(500)                               # the view re-renders on every echo; let it settle
    bar = page.locator(".bandbar").first.bounding_box()      # click 1/4 down the first band: +6 dB
    act_until(lambda: page.mouse.click(bar["x"] + bar["width"] / 2, bar["y"] + bar["height"] * 0.25),
              lambda: saved(data)["dsp"]["bands"][0]["gain_db"] == 6, "band 60 Hz +6")
    assert saved(data)["dsp"]["bands"][0]["freq"] == 60
    shot(page, "dsp-edited")
    bypass = lambda: http(base, "/api/state")["dsp"]["bypass"]
    act_until(lambda: None if bypass() else page.locator('[data-act="bypass"]').click(), bypass, "bypass on", each=3.0)   # click only while it is still off
    page.wait_for_timeout(1500)
    assert bypass(), "bypass flipped back on its own"
    wait_for(lambda: saved(data).get("dsp", {}).get("bypass") is True, "bypass saved")
    act_until(lambda: page.locator('[data-act="bypass"]').click() if bypass() else None, lambda: not bypass(), "bypass off", each=3.0)


def test_settings_edits_round_trip(page, backend):
    base, data = backend
    tab(page, "sys")
    page.get_by_text("DISPLAY & IDLE").click()
    page.wait_for_timeout(500)                               # let the sub-screen render and settle
    act_until(lambda: row(page, "display.glow").locator('button[data-val="high"]').click(),
              lambda: saved(data).get("display", {}).get("glow") == "high", "glow high")
    assert page.evaluate("getComputedStyle(document.getElementById('app')).getPropertyValue('--glow-a')").strip() == "0.7"
    act_until(lambda: row(page, "display.dim_after_min").locator("button.arr").last.click(),
              lambda: saved(data)["display"]["dim_after_min"] == 5, "dim after 5 min")
    assert "5 MIN" in row(page, "display.dim_after_min").inner_text()
    act_until(lambda: row(page, "display.off_after_min").locator("button.arr").first.click(),
              lambda: saved(data)["display"]["off_after_min"] == 5, "off after 5 min")
    shot(page, "sys-display")
    page.locator("button.bk").click()
    page.get_by_text("AUDIO SETTINGS").click()
    row(page, "audio.sample_rate").click()                      # an install-level setting opens its own sub-menu: no bar, nothing saved yet
    page.wait_for_selector(".applymenu")
    shot(page, "sys-audio")
    assert page.query_selector(".applybar") is None and "sample_rate" not in saved(data).get("audio", {})
    page.get_by_text("RETURN").click()


def test_output_mode_switches_dsp_config(page, backend):
    base, data = backend
    tab(page, "sys")
    page.locator(".sysmenu .row", has_text="OUTPUTS").first.click()   # OUTPUT MODE lives under SYS > OUTPUTS (menu rows read "> OUTPUTS", so no exact text match)
    page.locator("[data-row=mode]").click()
    page.wait_for_timeout(500)
    act_until(lambda: page.get_by_text("2.1 MONO SUB").click(),
              lambda: saved(data)["output"]["mode"] == "sub_mono", "output.mode saved")
    wait_for(lambda: http(base, "/api/state")["output"]["label"] == "2.1 MONO SUB", "state label")
    gen = data / "generated"

    def body(name):                                              # without the "# GENERATED ..." header
        return [l for l in (gen / name).read_text().splitlines() if not l.startswith("#")]
    wait_for(lambda: body("active.yml") == body("sub_mono.yml"), "active.yml = sub_mono")
    assert body("sub_mono.yml") != body("sub_off.yml")
    shot(page, "sys-output")
    tab(page, "dsp")
    page.get_by_text("CROSSOVER / SUB").click()
    page.wait_for_selector('[data-key="sub.crossover_hz"]')
    page.wait_for_timeout(500)
    row(page, "sub.crossover_hz").locator("button.arr").last.click()
    wait_for(lambda: saved(data)["sub"]["crossover_hz"] == 85, "crossover 85")
    page.wait_for_timeout(500)
    bm = page.locator('[data-key="sub.bass_management"]')
    def bass_off():                                              # an [X] row toggles: click only while it reads [X], then wait for [ ] so a retry never flips it back
        if "[X]" in bm.inner_text():
            bm.click()
            try:
                page.wait_for_function("document.querySelector('[data-key=\"sub.bass_management\"]').textContent.includes('[ ]')", timeout=2000)
            except Exception:
                pass
    act_until(bass_off,                                          # bass management: high-pass mains OFF
              lambda: saved(data)["sub"]["bass_management"] is False, "bass management off")
    shot(page, "dsp-crossover")
    tab(page, "sys")
    page.locator(".sysmenu .row", has_text="OUTPUTS").first.click()   # OUTPUT MODE lives under SYS > OUTPUTS (menu rows read "> OUTPUTS", so no exact text match)
    page.locator("[data-row=mode]").click()
    page.wait_for_timeout(500)
    act_until(lambda: page.get_by_text("STEREO", exact=True).first.click(),
              lambda: "output" not in saved(data), "back to stereo (default, override dropped)")
    wait_for(lambda: http(base, "/api/state")["output"]["mode"] == "sub_off", "state back to sub_off")


def test_headphones(page, backend):
    base, _ = backend
    tab(page, "dsp")
    speakers = http(base, "/api/state")["volume"]["db"]
    http(base, "/mock/headphones?on=1", "POST")
    page.wait_for_selector("#st-hp:not([hidden])")               # a chip, no navigation: still on the DSP tab
    assert page.locator(".tab.active").inner_text() == "DSP"
    page.click("[data-row=headphones]")
    page.wait_for_selector("text=HEADPHONE VOLUME")
    st = http(base, "/api/state")
    assert st["output"]["headphones"] and st["volume"]["output"] == "headphones"
    assert f"{round(st['volume']['db'] * 2) / 2:g} dB" in page.inner_text("#view")
    shot(page, "headphones")
    http(base, "/mock/headphones?on=0", "POST")
    page.wait_for_selector(".dsp")                               # the headphone page closes, back on the DSP page
    wait_for(lambda: http(base, "/api/state")["volume"]["db"] == speakers, "speaker volume restored")


def test_display_power(page, backend):
    base, _ = backend
    from websocket import create_connection
    ws = create_connection(base.replace("http", "ws") + "/ws", timeout=5)
    ws.send(json.dumps({"type": "cmd", "id": 1, "cmd": "display.sleep", "args": {}}))
    page.wait_for_function("document.body.dataset.power === 'off'")
    assert http(base, "/api/state")["display"]["power"] == "off"
    shot(page, "display-off")
    page.mouse.click(100, 400)                                   # first touch only wakes
    page.wait_for_function("document.body.dataset.power === 'on'")
    assert http(base, "/api/state")["display"]["power"] == "on"
    ws.close()


def test_no_console_errors(page):
    assert page.errors == []
