import asyncio
import time
import json

import pytest
import pytest_asyncio

from amber import paths, settings
from amber.backend import state
from amber.backend.camilla import AUX1, AUX2, MockCamilla
from amber.backend.controller import Client, CommandError, Controller
from amber.backend.mpd import MockMpd

pytestmark = pytest.mark.asyncio


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class RecordingCamilla(MockCamilla):
    def __init__(self):
        super().__init__()
        self.log = []

    async def set_main_volume(self, db):
        self.log.append(("main", db))
        await super().set_main_volume(db)

    async def set_main_mute(self, on):
        self.log.append(("main_mute", on))
        await super().set_main_mute(on)

    async def set_fader(self, fader, *, db=None, mute=None):
        self.log.append(("fader", fader, db, mute))
        await super().set_fader(fader, db=db, mute=mute)


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send_str(self, text):
        self.sent.append(json.loads(text))


@pytest_asyncio.fixture
async def ctrl(env):
    clock = Clock()
    c = Controller(RecordingCamilla(), MockMpd(), clock=clock, ramp_s=0, throttle_s=0, dsp_min_interval_s=0,
                   state_delay_s=0.01, version="test")
    c.test_clock = clock
    c.client = Client(FakeWS())
    c.clients.add(c.client)
    await c.apply_dsp(force=True)
    c.camilla.log.clear()
    yield c
    await c.writer.flush()


async def settle():
    await asyncio.sleep(0.05)


async def events(c, name):
    await asyncio.sleep(0.02)
    return [m for m in c.client.ws.sent if m["type"] == "event" and m["name"] == name]


async def test_startup_applies_config_volume_and_speaker_gates(ctrl):
    cam = ctrl.camilla
    assert cam.config["devices"]["playback"]["channels"] == 8
    assert cam.main_db == -40.0 and cam.main_mute is False
    assert cam.faders[AUX1]["mute"] is False and cam.faders[AUX2]["mute"] is True
    ctrl._write_generated()                     # start() does this; the fixture skips start()
    assert (paths.GENERATED / "active.yml").exists()


async def test_snapshot_matches_contract(ctrl):
    s = ctrl.snapshot()
    assert set(s) == {"version", "now", "volume", "output", "dsp", "audio", "display", "sleep", "standby", "services", "spotify", "bluetooth", "nas", "youtube", "usb", "update", "network", "roomcorr", "devices", "hardware"}
    assert set(s["now"]) == {"source", "title", "artist", "album", "duration", "position", "updated_at", "playing", "cover_url"}
    assert s["volume"] == {"db": -40.0, "min_db": -80.0, "max_db": -6.0, "muted": False, "output": "speakers"}
    assert s["output"] == {"mode": "sub_off", "headphones": False, "label": "STEREO"}
    assert set(s["dsp"]) == {"bypass", "preset", "clipped", "clip", "headroom_db", "state", "user_presets"}
    assert s["display"] == {"power": "on"} and s["standby"] is False
    assert s["hardware"]["dac_present"] is False
    json.dumps(s)


async def test_headphone_plug_sequence(ctrl):
    cam = ctrl.camilla
    await ctrl.on_input("headphones", True)
    assert ctrl.volume.headphones and ctrl.snapshot()["volume"]["output"] == "headphones"
    assert ctrl.snapshot()["volume"]["max_db"] == -20.0
    log = [e for e in cam.log if e[0] in ("main", "fader")]
    assert log == [("fader", AUX1, None, True),          # speakers fade out first
                   ("main", -45.0),                      # headphone start level
                   ("fader", AUX2, None, False)]         # then the headphones open
    assert cam.faders[AUX1]["mute"] and not cam.faders[AUX2]["mute"]
    assert (await events(ctrl, "notice"))[-1]["data"] == {"text": "HEADPHONES"}


async def test_headphone_unplug_restores_speakers(ctrl):
    cam = ctrl.camilla
    await ctrl.set_volume(-33)
    await ctrl.on_input("headphones", True)
    await ctrl.set_volume(-40, step=False)
    cam.log.clear()
    await ctrl.on_input("headphones", False)
    log = [e for e in cam.log if e[0] in ("main", "fader")]
    assert log == [("fader", AUX2, None, True), ("main", -33.0), ("fader", AUX1, None, False)]
    assert ctrl.volume.db == -33.0
    await ctrl.on_input("headphones", True)             # remembered headphone level comes back
    assert ctrl.volume.db == -40.0


async def test_headphone_already_in_at_boot_is_a_noop_repeat(ctrl):
    await ctrl.on_input("headphones", True)
    n = len(ctrl.camilla.log)
    await ctrl.on_input("headphones", True)
    assert len(ctrl.camilla.log) == n


async def test_volume_commands_clamp_and_unmute(ctrl):
    assert await ctrl.handle_cmd(None, "volume.set", {"db": 5}) == {"db": -6.0}
    assert await ctrl.handle_cmd(None, "volume.step", {"steps": -4}) == {"db": -10.0}
    await ctrl.handle_cmd(None, "volume.mute", {"on": True})
    assert ctrl.camilla.main_mute and ctrl.snapshot()["volume"]["muted"]
    await ctrl.handle_cmd(None, "volume.step", {"steps": 1})
    assert not ctrl.camilla.main_mute and ctrl.camilla.main_db == -9.0
    assert (await events(ctrl, "volume"))[-1]["data"]["db"] == -9.0
    await ctrl.on_input("headphones", True)
    assert await ctrl.handle_cmd(None, "volume.set", {"db": -5}) == {"db": -39.0}   # headphones: one jump rises <= 6 dB from the -45 start level


async def test_encoder_and_push_default_to_volume_and_playpause(ctrl):
    await ctrl.on_input("encoder", 5)
    assert ctrl.volume.db == -35.0
    await ctrl._select_source("nas")                 # a boot starts with no source (UX2-38): the push toggles the selected source
    await ctrl.on_input("push", None)
    assert ctrl.mpd.playing is True and ctrl.now["playing"] is True
    await ctrl.on_input("long", None)
    assert await events(ctrl, "home")


async def test_grabbed_encoder_goes_to_page(ctrl):
    await ctrl.handle_cmd(ctrl.client, "input.grab", {"on": True})
    await ctrl.on_input("encoder", -2)
    await ctrl.on_input("push", None)
    await ctrl.on_input("long", None)
    assert ctrl.volume.db == -40.0 and not ctrl.mpd.playing
    assert (await events(ctrl, "encoder"))[-1]["data"] == {"delta": -2}
    assert await events(ctrl, "encoder_push") and await events(ctrl, "encoder_long") and await events(ctrl, "home")
    await ctrl.handle_cmd(ctrl.client, "input.grab", {"on": False})
    await ctrl.on_input("encoder", 1)
    assert ctrl.volume.db == -39.0


async def test_idle_events_reach_clients_and_standby_mutes(ctrl):
    clock = ctrl.test_clock
    await ctrl.poll_camilla()
    clock.t += 3 * 60
    await ctrl.tick()
    assert ctrl.snapshot()["display"]["power"] == "dim" and await events(ctrl, "dim")
    clock.t += 8 * 60
    await ctrl.tick()
    assert ctrl.snapshot()["display"]["power"] == "off" and await events(ctrl, "sleep")
    clock.t += 30 * 60
    await ctrl.tick()
    s = ctrl.snapshot()
    assert s["standby"] and ctrl.camilla.main_mute
    assert ctrl.camilla.faders[AUX1]["mute"] and ctrl.camilla.faders[AUX2]["mute"]
    assert s["dsp"]["state"] == "idle"
    await settle()
    assert state.load()["standby"] is True                         # written on standby
    await ctrl.handle_cmd(None, "display.wake", {})
    assert not ctrl.snapshot()["standby"] and not ctrl.camilla.main_mute
    assert not ctrl.camilla.faders[AUX1]["mute"] and ctrl.camilla.faders[AUX2]["mute"]
    assert await events(ctrl, "wake") and ctrl.snapshot()["display"]["power"] == "on"


async def test_standby_with_headphones_keeps_both_gates_closed_then_resumes_on_headphones(ctrl):
    await ctrl.on_input("headphones", True)
    await ctrl.dispatch_idle(ctrl.idle.enter_standby())
    assert ctrl.camilla.faders[AUX1]["mute"] and ctrl.camilla.faders[AUX2]["mute"] and ctrl.camilla.main_mute
    await ctrl.activity()
    assert ctrl.camilla.faders[AUX1]["mute"] and not ctrl.camilla.faders[AUX2]["mute"]


async def test_playback_keeps_screen_on_and_wakes(ctrl):
    await ctrl.dispatch_idle(ctrl.idle.sleep())
    await ctrl._select_source("nas")                         # a boot starts with no source (UX2-38); transport acts on the selected one
    await ctrl.handle_cmd(None, "transport.play", {})        # activity + playing
    assert ctrl.snapshot()["display"]["power"] == "on"
    ctrl.test_clock.t += 3600
    await ctrl.tick()
    assert ctrl.snapshot()["display"]["power"] == "dim" and not ctrl.snapshot()["standby"]


async def test_audio_activity_counts_as_playing(ctrl):
    ctrl.camilla.rms_db = -30.0
    for _ in range(3 * 60 + 5):                  # the backend polls once a second
        ctrl.test_clock.t += 1
        await ctrl.poll_camilla()
        await ctrl.tick()
    assert ctrl.idle.playing and ctrl.snapshot()["display"]["power"] == "dim"
    ctrl.camilla.rms_db = -120.0
    await ctrl.poll_camilla()
    ctrl.test_clock.t += 10
    await ctrl.tick()
    assert not ctrl.idle.playing


async def test_clip_indicator_holds_then_clears(ctrl):
    await ctrl.poll_camilla()
    assert ctrl.snapshot()["dsp"]["clipped"] is False
    ctrl.camilla.clipped += 3
    await ctrl.poll_camilla()
    assert ctrl.snapshot()["dsp"]["clipped"] is True
    ctrl.test_clock.t += 5
    await ctrl.poll_camilla()
    assert ctrl.snapshot()["dsp"]["clipped"] is False


async def test_settings_set_reply_and_live_effects(ctrl):
    assert await ctrl.handle_cmd(None, "settings.set", {"key": "display.dim_after_min", "value": 1}) == "live"
    assert ctrl.idle.cfg.dim_after_min == 1
    assert await ctrl.handle_cmd(None, "settings.set", {"key": "audio.sample_rate", "value": 96000}) == "install"
    await settle()
    assert ctrl.camilla.config["devices"]["samplerate"] == 44100      # stored for install.sh, not applied live
    assert ctrl.cfg["audio"]["sample_rate"] == 96000
    msg = [m for m in ctrl.client.ws.sent if m["type"] == "settings"][-1]
    assert msg["data"]["values"]["display"]["dim_after_min"] == 1 and "schema" in msg["data"]
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "settings.set", {"key": "hardware.dac_present", "value": True})
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "settings.set", {"key": "display.glow", "value": "nuclear"})
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "settings.set", {"key": "display.glow"})


async def test_output_mode_change_reloads_config(ctrl):
    n = ctrl.camilla.configs_set
    await ctrl.handle_cmd(None, "settings.set", {"key": "output.mode", "value": "sub_stereo"})
    await settle()
    await ctrl.flush_settings()
    assert ctrl.camilla.configs_set == n + 1
    assert "sub_lp" in ctrl.camilla.config["filters"]
    assert ctrl.snapshot()["output"] == {"mode": "sub_stereo", "headphones": False, "label": "2.2 STEREO SUB"}
    assert "sub_stereo" in (paths.GENERATED / "active.yml").read_text().splitlines()[1]


async def test_unchanged_dsp_does_not_reload(ctrl):
    n = ctrl.camilla.configs_set
    await ctrl.handle_cmd(None, "settings.set", {"key": "display.glow", "value": "high"})
    await ctrl.handle_cmd(None, "settings.set", {"key": "sub.invert", "value": False})
    await settle()
    assert ctrl.camilla.configs_set == n


async def test_presets_bypass_and_headroom(ctrl):
    await ctrl.handle_cmd(None, "dsp.preset", {"name": "loudness"})
    await settle()
    d = ctrl.snapshot()["dsp"]
    assert d["preset"] == "loudness" and d["headroom_db"] > 3
    assert ctrl.camilla.config["filters"]["preamp"]["parameters"]["gain"] == -d["headroom_db"]
    assert "bass" in ctrl.camilla.config["filters"]
    await ctrl.handle_cmd(None, "dsp.bypass", {"on": True})
    await settle()
    assert ctrl.snapshot()["dsp"]["bypass"] and "bass" not in ctrl.camilla.config["filters"]
    assert ctrl.camilla.config["filters"]["preamp"]["parameters"]["gain"] == -d["headroom_db"]   # level matched
    await ctrl.handle_cmd(None, "settings.set", {"key": "dsp.bass_db", "value": 1.0})
    assert ctrl.snapshot()["dsp"]["preset"] == "custom"
    await ctrl.handle_cmd(None, "dsp.preset", {"name": "flat"})
    assert ctrl.snapshot()["dsp"]["preset"] == "flat" and ctrl.snapshot()["dsp"]["headroom_db"] == 0.0
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "dsp.preset", {"name": "nope"})


async def test_max_volume_setting_reclamps_live_volume(ctrl):
    await ctrl.handle_cmd(None, "volume.set", {"db": -10})
    await ctrl.handle_cmd(None, "settings.set", {"key": "audio.max_volume_db", "value": -20})
    assert ctrl.volume.db == -20.0 and ctrl.camilla.main_db == -20.0


async def test_vu_pre_tap_compensates_main_volume(ctrl):
    await ctrl.handle_cmd(None, "settings.set", {"key": "vu.tap", "value": "pre"})
    await settle()
    assert ctrl.camilla.faders[3]["db"] == 40.0
    await ctrl.handle_cmd(None, "volume.set", {"db": -25})
    assert ctrl.camilla.faders[3]["db"] == 25.0


async def test_source_select_transport_and_misc_commands(ctrl):
    await ctrl.handle_cmd(None, "source.select", {"source": "spotify"})
    assert ctrl.snapshot()["now"]["source"] == "spotify"
    await ctrl.handle_cmd(None, "transport.toggle", {})           # no MPRIS yet: ignored, not an error
    assert not ctrl.mpd.playing
    await ctrl.handle_cmd(None, "source.select", {"source": "nas"})
    await ctrl.handle_cmd(None, "transport.next", {})
    assert ctrl.mpd.index == 1
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "source.select", {"source": "tape"})
    await ctrl.handle_cmd(None, "app.home", {})
    assert await events(ctrl, "home")
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "nonsense", {})
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "transport.explode", {})
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "volume.set", {})


async def test_display_sleep_command(ctrl):
    await ctrl.handle_cmd(None, "display.sleep", {})
    assert ctrl.snapshot()["display"]["power"] == "off" and not ctrl.snapshot()["standby"]


async def test_poweroff_needs_confirm(env):
    calls = []

    async def fake():
        calls.append(1)

    c = Controller(RecordingCamilla(), MockMpd(), poweroff=fake, state_delay_s=0.01)
    with pytest.raises(CommandError):
        await c.handle_cmd(None, "system.poweroff", {})
    with pytest.raises(CommandError):
        await c.handle_cmd(None, "system.poweroff", {"confirm": "yes"})
    assert calls == []
    await c.handle_cmd(None, "system.poweroff", {"confirm": True})
    assert calls == [1] and c.camilla.main_mute


async def test_state_persists_and_restores(env):
    c = Controller(RecordingCamilla(), MockMpd(), state_delay_s=0.01)
    await c.on_input("headphones", True)
    await c.set_volume(-42)
    await c.handle_cmd(None, "source.select", {"source": "bluetooth"})
    await asyncio.sleep(0.1)
    saved = state.load()
    assert saved["headphones_db"] == -42.0 and saved["source"] == "bluetooth"
    c2 = Controller(RecordingCamilla(), MockMpd())
    assert c2.volume.headphones_db == -42.0 and c2.now["source"] is None          # a boot always starts with no source (UX2-38)
    assert c2.volume.speakers_db == -40.0                         # speakers always start at the startup volume


async def test_mpd_poll_updates_now_and_throttled_broadcast(ctrl):
    ctrl.mpd.playing = True
    await ctrl._on_mpd(await ctrl.mpd.poll())
    assert ctrl.snapshot()["now"]["title"] == "Mock Track One" and ctrl.now["playing"]
    await settle()
    states = [m for m in ctrl.client.ws.sent if m["type"] == "state"]
    assert states and states[-1]["data"]["now"]["playing"] is True


async def test_display_wake_command_restarts_the_dim_timer(ctrl):
    """The shell sends display.wake on every touch/scroll/key (throttled); a screen that is on must not dim 2 min after the start."""
    clock = ctrl.test_clock
    await ctrl.poll_camilla()
    clock.t += 90
    await ctrl.handle_cmd(None, "display.wake", {})
    clock.t += 90
    await ctrl.tick()
    assert ctrl.snapshot()["display"]["power"] == "on"
    clock.t += 40
    await ctrl.tick()
    assert ctrl.snapshot()["display"]["power"] == "dim"
    await ctrl.handle_cmd(None, "display.wake", {})
    assert ctrl.snapshot()["display"]["power"] == "on" and await events(ctrl, "undim")


async def test_no_toast_method_or_event_is_left(ctrl):
    assert not hasattr(ctrl, "toast")
    ctrl.notice("X")
    assert (await events(ctrl, "notice"))[-1]["data"] == {"text": "X"}
    assert await events(ctrl, "toast") == []


async def test_notice_with_a_variable_part_sends_the_template_for_the_shell_to_translate(ctrl):
    ctrl.notice("SPOTIFY IS PLAYING ON KITCHEN", "SPOTIFY IS PLAYING ON {device}", device="KITCHEN")
    assert (await events(ctrl, "notice"))[-1]["data"] == {"text": "SPOTIFY IS PLAYING ON KITCHEN", "key": "SPOTIFY IS PLAYING ON {device}", "params": {"device": "KITCHEN"}}


# ---- sleep timer (sleep.set)
async def test_sleep_timer_set_cancel_and_snapshot(ctrl):
    assert ctrl.snapshot()["sleep"] == {"minutes": 0, "remaining_s": 0}
    assert await ctrl.handle_cmd(None, "sleep.set", {"minutes": 30}) == {"minutes": 30}
    assert ctrl.snapshot()["sleep"] == {"minutes": 30, "remaining_s": 1800}
    ctrl.test_clock.t += 600
    assert ctrl.snapshot()["sleep"] == {"minutes": 30, "remaining_s": 1200}      # the shell reload reads this: the timer lives in the backend
    await ctrl.handle_cmd(None, "sleep.set", {"minutes": 0})
    assert ctrl.snapshot()["sleep"] == {"minutes": 0, "remaining_s": 0}
    with pytest.raises(Exception):
        await ctrl.handle_cmd(None, "sleep.set", {"minutes": -5})


async def test_sleep_timer_pauses_playback_when_it_runs_out(ctrl):
    calls = []

    async def fake(action):
        calls.append(action)
    ctrl.transport = fake
    ctrl.now["playing"] = True
    await ctrl.handle_cmd(None, "sleep.set", {"minutes": 15})
    ctrl.test_clock.t += 14 * 60
    await ctrl.tick()
    assert calls == [] and ctrl.snapshot()["sleep"]["minutes"] == 15
    ctrl.test_clock.t += 61
    await ctrl.tick()
    assert calls == ["pause"] and ctrl.snapshot()["sleep"] == {"minutes": 0, "remaining_s": 0}
    assert any(m["data"]["text"] == "SLEEP TIMER: STOPPED" for m in await events(ctrl, "notice"))
    await ctrl.tick()
    assert calls == ["pause"]                                    # fires once


async def test_sleep_timer_cancelled_does_not_pause_and_idle_source_is_left_alone(ctrl):
    calls = []

    async def fake(action):
        calls.append(action)
    ctrl.transport = fake
    ctrl.now["playing"] = True
    await ctrl.handle_cmd(None, "sleep.set", {"minutes": 15})
    await ctrl.handle_cmd(None, "sleep.set", {"minutes": 0})
    ctrl.test_clock.t += 3600
    await ctrl.tick()
    assert calls == []
    ctrl.now["playing"] = False
    await ctrl.handle_cmd(None, "sleep.set", {"minutes": 15})
    ctrl.test_clock.t += 1000
    await ctrl.tick()
    assert calls == []                                           # nothing playing: nothing to pause


async def test_sleep_timer_mutes_a_usb_input(ctrl):
    ctrl.now["source"] = "usb"
    await ctrl.handle_cmd(None, "sleep.set", {"minutes": 15})
    ctrl.test_clock.t += 901
    await ctrl.tick()
    assert ctrl.volume.muted and ctrl.camilla.main_mute


async def test_stop_is_bounded_when_a_step_hangs(ctrl):
    """The 2026-12-14 restart took 32 s to stop: one stuck close must cost at most STOP_STEP_S, and the later steps still run."""
    ctrl.STOP_STEP_S = 0.05
    closed = []

    async def hang():
        await asyncio.sleep(30)

    async def spotify_close():
        closed.append("spotify")
    ctrl.mpd.close = hang
    ctrl.camilla.close = hang
    ctrl.spotify = type("S", (), {"close": staticmethod(spotify_close)})()
    t0 = time.monotonic()
    await ctrl.stop()
    assert time.monotonic() - t0 < 2 and closed == ["spotify"]


async def test_display_standby_command(ctrl):
    """UX2-44: the knob's long push with encoder navigation off enters soft standby at once."""
    await ctrl.handle_cmd(None, "display.standby", {})
    snap = ctrl.snapshot()
    assert snap["standby"] and snap["display"]["power"] == "off"
    await ctrl.handle_cmd(None, "display.wake", {})                 # any input leaves it again
    assert not ctrl.snapshot()["standby"]


async def test_long_push_with_encoder_nav_off_is_only_the_event(ctrl):
    """UX2-44: a grabbed long push with display.encoder_nav off reaches the shell (it sends display.standby) and does not also go home."""
    ctrl.client.grab = True
    ctrl.cfg["display"]["encoder_nav"] = False
    await ctrl.on_input("long", None)
    assert await events(ctrl, "encoder_long") and not await events(ctrl, "home")
    ctrl.cfg["display"]["encoder_nav"] = True                       # on: as before, the long push also goes home
    await ctrl.on_input("long", None)
    assert await events(ctrl, "home")
