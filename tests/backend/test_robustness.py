"""Audio-safety ordering, background-loop resilience, poweroff, rejected configs, debounced settings."""
import asyncio
import json
import logging

import pytest

from amber import camilla_gen, paths, settings
from amber.backend import camilla as camilla_mod
from amber.backend.camilla import AUX1, AUX2, CamillaClient
from amber.backend.controller import Controller

from test_controller import RecordingCamilla, ctrl, settle  # noqa: F401  (fixtures)
from amber.backend.mpd import MockMpd

pytestmark = pytest.mark.asyncio


# ---- 1: unmute last
async def test_levels_assert_gates_and_volume_before_unmuting(ctrl):
    await ctrl.on_input("headphones", True)
    ctrl.camilla.log.clear()
    await ctrl.apply_levels()
    kinds = [e[0] for e in ctrl.camilla.log]
    assert kinds[-1] == "main_mute" and ctrl.camilla.log[-1] == ("main_mute", False)
    assert kinds.index("main") < len(kinds) - 1 and kinds.index("fader") < kinds.index("main")
    assert ctrl.camilla.faders[AUX1]["mute"] is True and ctrl.camilla.faders[AUX2]["mute"] is False


# ---- 2: rise limit through the command path
async def test_headphone_volume_set_cannot_jump_up(ctrl):
    await ctrl.on_input("headphones", True)
    assert ctrl.volume.db == -45.0
    assert (await ctrl.handle_cmd(None, "volume.set", {"db": -10}))["db"] == -39.0
    assert ctrl.camilla.main_db == -39.0
    assert (await ctrl.handle_cmd(None, "volume.set", {"db": -80}))["db"] == -80.0


async def test_schema_maxima():
    keys = settings.load_schema()["keys"]
    assert keys["audio.startup_volume_db"]["max"] <= -20
    assert keys["headphones.start_db"]["max"] <= -20
    assert keys["headphones.volume_cap_db"]["max"] <= -10
    for k, v in (("audio.startup_volume_db", -10), ("headphones.start_db", -10), ("headphones.volume_cap_db", -5)):
        assert settings.validate({k.split(".")[0]: {k.split(".")[1]: v}})


# ---- 3: loops and tasks survive exceptions
async def test_forever_logs_and_continues(ctrl, caplog):
    calls = []

    async def step():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("boom")

    t = asyncio.create_task(ctrl._forever("t", step, delay=0.01))
    await asyncio.sleep(0.4)
    t.cancel()
    assert len(calls) > 3 and caplog.text.count("loop failed") == 2


async def test_mpd_loop_survives_a_failing_poll(ctrl):
    n = []
    real = ctrl.mpd.poll

    async def poll():
        n.append(1)
        if len(n) == 1:
            raise RuntimeError("mpd exploded")
        return await real()

    ctrl.mpd.poll = poll
    t = asyncio.create_task(ctrl._forever("mpd", ctrl._mpd_step, delay=0.01))
    await asyncio.sleep(0.4)
    t.cancel()
    assert len(n) >= 2


async def test_spawned_task_exception_is_logged(ctrl, caplog):
    async def bad():
        raise ValueError("kaboom")

    ctrl._spawn(bad())
    await asyncio.sleep(0.02)
    assert "background task failed" in caplog.text and "kaboom" in caplog.text and not ctrl._bg


# ---- 5: poweroff
async def test_poweroff_reaches_systemctl_even_if_steps_fail_or_hang(ctrl):
    done = []

    async def power():
        done.append(1)

    ctrl._poweroff = power
    ctrl.poweroff_step_timeout_s = 0.05

    async def boom(on):
        raise RuntimeError("camilla gone")

    async def hang(name):
        await asyncio.sleep(60)

    ctrl.camilla.set_main_mute = boom
    ctrl.mpd.command = hang
    await asyncio.wait_for(ctrl.handle_cmd(None, "system.poweroff", {"confirm": True}), 2)
    assert done == [1]


async def test_camilla_call_times_out_and_releases_the_lock(monkeypatch):
    monkeypatch.setattr(camilla_mod, "CALL_TIMEOUT_S", 0.05)
    c = CamillaClient()
    c.connected = True
    c._client = object()                                      # pycamilladsp may be absent: any client stands in
    import threading
    gate = threading.Event()
    assert await c._call(lambda: gate.wait(5), default="d", timeout=0.05) == "d"
    gate.set()
    assert c.connected is False and not c._lock.locked()


# ---- 9: rejected config
async def test_rejected_config_is_reported_once_and_keeps_connection(ctrl):
    cam = ctrl.camilla
    old = cam.config
    cam.reject_configs = True
    await ctrl.handle_cmd(None, "settings.set", {"key": "dsp.bass_db", "value": 3.0})
    await settle()
    await ctrl.handle_cmd(None, "settings.set", {"key": "dsp.bass_db", "value": 3.0})
    await ctrl.apply_dsp()
    await ctrl.apply_dsp()
    assert cam.connected and cam.config is old
    notices = [m for m in ctrl.client.ws.sent if m["type"] == "event" and m["name"] == "notice"]
    assert len([t for t in notices if "REJECTED" in t["data"]["text"]]) == 1
    cam.reject_configs = False                                # a good config later is applied normally
    await ctrl.apply_dsp()
    assert cam.config is not old


async def test_real_client_keeps_connection_on_camilla_error(monkeypatch):
    class CamillaError(Exception):                            # stands in for pycamilladsp's, which may not be installed
        pass
    monkeypatch.setattr(camilla_mod, "_REJECTED", (CamillaError,))

    class Cfg:
        def set_active(self, cfg):
            raise CamillaError("bad config")

    c = CamillaClient()
    c.connected = True
    c._client = type("X", (), {"config": Cfg()})()
    assert await c.set_config({}) is False
    assert c.connected and c.config_error == "bad config"


# ---- 7: debounced persistence
async def test_slider_drag_persists_once_and_coalesces_reloads(env):
    c = Controller(RecordingCamilla(), MockMpd(), throttle_s=0, dsp_min_interval_s=0.2, persist_delay_s=0.3,
                   state_delay_s=0.01, version="t")
    await c.apply_dsp(force=True)
    n0 = c.camilla.configs_set
    writes = []
    real = settings.write_user
    settings.write_user = lambda u: (writes.append(1), real(u))[1]
    try:
        for i in range(20):                                   # a 0.4 s drag
            await c.handle_cmd(None, "settings.set", {"key": "dsp.bass_db", "value": i * 0.25})
            await asyncio.sleep(0.02)
        assert c.cfg["dsp"]["bass_db"] == 4.75                # memory is current at once
        assert not paths.SETTINGS.exists() and writes == []   # nothing on disk yet
        await asyncio.sleep(0.8)
    finally:
        settings.write_user = real
    assert len(writes) == 1
    assert settings.load_user()["dsp"]["bass_db"] == 4.75
    assert "bass" in paths.GENERATED.joinpath("active.yml").read_text()
    assert 1 <= c.camilla.configs_set - n0 <= 4               # <= 5/s over ~0.4 s, last value applied
    assert c.camilla.config["filters"]["bass"]["parameters"]["gain"] == 4.75
    await c.flush_settings()


async def test_preset_is_one_write(env, monkeypatch):
    c = Controller(RecordingCamilla(), MockMpd(), throttle_s=0, dsp_min_interval_s=0, persist_delay_s=0.01,
                   state_delay_s=0.01, version="t")
    name = next(n for n in c.cfg["dsp"]["presets"] if n != c.cfg["dsp"]["preset"])
    writes = []
    real = settings.write_user
    monkeypatch.setattr(settings, "write_user", lambda u: (writes.append(1), real(u))[1])
    await c.handle_cmd(None, "dsp.preset", {"name": name})
    await asyncio.sleep(0.2)
    assert len(writes) == 1 and c.cfg["dsp"]["preset"] == name
    assert settings.load_user()["dsp"]["preset"] == name


async def test_stop_flushes_pending_settings(env):
    c = Controller(RecordingCamilla(), MockMpd(), persist_delay_s=60, state_delay_s=0.01, version="t")
    await c.handle_cmd(None, "settings.set", {"key": "display.glow", "value": "high"})
    assert not paths.SETTINGS.exists()
    await c.stop()
    assert settings.load_user()["display"]["glow"] == "high"
    assert (paths.GENERATED / "active.yml").exists()


# ---- 8: headroom cache, broadcast only on change
async def test_headroom_is_cached_per_eq_config(env, monkeypatch):      # env: never read the machine's real settings.json
    cfg = settings.effective()
    cfg["dsp"]["bass_db"] = 3.0
    camilla_gen._headroom_cached.cache_clear()
    calls = []
    real = camilla_gen.eq_peak_gain_db
    monkeypatch.setattr(camilla_gen, "eq_peak_gain_db", lambda *a: (calls.append(1), real(*a))[1])
    first = camilla_gen.headroom_db(cfg)
    assert first > 0 and camilla_gen.headroom_db(cfg) == first and len(calls) == 1
    cfg["dsp"]["bass_db"] = 0.0
    assert camilla_gen.headroom_db(cfg) == 0.0 and len(calls) == 2
    cfg["dsp"]["bass_db"] = 3.0
    assert camilla_gen.headroom_db(cfg) == first and len(calls) == 2


async def test_state_is_broadcast_only_when_it_changed(ctrl):
    ctrl.changed()
    await settle()
    ctrl.client.ws.sent.clear()
    for _ in range(5):
        ctrl.changed()
        await settle()
    assert [m for m in ctrl.client.ws.sent if m["type"] == "state"] == []
    await ctrl.set_volume(-35)
    await settle()
    assert len([m for m in ctrl.client.ws.sent if m["type"] == "state"]) == 1
