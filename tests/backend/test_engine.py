"""S5: the Spotify engine (Soloist build) status: install-state.json -> days left / warnings, the snapshot's error-state fields."""
import asyncio
import json
import time

import pytest

from amber import soloist_update as su
from amber.backend import engine
from amber.backend.camilla import MockCamilla
from amber.backend.controller import Controller
from amber.backend.mpd import MockMpd

DAY = 86400


def write_state(path, **soloist):
    path.write_text(json.dumps({"soloist": soloist}))


def test_read_engine_from_install_state(tmp_path):
    state, binary = tmp_path / "install-state.json", tmp_path / "soloist"
    binary.write_text("#!/bin/sh\n")
    now = time.time()
    write_state(state, version="1.2.3", build_date="20261001", expires=int(now + 30 * DAY), checked=int(now - DAY), check_ok=True)
    info = engine.read_engine(state, binary)
    assert info == {"installed": True, "version": "1.2.3", "build_date": "20261001", "expires": int(now + 30 * DAY),
                    "checked": int(now - DAY), "check_ok": True, "restart_pending": False}
    out = engine.with_days_left(info, now)
    assert out["days_left"] == 29 and out["warn"] is None                       # whole days, floored


def test_read_engine_falls_back_to_the_binary_and_survives_junk(tmp_path):
    binary = tmp_path / "soloist"
    build = int(time.time()) - 80 * DAY
    binary.write_text(f"#!/bin/sh\necho 'soloist 0.9.1 build {build} (20260101)'\n")
    binary.chmod(0o755)
    info = engine.read_engine(tmp_path / "missing.json", binary)             # no record: ask the binary
    assert info["installed"] and info["version"] == "0.9.1" and info["expires"] == build + 90 * DAY
    assert engine.with_days_left(info)["days_left"] in (9, 10) and engine.with_days_left(info)["warn"] == "expiring"
    (tmp_path / "bad.json").write_text("{not json")
    none = engine.read_engine(tmp_path / "bad.json", tmp_path / "absent")
    assert none["installed"] is False and none["expires"] is None
    assert engine.with_days_left(none)["warn"] is None and engine.with_days_left(none)["days_left"] is None
    write_state(tmp_path / "weird.json", expires="soon", checked=True)
    weird = engine.read_engine(tmp_path / "weird.json", tmp_path / "absent")
    assert weird["expires"] is None and weird["checked"] is None


def test_warning_thresholds():
    now = time.time()
    base = {"installed": True, "expires": now + 40 * DAY, "checked": now - DAY, "check_ok": True}
    assert engine.with_days_left(base, now)["warn"] is None
    assert engine.with_days_left({**base, "expires": now + 14 * DAY + 60}, now)["warn"] is None
    assert engine.with_days_left({**base, "expires": now + 13.5 * DAY}, now)["warn"] == "expiring"
    exp = engine.with_days_left({**base, "expires": now - 2 * DAY}, now)
    assert exp["warn"] == "expiring" and exp["days_left"] < 0
    assert engine.with_days_left({**base, "check_ok": False}, now)["warn"] == "check_failed"
    assert engine.with_days_left({**base, "checked": now - 30 * DAY}, now)["warn"] == "check_failed"      # the timer stopped running
    assert engine.with_days_left({**base, "installed": False, "check_ok": False}, now)["warn"] is None    # nothing installed: no warning


def test_failed_update_check_is_recorded_for_the_ui(tmp_path):
    state, binary = tmp_path / "install-state.json", tmp_path / "soloist"
    binary.write_text("x")
    v = su.Version("soloist 1.0 build 1 (20260101)", "1.0", int(time.time()), "20260101")
    su.record_state(state, v, check_ok=True)

    def boom(url, dest):
        raise OSError("network is down")
    rc = su.run_update(binary=binary, cache_dir=tmp_path / "c", state_path=state, arch="arm64", fetch=boom,
                       version_of=lambda p: v, playing=lambda: False, restart=lambda: True)
    assert rc == 1
    sec = json.loads(state.read_text())["soloist"]
    assert sec["check_ok"] is False and "network is down" in sec["check_error"] and sec["checked"] > 0
    assert engine.with_days_left(engine.read_engine(state, binary))["warn"] == "check_failed"


@pytest.mark.asyncio
async def test_snapshot_has_error_state_fields_and_the_engine_loop_updates_them(env):
    probes = []
    now = time.time()

    def probe():
        probes.append(1)
        return {"installed": True, "version": "9.9", "build_date": "20261101", "expires": now + 5 * DAY, "checked": now,
                "check_ok": False, "restart_pending": False}
    ctrl = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t", engine_probe=probe)
    snap = ctrl.snapshot()
    assert snap["services"]["spotify"] is False and snap["services"]["spotify_paired"] is None
    assert snap["spotify"]["auth"] == "signed_out" and snap["spotify"]["online"] is None
    assert snap["spotify"]["engine"]["enabled"] is False and snap["spotify"]["engine"]["warn"] is None

    class Solo:
        connected, logged_in, now = True, False, {}
        async def run(self): await asyncio.sleep(3600)
        async def close(self): pass
    ctrl.spotify = Solo()
    ctrl.engine_interval_s = 0.05
    ctrl.camilla.connected = False
    await ctrl.start()
    try:
        for _ in range(100):
            if probes:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.05)
        snap = ctrl.snapshot()
        assert snap["services"] == {**snap["services"], "camilladsp": False, "spotify": True, "spotify_paired": False}   # not paired: logged_in False
        eng = snap["spotify"]["engine"]
        assert eng["enabled"] and eng["version"] == "9.9" and eng["days_left"] == 4 and eng["warn"] == "expiring"
        n = len(probes)
        await asyncio.sleep(0.2)
        assert len(probes) > n                                              # re-read periodically, off the event loop
    finally:
        ctrl.spotify = None
        await ctrl.stop()
