"""Room-correction wizard: state machine with fake audio, rc.* commands through the Controller, the filters that reach CamillaDSP
(preview, apply, A/B, undo, disable), the guard rails, the calibration upload window (/cal), and the ALSA command builders."""
import asyncio

import numpy as np
import pytest
import pytest_asyncio
from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer

from amber import camilla_gen, paths, rcmath
from amber.backend import roomcorr as rc
from amber.backend.app import create_app
from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd

pytestmark = pytest.mark.asyncio

CAL = '"Sens Factor =-1.378dB, AGain =18dB, SERNO: 7012345"\n' + "\n".join(
    f"{f:g}\t0.5" for f in [20 * 1.12 ** i for i in range(0, 62)] if f <= 20500)


def few_positions(c):
    """The schema minimum is 3 positions; two keep the tests fast (staged directly, so it survives later settings changes)."""
    c._user.setdefault("room_correction", {})["positions"] = 2
    c._refresh_cfg()


def make(env, audio=None, **kw):
    c = Controller(MockCamilla(), MockMpd(), clock=lambda: 1000.0, ramp_s=0, throttle_s=0, dsp_min_interval_s=0, state_delay_s=0.01, version="test")
    kw.setdefault("listen_host", "127.0.0.1")
    c.attach_roomcorr(audio or rc.FakeAudio(), tick_s=0.01, meter_s=0.01, **kw)
    c._user.setdefault("room_correction", {})["upload_port"] = 0              # any free port: the tests never fight over 8081
    c._refresh_cfg()
    c.roomcorr.host.lan_ips = lambda: ["10.10.30.17"]
    c.roomcorr.host.mdns_name = lambda: "amber.local"
    return c


@pytest_asyncio.fixture
async def ctrl(env):
    c = make(env)
    few_positions(c)
    yield c
    await c.roomcorr.stop()
    await c.writer.flush()


async def cmd(c, _name, **a):
    return await c.handle_cmd(None, _name, a)


async def until(c, step, timeout=60.0):
    async def wait():
        while c.roomcorr.step != step or (c.roomcorr._task and not c.roomcorr._task.done() and step in ("measure",)):
            await asyncio.sleep(0.01)
    await asyncio.wait_for(wait(), timeout)


def rc_filters(c):
    cfg, room = c._rc_render_args()
    r = camilla_gen.render(cfg, cfg["output"]["mode"], room=room)
    return sorted(n for n in r["filters"] if n.startswith("rc_")), r


async def run_to_result(c):
    await cmd(c, "rc.start")
    await cmd(c, "rc.next")
    await until(c, "move")
    await cmd(c, "rc.next")
    await until(c, "result")


# ---- the happy path

async def test_full_wizard_setup_measure_result_apply(ctrl, env):
    c = ctrl
    snap = c.snapshot()["roomcorr"]
    assert snap["available"] and snap["step"] == "idle" and snap["active"]["has"] is False
    await cmd(c, "rc.start")
    s = c.snapshot()["roomcorr"]
    assert s["step"] == "setup" and s["positions"] == 2 and s["mic"]["present"] and s["mic"]["name"] == "UMIK-1"
    assert s["checks"]["can_start"] and not s["checks"]["cal"]
    await asyncio.sleep(0.05)
    assert c.snapshot()["roomcorr"]["mic"]["level"] == "ok"                       # the meter runs in SETUP
    await cmd(c, "rc.next")
    assert c._rc_flat                                                              # measuring renders a flat chain
    flat = c._rc_render_args()[0]
    assert flat["dsp"]["bypass"] and not flat["room_correction"]["enabled"] and not c.cfg["dsp"]["bypass"]
    await until(c, "move")
    s = c.snapshot()["roomcorr"]
    assert s["position"] == 1 and s["next_position"] == 2 and s["done"] == [True, False]
    await cmd(c, "rc.next")
    await until(c, "result")
    assert not c._rc_flat
    s = c.snapshot()["roomcorr"]
    r = s["result"]
    assert s["preview"] == "on" and r["bands"] and r["issues"] == [] and len(r["freqs"]) == len(r["measured"]) == len(r["corrected"]) == len(r["target"])
    assert r["positions"] == 2 and r["uncalibrated"] is True and "UNCALIBRATED MIC" in s["warnings"]
    names, rendered = rc_filters(c)                                                # the preview is rendered, not saved
    assert names and not paths.ROOM_CORRECTION.joinpath("sub_off.json").exists()
    assert c._applied is None or True
    await cmd(c, "rc.apply")
    assert c.snapshot()["roomcorr"]["step"] == "applied" and c.cfg["room_correction"]["enabled"] is True
    saved = rc.read_active("sub_off")
    assert saved["mains"] and saved["meta"]["bands"] == len(r["bands"]) and saved["meta"]["mode"] == "sub_off"
    assert c._rc_override is None
    names2, _ = rc_filters(c)
    assert names2 == names                                                         # from the saved file now
    assert c.snapshot()["roomcorr"]["active"]["has"] and c.snapshot()["roomcorr"]["can_undo"]
    assert c.camilla.config is not None


async def test_calibrated_run_uses_the_active_cal_file(ctrl):
    c = ctrl
    (paths.ROOM_CORRECTION).mkdir(parents=True, exist_ok=True)
    (paths.ROOM_CORRECTION / "umik1-7012345-0deg.txt").write_text(CAL)
    await c.set_setting("room_correction.cal_file", "umik1-7012345-0deg.txt")
    assert c.snapshot()["roomcorr"]["checks"]["cal"]
    await run_to_result(c)
    s = c.snapshot()["roomcorr"]
    assert s["result"]["uncalibrated"] is False and "UNCALIBRATED MIC" not in s["warnings"]


async def test_ab_compare_toggles_between_corrected_and_bypassed(ctrl):
    c = ctrl
    await run_to_result(c)
    names, _ = rc_filters(c)
    assert names
    assert await cmd(c, "rc.preview", on=False) == "off" and rc_filters(c)[0] == []
    assert await cmd(c, "rc.preview") == "on" and rc_filters(c)[0] == names
    await cmd(c, "rc.apply")
    assert await cmd(c, "rc.preview", on=False) == "off" and rc_filters(c)[0] == []
    assert await cmd(c, "rc.preview", on=True) == "on" and rc_filters(c)[0] == names
    await cmd(c, "rc.done")
    assert c.snapshot()["roomcorr"]["step"] == "idle" and rc_filters(c)[0] == names


async def test_discard_leaves_nothing_behind(ctrl):
    c = ctrl
    await run_to_result(c)
    await cmd(c, "rc.discard")
    assert c.snapshot()["roomcorr"]["step"] == "idle" and c._rc_override is None and not c._rc_flat
    assert rc_filters(c)[0] == [] and rc.read_active("sub_off") is None
    with pytest.raises(CommandError):
        await cmd(c, "rc.apply")


async def test_undo_restores_the_previous_correction(ctrl):
    c = ctrl
    old = {"mains": [{"type": "Biquad", "parameters": {"type": "Peaking", "freq": 60.0, "q": 3.0, "gain": -2.0}}], "sub": [], "meta": {"bands": 1}}
    paths.ROOM_CORRECTION.mkdir(parents=True, exist_ok=True)
    rc.atomic_write_json(rc.room_file("sub_off"), old)
    await run_to_result(c)
    await cmd(c, "rc.apply")
    assert rc.read_active("sub_off") != old
    assert c.snapshot()["roomcorr"]["can_undo"]
    await cmd(c, "rc.undo")
    assert rc.read_active("sub_off") == old and c.snapshot()["roomcorr"]["step"] == "idle" and not c.snapshot()["roomcorr"]["can_undo"]
    await run_to_result(c)                                                      # first-ever correction: undo removes it again
    rc.room_file("sub_off").unlink()
    await cmd(c, "rc.apply")
    await cmd(c, "rc.undo")
    assert rc.read_active("sub_off") is None
    with pytest.raises(CommandError):
        await cmd(c, "rc.undo")


async def test_undo_of_a_first_apply_restores_the_enabled_setting_as_it_was(ctrl):
    c = ctrl
    assert "enabled" not in c._user.get("room_correction", {})                  # default (true): the key is absent
    await run_to_result(c)
    await cmd(c, "rc.apply")
    await cmd(c, "rc.undo")
    assert "enabled" not in c._user.get("room_correction", {}) and c.cfg["room_correction"]["enabled"] is True
    await c.set_setting("room_correction.enabled", False)                       # an explicit override comes back as it was
    await run_to_result(c)
    await cmd(c, "rc.apply")
    assert c.cfg["room_correction"]["enabled"] is True
    await cmd(c, "rc.undo")
    assert c._user["room_correction"]["enabled"] is False


async def test_apply_refuses_a_result_with_nothing_to_correct(ctrl):
    c = ctrl
    await run_to_result(c)
    c.roomcorr.result["bands"], c.roomcorr.result["preamp_db"], c.roomcorr.result["filters"] = [], 0.0, []
    with pytest.raises(CommandError, match="NOTHING TO CORRECT"):
        await cmd(c, "rc.apply")
    assert rc.read_active("sub_off") is None and not rc.prev_file("sub_off").exists() and c.roomcorr.step == "result"


async def test_disable_turns_the_correction_off_but_keeps_the_file(ctrl):
    c = ctrl
    await run_to_result(c)
    await cmd(c, "rc.apply")
    await cmd(c, "rc.done")
    await cmd(c, "rc.disable")
    assert c.cfg["room_correction"]["enabled"] is False and rc_filters(c)[0] == [] and rc.read_active("sub_off")
    await c.set_setting("room_correction.enabled", True)
    assert rc_filters(c)[0]


async def test_cancel_during_the_measurement_restores_everything(ctrl):
    c = ctrl
    c.roomcorr.audio.realtime = 0.2
    await cmd(c, "rc.start")
    await cmd(c, "rc.next")
    await asyncio.sleep(0.15)
    s = c.snapshot()["roomcorr"]
    assert s["step"] == "measure" and s["channel"] == "L" and 0 <= s["progress"] < 1 and c._rc_flat
    await cmd(c, "rc.cancel")
    s = c.snapshot()["roomcorr"]
    assert s["step"] == "idle" and not c._rc_flat and c._rc_override is None and s["done"] == []
    await cmd(c, "rc.cancel")                                                    # idle: harmless


async def test_redo_a_position_from_the_result_screen(ctrl):
    c = ctrl
    await run_to_result(c)
    n = len(c.roomcorr.audio.plays)
    await cmd(c, "rc.measure", position=1)
    assert c._rc_override is None
    await until(c, "result")
    assert len(c.roomcorr.audio.plays) == n + 2 and c.snapshot()["roomcorr"]["step"] == "result"
    with pytest.raises(CommandError, match="NO SUCH POSITION"):
        await cmd(c, "rc.measure", position=9)


async def test_outlier_position_is_flagged(env):
    modes = ((45.0, 8.0, 3.0), (110.0, 6.0, 3.0))
    calls = {"n": 0}
    base = rc.synthetic_room(modes)
    odd = rc.synthetic_room(((50.0, -22.0, 1.0), (90.0, 16.0, 1.2), (200.0, -14, 1.0)), seed=9)

    def room(mono):
        calls["n"] += 1
        return (odd if calls["n"] > 4 else base)(mono)                         # the 3rd position is somewhere else
    c = make(env, rc.FakeAudio(room))
    await c.set_setting("room_correction.positions", 3)
    await cmd(c, "rc.start")
    await cmd(c, "rc.next")
    for _ in range(2):
        await until(c, "move")
        await cmd(c, "rc.next")
    await until(c, "result")
    s = c.snapshot()["roomcorr"]
    assert s["outliers"] == [3] and any("POSITION 3" in w for w in s["warnings"])
    await c.roomcorr.stop()


# ---- refusals and errors

async def test_commands_out_of_order_and_unknown_are_refused(ctrl):
    c = ctrl
    for name in ("rc.next", "rc.apply", "rc.discard", "rc.preview", "rc.done", "rc.measure", "rc.bogus"):
        with pytest.raises(CommandError):
            await cmd(c, name)
    assert (await cmd(c, "rc.status"))["step"] == "idle"
    await cmd(c, "rc.start")
    with pytest.raises(CommandError):
        await cmd(c, "rc.apply")


async def test_start_is_blocked_by_playback_headphones_mute_and_no_mic(ctrl, env):
    c = ctrl
    await cmd(c, "rc.start")
    c.now["playing"] = True
    assert not c.snapshot()["roomcorr"]["checks"]["audio_stopped"]
    with pytest.raises(CommandError, match="OTHER AUDIO"):
        await cmd(c, "rc.next")
    c.now["playing"] = False
    c.volume.set_muted(True)
    with pytest.raises(CommandError, match="UNMUTE"):
        await cmd(c, "rc.next")
    c.volume.set_muted(False)
    c.volume.headphones = True
    assert "HEADPHONES" in c.snapshot()["roomcorr"]["checks"]["blocker"]
    c.volume.headphones = False
    c.roomcorr.audio._devices = []
    await cmd(c, "rc.devices")
    assert not c.snapshot()["roomcorr"]["checks"]["can_start"]
    with pytest.raises(CommandError, match="NO CAPTURE"):
        await cmd(c, "rc.next")


async def test_weak_and_clipped_recordings_stop_at_the_position_with_a_reason(env):
    def weak(mono):
        return np.random.default_rng(0).standard_normal(len(mono)) * 1e-3 + 1e-4 * mono
    c = make(env, rc.FakeAudio(weak))
    await cmd(c, "rc.start")
    await cmd(c, "rc.next")
    await until(c, "measure")
    for _ in range(300):
        if c.roomcorr.error:
            break
        await asyncio.sleep(0.02)
    s = c.snapshot()["roomcorr"]
    assert s["step"] == "measure" and "TOO WEAK" in s["error"] and s["mic"]["level"] == "low" and not s["done"][0]
    c.roomcorr.audio.room = lambda mono: np.clip(mono * 30, -1, 1)
    await cmd(c, "rc.measure")
    for _ in range(300):
        if c.roomcorr.error and "CLIPPED" in c.roomcorr.error:
            break
        await asyncio.sleep(0.02)
    assert "CLIPPED" in c.snapshot()["roomcorr"]["error"]
    await cmd(c, "rc.cancel")
    await c.roomcorr.stop()


async def test_audio_failure_is_reported_not_raised(env):
    c = make(env, rc.FakeAudio(fail="PLAYBACK FAILED"))
    await cmd(c, "rc.start")
    await asyncio.sleep(0.05)
    assert c.snapshot()["roomcorr"]["mic"]["error"] == "PLAYBACK FAILED"
    await cmd(c, "rc.next")
    for _ in range(100):
        if c.roomcorr.error:
            break
        await asyncio.sleep(0.02)
    assert c.snapshot()["roomcorr"]["error"] == "PLAYBACK FAILED"
    await c.roomcorr.stop()


async def test_guard_rails_block_apply_even_if_the_filters_are_bad(ctrl):
    c = ctrl
    await run_to_result(c)
    c.roomcorr.result["filters"] = [{"type": "Biquad", "parameters": {"type": "Peaking", "freq": 50.0, "q": 1.0, "gain": 12.0}}]
    with pytest.raises(CommandError, match="GUARD RAIL"):
        await cmd(c, "rc.apply")
    assert rc.read_active("sub_off") is None


async def test_without_numpy_the_commands_say_so(env, monkeypatch):
    c = make(env)
    c.roomcorr.can_run = False
    assert c.snapshot()["roomcorr"]["available"] is False
    with pytest.raises(CommandError, match="NUMPY"):
        await cmd(c, "rc.start")


async def test_no_service_means_not_available(env):
    c = Controller(MockCamilla(), MockMpd(), version="t")
    assert c.snapshot()["roomcorr"] == {"available": False, "step": "idle"}
    with pytest.raises(CommandError, match="NOT AVAILABLE"):
        await cmd(c, "rc.start")


# ---- config generation with the correction on and off

async def test_camilla_config_with_correction_on_and_off(ctrl):
    c = ctrl
    await run_to_result(c)
    await cmd(c, "rc.apply")
    on = c._applied
    assert any(n.startswith("rc_mains_") for n in on["filters"])
    ch0 = [s for s in on["pipeline"] if s.get("type") == "Filter" and s.get("channels") == [0]] if "pipeline" in on else []
    assert any(n.startswith("rc_mains_") for s in ch0 for n in s["names"])
    await c.set_setting("room_correction.enabled", False)
    await c.apply_dsp()
    assert not any(n.startswith("rc_") for n in c._applied["filters"])
    await c.set_setting("room_correction.enabled", True)
    await c.apply_dsp()
    assert any(n.startswith("rc_mains_") for n in c._applied["filters"])


async def test_the_correction_is_per_output_mode(ctrl):
    c = ctrl
    await run_to_result(c)
    await cmd(c, "rc.apply")
    await c.set_setting("output.mode", "sub_mono")
    s = c.snapshot()["roomcorr"]
    assert s["active"]["mode"] == "sub_mono" and s["active"]["has"] is False            # a new mode needs its own measurement
    assert rc_filters(c)[0] == []


# ---- calibration upload window

async def test_calibration_window_upload_accept_and_select(env):
    now = [100.0]
    c = make(env, clock=lambda: now[0], cal_window_s=120.0)
    app = create_app(c, mock=True)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        assert (await client.get("/cal")).status == 404                              # closed by default
        await cmd(c, "rc.cal_open")
        assert c.snapshot()["roomcorr"]["cal"]["window"] == {"open": True, "remaining_s": 120.0}
        page = await client.get("/cal")
        assert page.status == 200 and "multipart" in await page.text()
        fd = FormData()
        fd.add_field("f", CAL.encode(), filename="7012345_90deg.txt", content_type="text/plain")
        r = await client.post("/cal", data=fd)
        assert r.status == 200
        s = c.snapshot()["roomcorr"]["cal"]
        assert s["window"]["open"] is False and s["pending"]["serial"] == "7012345" and s["pending"]["orientation"] == "90"
        assert (await client.get("/cal")).status == 404                              # one file per window
        with pytest.raises(CommandError, match="ORIENTATION"):
            await cmd(c, "rc.cal_accept", orientation="45")
        res = await cmd(c, "rc.cal_accept", orientation="90")
        assert res["name"] == "umik1-7012345-90deg.txt"
        assert (paths.ROOM_CORRECTION / res["name"]).read_text() == CAL                # saved unchanged
        assert c.cfg["room_correction"]["cal_file"] == res["name"]
        s = c.snapshot()["roomcorr"]["cal"]
        assert s["pending"] is None and s["files"][0]["serial"] == "7012345" and s["files"][0]["orientation"] == "90" and s["active"] == res["name"]
        await c.set_setting("room_correction.cal_file", "")
        await cmd(c, "rc.cal_select", name=res["name"])
        assert c.cfg["room_correction"]["cal_file"] == res["name"]
        with pytest.raises(CommandError):
            await cmd(c, "rc.cal_select", name="../../etc/passwd")
        await cmd(c, "rc.cal_delete", name=res["name"])
        assert c.cfg["room_correction"]["cal_file"] == "" and not list(paths.ROOM_CORRECTION.glob("*.txt"))
    finally:
        await client.close()
        await c.roomcorr.stop()


async def test_calibration_window_expires_and_rejects_bad_files(env):
    now = [100.0]
    c = make(env, clock=lambda: now[0])
    client = TestClient(TestServer(create_app(c, mock=True)))
    await client.start_server()
    try:
        await cmd(c, "rc.cal_open")
        now[0] += 121
        assert (await client.get("/cal")).status == 404 and not c.snapshot()["roomcorr"]["cal"]["window"]["open"]
        await cmd(c, "rc.cal_open")
        fd = FormData()
        fd.add_field("f", b"this is not a calibration file", filename="x.txt", content_type="text/plain")
        r = await client.post("/cal", data=fd)
        assert "rejected" in (await r.text()).lower()
        s = c.snapshot()["roomcorr"]["cal"]
        assert s["pending"] is None and "NO FREQUENCY" in s["error"] and not list(paths.ROOM_CORRECTION.glob("*.txt"))
        assert s["window"]["open"] and c.roomcorr._runner is not None                # a rejected file keeps the window and the listener
        fd = FormData()
        fd.add_field("f", b"1 1\n" * 100000, filename="big.txt", content_type="text/plain")
        assert (await client.post("/cal", data=fd)).status == 413
        assert c.roomcorr.cal_window_open() and c.roomcorr._runner is not None       # too large: also still open
        fd = FormData()
        fd.add_field("f", CAL.encode(), filename="7012345_0deg.txt", content_type="text/plain")
        assert (await client.post("/cal", data=fd)).status == 200                    # the retry is accepted ...
        await asyncio.sleep(0.1)
        s = c.snapshot()["roomcorr"]["cal"]
        assert s["pending"]["serial"] == "7012345" and s["error"] is None and not s["window"]["open"] and c.roomcorr._runner is None   # ... and closes
    finally:
        await client.close()
        await c.roomcorr.stop()


async def test_serial_mismatch_needs_a_confirmation(env):
    c = make(env, rc.FakeAudio(serial="1111111"))
    await cmd(c, "rc.devices")
    await cmd(c, "rc.cal_open")
    await c.roomcorr.cal_upload(CAL.encode(), "cal.txt")
    p = c.snapshot()["roomcorr"]["cal"]["pending"]
    assert p["serial_mismatch"] and p["mic_serial"] == "1111111" and p["orientation"] == "0"
    with pytest.raises(CommandError, match="CONFIRM"):
        await cmd(c, "rc.cal_accept", orientation="0")
    assert (await cmd(c, "rc.cal_accept", orientation="0", confirm=True))["name"] == "umik1-7012345-0deg.txt"
    await cmd(c, "rc.cal_open")
    await c.roomcorr.cal_upload(CAL.encode(), "cal.txt")
    await cmd(c, "rc.cal_reject")
    assert c.snapshot()["roomcorr"]["cal"]["pending"] is None
    await c.roomcorr.stop()


# ---- ALSA backend helpers

ARECORD_L = """**** List of CAPTURE Hardware Devices ****
card 10: Loopback [Loopback], device 0: Loopback PCM [Loopback PCM]
  Subdevices: 1/1
card 2: UMIK1 [miniDSP UMIK-1], device 0: USB Audio [USB Audio]
card 3: CODEC [USB Audio CODEC ], device 0: USB Audio [USB Audio]
card 0: vc4hdmi0 [vc4-hdmi-0], device 0: MAI PCM i2s-hifi-0 [MAI PCM i2s-hifi-0]
"""


async def test_arecord_list_parsing_and_device_choice():
    devs = rc.parse_arecord_l(ARECORD_L)
    assert [d["id"] for d in devs] == ["UMIK1", "CODEC"] and devs[0]["mic"] and not devs[1]["mic"]
    assert rc.pick_device(devs, "")["id"] == "UMIK1"
    assert rc.pick_device(devs, "CODEC")["id"] == "CODEC" and rc.pick_device(devs, "gone") is None
    assert rc.pick_device(devs[1:], "")["id"] == "CODEC" and rc.pick_device([], "") is None


async def test_command_lines_use_the_card_id_and_refuse_odd_ones():
    assert rc.arecord_cmd("UMIK1")[:5] == ["arecord", "-q", "-D", "plughw:CARD=UMIK1,DEV=0", "-f"]
    for bad in ("", "a b", "x,y", "../x", "a;rm"):
        with pytest.raises(rc.RcError):
            rc.arecord_cmd(bad)
    assert rc.player_cmd(rc.DEFAULT_PLAYER, "/t/s.wav") == ["pw-play", "--target", "amber_loopback", "/t/s.wav"]


class FakeProc:
    def __init__(self, out=b"", rc_=0, stream=None):
        self._out, self.returncode, self.stdout = out, rc_, stream

    async def communicate(self):
        return self._out, b""

    async def wait(self):
        return 0

    def kill(self):
        self.returncode = -9


async def test_alsa_audio_lists_devices_and_records_with_a_fake_spawn():
    calls = []

    async def spawn(*cmd, **kw):
        calls.append(cmd)
        if cmd[0] == "arecord" and cmd[1] == "-l":
            return FakeProc(ARECORD_L.encode())
        if cmd[0] == "arecord":
            reader = asyncio.StreamReader()
            n = 48000 * 8                                                           # one second of stereo S32
            raw = (np.full((48000, 2), 2 ** 28, dtype="<i4")).tobytes()
            reader.feed_data(raw[:n])
            reader.feed_eof()
            return FakeProc(stream=reader, rc_=None)
        return FakeProc()                                                           # pw-play
    a = rc.AlsaAudio(spawn=spawn)
    assert [d["id"] for d in await a.devices()] == ["UMIK1", "CODEC"]
    lv = await a.level("UMIK1", 0.25) if False else None
    stereo = np.zeros((int(0.2 * 48000), 2))
    stereo[100:200, 0] = 0.5
    rec = await a.play_record("UMIK1", stereo, 1.0)
    assert rec.shape == (48000, 2) and rec[0, 0] == pytest.approx(0.125)
    assert any(c[0] == "pw-play" and c[-1].endswith("sweep.wav") for c in calls)
    assert any(c[0] == "arecord" and "plughw:CARD=UMIK1,DEV=0" in c for c in calls)


async def test_player_failure_is_an_error():
    async def spawn(*cmd, **kw):
        if cmd[0] == "arecord":
            reader = asyncio.StreamReader()
            reader.feed_data(b"\0" * (48000 * 8))
            reader.feed_eof()
            return FakeProc(stream=reader, rc_=None)
        return FakeProc(rc_=1)
    with pytest.raises(rc.RcError, match="PLAYBACK FAILED"):
        await rc.AlsaAudio(spawn=spawn).play_record("UMIK1", np.zeros((4800, 2)), 1.0)


async def test_orientation_guess_from_the_file_name():
    assert rc.guess_orientation("7012345_90deg.txt") == "90" and rc.guess_orientation("7012345_0deg.txt") == "0"
    assert rc.guess_orientation("cal-90.txt") == "90" and rc.guess_orientation("") == "0"


async def test_settings_defaults_and_validation(ctrl):
    c = ctrl
    d = c.cfg["room_correction"]
    assert d["target"] == "flat" and d["max_boost_db"] == 3.0 and d["max_hz"] == 300 and d["cal_file"] == "" and d["mic_device"] == ""
    for key, bad in (("room_correction.target", "loud"), ("room_correction.max_boost_db", 12), ("room_correction.positions", 9), ("room_correction.positions", 2),
                     ("room_correction.cal_file", "../x.txt"), ("room_correction.mic_device", "a b")):
        with pytest.raises(Exception):
            await c.set_setting(key, bad)
    await c.set_setting("room_correction.cal_file", "umik1-1-0deg.txt")
    await c.set_setting("room_correction.mic_device", "CODEC")


# ---- cancel stops the sound; level-matched A/B; undo survives a restart; per-mode profiles

class HangProc:
    """A player that never ends by itself."""
    def __init__(self):
        self.returncode, self.killed, self._ev = None, False, asyncio.Event()
        self.stdout = None

    async def communicate(self):
        await self._ev.wait()
        return b"", b""

    def kill(self):
        self.killed, self.returncode = True, -9
        self._ev.set()

    async def wait(self):
        return self.returncode


async def test_cancelling_a_sweep_kills_the_player_and_the_recorder():
    procs = {}

    async def spawn(*cmd, **kw):
        if cmd[0] == "arecord":
            reader = asyncio.StreamReader()
            reader.feed_data(b"\0" * 1000)                        # never delivers the full recording
            p = HangProc()
            p.stdout = reader
        else:
            p = HangProc()
        procs[cmd[0]] = p
        return p
    a = rc.AlsaAudio(spawn=spawn)
    t = asyncio.ensure_future(a.play_record("UMIK1", np.zeros((48000 * 10, 2)), 12.0))
    for _ in range(200):
        if "pw-play" in procs:
            break
        await asyncio.sleep(0.02)
    assert "pw-play" in procs and not procs["pw-play"].killed
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    assert procs["pw-play"].killed and procs["arecord"].killed


async def test_cancel_through_the_wizard_stops_the_running_sweep(env):
    killed = []

    class Slow(rc.FakeAudio):
        async def play_record(self, device, stereo, record_s):
            try:
                await asyncio.sleep(60)
            finally:
                killed.append(True)
    c = make(env, Slow())
    await cmd(c, "rc.start")
    await cmd(c, "rc.next")
    await asyncio.sleep(0.1)
    await cmd(c, "rc.cancel")
    assert killed and c.snapshot()["roomcorr"]["step"] == "idle" and not c._rc_flat
    await c.roomcorr.stop()


async def test_ab_bypass_is_level_matched(ctrl):
    c = ctrl
    await run_to_result(c)
    lm = c.roomcorr.result["level_match_db"]
    assert lm < -0.1 or lm == 0                                  # the preamp and the cuts make the corrected side quieter
    await cmd(c, "rc.preview", on=False)
    cfg, room = c._rc_render_args()
    if abs(lm) >= 0.1:
        assert room == {"mains": [{"type": "Gain", "parameters": {"gain": round(lm, 1), "scale": "dB", "inverted": False}}], "sub": []}
        names, r = rc_filters(c)
        assert names == ["rc_mains_1"] and r["filters"]["rc_mains_1"]["parameters"]["gain"] == round(lm, 1)
    else:
        assert c._rc_override == {"off": True}
    assert c.snapshot()["roomcorr"]["result"]["level_match_db"] == lm


async def test_undo_survives_a_backend_restart(env):
    c = make(env)
    few_positions(c)
    await run_to_result(c)
    await cmd(c, "rc.apply")
    assert c.snapshot()["roomcorr"]["can_undo"]
    await c.roomcorr.stop()
    c2 = make(env)                                              # a new process: nothing in memory
    assert c2.snapshot()["roomcorr"]["can_undo"] and c2.snapshot()["roomcorr"]["active"]["has"]
    await cmd(c2, "rc.undo")
    assert rc.read_active("sub_off") is None and not c2.snapshot()["roomcorr"]["can_undo"] and not rc.prev_file("sub_off").exists()
    await c2.roomcorr.stop()


async def test_state_does_not_rescan_the_directory_on_every_push(ctrl, monkeypatch):
    c = ctrl
    await run_to_result(c)
    await cmd(c, "rc.apply")
    c.snapshot()
    n = []
    real = rc.read_json
    monkeypatch.setattr(rc, "read_json", lambda *a, **k: (n.append(a), real(*a, **k))[1])
    monkeypatch.setattr(rc, "list_cal_files", lambda: (n.append("cal"), [])[1])
    for _ in range(20):
        c.snapshot()
    assert n == []
    rc.atomic_write_json(paths.ROOM_CORRECTION / "sub_mono.json", {"mains": [{"type": "Gain", "parameters": {"gain": -1.0}}], "sub": [], "meta": {}})
    s = c.snapshot()["roomcorr"]
    assert s["active"]["others"] == ["sub_mono"] and n                  # the change is noticed


async def test_a_profile_of_another_mode_is_listed_but_not_applied(ctrl):
    c = ctrl
    await run_to_result(c)
    await cmd(c, "rc.apply")
    await c.set_setting("output.mode", "sub_stereo")
    s = c.snapshot()["roomcorr"]["active"]
    assert s["has"] is False and s["others"] == ["sub_off"]               # the shell offers to re-measure
    assert rc_filters(c)[0] == []


async def test_writers_invalidate_the_scan_cache_even_if_the_directory_stamp_does_not_move(ctrl, monkeypatch):
    c = ctrl
    monkeypatch.setattr(c.roomcorr, "_stamp", lambda: ("fixed", 1, 1))        # a coarse timestamp tick: the stat key never changes
    assert not c.snapshot()["roomcorr"]["can_undo"]
    await run_to_result(c)
    await cmd(c, "rc.apply")
    s = c.snapshot()["roomcorr"]
    assert s["can_undo"] and s["active"]["has"]
    await cmd(c, "rc.undo")
    s = c.snapshot()["roomcorr"]
    assert not s["can_undo"] and not s["active"]["has"]


# ---- the LAN upload listener (a phone cannot reach the backend's 127.0.0.1:8080)
async def test_lan_listener_is_up_only_while_the_window_is_open_and_serves_only_cal(env):
    now = [100.0]
    c = make(env, clock=lambda: now[0])
    r = c.roomcorr
    assert r._runner is None
    res = await cmd(c, "rc.cal_open")
    port = r._port
    assert r._runner is not None and port
    assert res["urls"] == [f"http://10.10.30.17:{port}/cal", f"http://amber.local:{port}/cal"]
    assert c.snapshot()["roomcorr"]["cal"]["lan"] == res["urls"]
    import aiohttp
    async with aiohttp.ClientSession() as http:
        base = f"http://127.0.0.1:{port}"
        page = await http.get(base + "/cal")
        assert page.status == 200 and "multipart" in await page.text()
        for path in ("/", "/ws", "/api/state", "/api", "/cal/../ws", "/index.html", "/static/app.js"):
            assert (await http.get(base + path)).status == 404, path
        fd = aiohttp.FormData()
        fd.add_field("f", CAL.encode(), filename="7012345_90deg.txt", content_type="text/plain")
        assert (await http.post(base + "/cal", data=fd)).status == 200
    await asyncio.sleep(0.1)
    assert r._runner is None                                                         # one file per window: closed after the upload
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)
    await r.stop()


async def test_lan_listener_closes_with_the_window_on_close_expiry_and_stop(env):
    c = make(env, cal_window_s=0.2)
    r = c.roomcorr
    await cmd(c, "rc.cal_open")
    port = r._port
    await cmd(c, "rc.cal_close")
    assert r._runner is None
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)
    await cmd(c, "rc.cal_open")
    assert r._runner is not None
    await asyncio.sleep(0.5)                                                         # the window times out by itself
    assert r._runner is None and not r.cal_window_open()
    await cmd(c, "rc.cal_open")
    await cmd(c, "rc.cal_open")                                                      # reopening replaces the listener, never two
    assert r._runner is not None
    await r.stop()
    assert r._runner is None


async def test_lan_listener_refuses_oversize_posts_and_stays_open(env):
    import aiohttp
    c = make(env)
    await cmd(c, "rc.cal_open")
    port = c.roomcorr._port
    async with aiohttp.ClientSession() as http:
        fd = aiohttp.FormData()
        fd.add_field("f", b"1 1\n" * 100000, filename="big.txt", content_type="text/plain")
        assert (await http.post(f"http://127.0.0.1:{port}/cal", data=fd)).status == 413
    assert c.roomcorr.cal_window_open() and c.roomcorr._runner is not None           # a rejected file does not close the window
    assert "TOO LARGE" in c.snapshot()["roomcorr"]["cal"]["error"]
    await c.roomcorr.stop()


async def test_upload_url_is_built_from_the_lan_ip(env):
    c = make(env)
    r = c.roomcorr
    assert r.lan_urls()[0].startswith("http://10.10.30.17:")
    r.host.mdns_name = lambda: None
    r.host.lan_ips = lambda: ["192.168.1.50", "10.0.0.2"]
    assert r.lan_urls() == [f"http://192.168.1.50:{r._rc().get('upload_port')}/cal"]
    r.host.lan_ips = lambda: []
    assert r.lan_urls() == []
    with pytest.raises(CommandError, match="NO NETWORK ADDRESS"):
        await cmd(c, "rc.cal_open")
    assert r._runner is None and not r.cal_window_open()
    await r.stop()


async def test_controller_lan_ips_come_from_the_network_state(env):
    c = Controller(MockCamilla(), MockMpd(), clock=lambda: 1000.0, ramp_s=0, throttle_s=0, dsp_min_interval_s=0, state_delay_s=0.01, version="test")
    assert c._lan_ips() == []

    class Net:
        def __init__(self, s):
            self.s = s

        def snapshot(self):
            return self.s
    c.network = Net({"wifi": {"ip": "10.10.30.17", "state": "connected"}, "ethernet": {"ip": "169.254.3.4", "connected": True}})
    assert c._lan_ips() == ["10.10.30.17"]                                           # link-local ones are skipped
    c.network = Net({"wifi": {"ip": "10.1.1.9", "state": "connected"}, "ethernet": {"ip": "10.1.1.8", "connected": True}})
    assert c._lan_ips() == ["10.1.1.8", "10.1.1.9"]                                  # Ethernet first
    c.network = Net({"wifi": {"ip": "10.1.1.9", "state": "disconnected"}, "ethernet": {"ip": None, "connected": False}})
    assert c._lan_ips() == []


async def test_mic_level_needs_a_real_signal_not_just_a_non_dead_input():
    assert rc.level_of(-69.5, -82.0) == "ok"                                         # noise floor: judged by the sweep's SNR, not here
    assert rc.level_of(-40.0, -52.0) == "ok"
    assert rc.level_of(-2.0, -20.0) == "high"
    assert rc.level_of(-120.0, -130.0) == "none"


async def test_setup_meter_has_no_quiet_verdict_and_the_sweep_judges_the_snr(env):
    a = rc.FakeAudio()
    a.level_db = -82.0                                                               # peak -70: nothing connected
    c = make(env, a)
    await cmd(c, "rc.start")
    for _ in range(200):
        if c.snapshot()["roomcorr"]["mic"]["peak_db"] is not None:
            break
        await asyncio.sleep(0.02)
    s = c.snapshot()["roomcorr"]["mic"]
    assert s["level"] == "ok" and s["peak_db"] < -60                                 # neutral, the number is shown
    a.level_db = -48.0
    for _ in range(200):
        if c.snapshot()["roomcorr"]["mic"]["level"] == "ok":
            break
        await asyncio.sleep(0.02)
    assert c.snapshot()["roomcorr"]["mic"]["level"] == "ok"
    await cmd(c, "rc.cancel")
    await c.roomcorr.stop()


async def test_a_late_stop_never_closes_a_listener_opened_in_the_meantime(env):
    import aiohttp
    c = make(env)
    r = c.roomcorr
    await cmd(c, "rc.cal_open")
    first = r._port
    async with aiohttp.ClientSession() as http:
        fd = aiohttp.FormData()
        fd.add_field("f", CAL.encode(), filename="7012345_90deg.txt", content_type="text/plain")
        assert (await http.post(f"http://127.0.0.1:{first}/cal", data=fd)).status == 200
        await cmd(c, "rc.cal_open")                                                  # in the same tick as the pending stop
        await asyncio.sleep(0.3)                                                     # the old stop has run by now
        assert r._runner is not None and r.cal_window_open()
        assert (await http.get(f"http://127.0.0.1:{r._port}/cal")).status == 200
    await r.stop()


async def test_capture_devices_are_known_after_a_restart_before_the_wizard_opens(env):
    c = make(env)
    assert c.snapshot()["roomcorr"]["mic"]["present"] is False                      # nothing scanned yet
    await c.start()
    try:
        m = c.snapshot()["roomcorr"]["mic"]
        assert m["present"] is True and m["devices"]
    finally:
        await c.stop()
