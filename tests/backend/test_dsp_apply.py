"""DSP apply strategy (in-place set_config, no-op skipping, ducking, restart path), clip state and user presets."""
import asyncio
import copy
import json

import pytest
import pytest_asyncio

from amber import camilla_gen, paths, settings
from amber.backend.camilla import AUX1, MockCamilla
from amber.backend.controller import Client, CommandError, Controller
from amber.backend.mpd import MockMpd

pytestmark = pytest.mark.asyncio


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class LogCamilla(MockCamilla):
    """Records config sends and mute changes in one ordered log."""

    def __init__(self):
        super().__init__()
        self.log = []

    async def set_config(self, cfg):
        self.log.append("config")
        return await super().set_config(cfg)

    async def set_main_mute(self, on):
        self.log.append(("mute", on))
        await super().set_main_mute(on)

    async def set_main_volume(self, db):
        self.log.append(("vol", db))
        await super().set_main_volume(db)


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send_str(self, text):
        self.sent.append(json.loads(text))


@pytest_asyncio.fixture
async def ctrl(env):
    clock = Clock()
    c = Controller(LogCamilla(), MockMpd(), clock=clock, ramp_s=0, throttle_s=0, dsp_min_interval_s=0,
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


async def with_eq(c):
    """Some EQ in the pipeline (bypass on a flat EQ renders the identical config and is a no-op)."""
    await c.handle_cmd(None, "dsp.preset", {"name": "loudness"})
    await settle()
    c.camilla.log.clear()


async def setv(c, key, value):
    await c.handle_cmd(None, "settings.set", {"key": key, "value": value})
    await settle()


# ------------------------------------------------------------------ apply strategy

async def test_eq_drag_is_in_place_and_skips_noops(ctrl):
    cam = ctrl.camilla
    n = cam.configs_set
    devices = copy.deepcopy(cam.config["devices"])
    bands = lambda g: [{**b, "gain_db": g if i == 2 else 0.0} for i, b in enumerate(ctrl.cfg["dsp"]["bands"])]
    for g in (1.0, 2.0, 3.0):
        await setv(ctrl, "dsp.bands", bands(g))
    assert cam.configs_set == n + 3
    assert cam.config["devices"] == devices                       # nothing under devices: changed -> no device reopen
    await setv(ctrl, "dsp.bands", bands(3.0))                     # same value again
    await setv(ctrl, "dsp.bass_db", 0.0)
    assert cam.configs_set == n + 3 and ctrl.dsp_stats["skipped"] >= 1
    assert ctrl.dsp_stats["restarts"] == 0 and ctrl.dsp_stats["last_ms"] is not None


async def test_drag_does_not_touch_faders_or_mute(ctrl):
    await setv(ctrl, "dsp.bass_db", 2.0)
    await setv(ctrl, "dsp.balance_db", -1.0)
    assert ctrl.camilla.log == ["config", "config"]               # in place: no mute, no volume re-assert


async def test_burst_coalesces_and_sends_the_final_value(env):
    c = Controller(LogCamilla(), MockMpd(), ramp_s=0, throttle_s=0, dsp_min_interval_s=0.05, state_delay_s=0.01, version="t")
    await c.apply_dsp(force=True)
    n = c.camilla.configs_set
    for i in range(1, 21):
        await c.handle_cmd(None, "settings.set", {"key": "dsp.bass_db", "value": i * 0.5})
    await asyncio.sleep(0.2)
    assert n < c.camilla.configs_set < n + 20                     # coalesced
    assert c.camilla.config["filters"]["bass"]["parameters"]["gain"] == 10.0
    await c.writer.flush()


async def test_bypass_while_playing_ducks_with_the_mute_flag_only(ctrl):
    await with_eq(ctrl)
    ctrl._audio_until = ctrl.clock() + 5
    vol = ctrl.volume.db
    await ctrl.handle_cmd(None, "dsp.bypass", {"on": True})
    await settle()
    assert ctrl.camilla.log == [("mute", True), "config", ("mute", False)]
    assert ctrl.volume.db == vol and ctrl.dsp_stats["ducks"] == 1


async def test_no_duck_when_silent_muted_or_standby(ctrl):
    await with_eq(ctrl)
    await ctrl.handle_cmd(None, "dsp.bypass", {"on": True})       # nothing playing
    await settle()
    assert ctrl.camilla.log == ["config"]
    ctrl.camilla.log.clear()
    ctrl._audio_until = ctrl.clock() + 5
    ctrl.volume.set_muted(True)                                   # user mute: already silent
    await ctrl.handle_cmd(None, "dsp.bypass", {"on": False})
    await settle()
    assert ctrl.camilla.log == ["config"]


async def test_preset_and_output_mode_duck_but_a_band_drag_does_not(ctrl):
    ctrl._audio_until = ctrl.clock() + 5
    await ctrl.handle_cmd(None, "dsp.preset", {"name": "loudness"})
    await settle()
    assert ctrl.camilla.log == [("mute", True), "config", ("mute", False)]
    ctrl.camilla.log.clear()
    await setv(ctrl, "output.mode", "sub_stereo")
    assert ctrl.camilla.log == [("mute", True), "config", ("mute", False)]
    ctrl.camilla.log.clear()
    await setv(ctrl, "dsp.treble_db", 2.0)
    assert ctrl.camilla.log == ["config"]


async def test_unmute_after_duck_follows_the_current_user_mute(ctrl):
    await with_eq(ctrl)
    ctrl._audio_until = ctrl.clock() + 5
    orig = ctrl.camilla.set_config

    async def cfg_and_user_mutes(cfg):
        ctrl.volume.set_muted(True)                               # the user mutes while the rebuild happens
        return await orig(cfg)

    ctrl.camilla.set_config = cfg_and_user_mutes
    await ctrl.handle_cmd(None, "dsp.bypass", {"on": True})
    await settle()
    assert ctrl.camilla.main_mute is True


async def test_device_change_takes_the_restart_path_muted_then_levels_asserted(ctrl):
    await setv(ctrl, "audio.output_bits", 16)
    log = ctrl.camilla.log
    assert log[0] == ("mute", True) and log[1] == "config"
    assert ("vol", ctrl.volume.db) in log[2:] and log[-1] == ("mute", False)
    assert ctrl.dsp_stats["restarts"] == 1
    assert ctrl.camilla.faders[AUX1]["mute"] is False


async def test_rejected_config_unducks(ctrl):
    await with_eq(ctrl)
    ctrl._audio_until = ctrl.clock() + 5
    ctrl.camilla.reject_configs = True
    await ctrl.handle_cmd(None, "dsp.bypass", {"on": True})
    await settle()
    assert ctrl.camilla.log[-1] == ("mute", False)


async def test_force_resends_identical_config(ctrl):
    n = ctrl.camilla.configs_set
    await ctrl.apply_dsp(force=True)
    assert ctrl.camilla.configs_set == n + 1


# ------------------------------------------------------------------ clip state

async def test_clip_count_last_time_and_reset(ctrl):
    ctrl.wall = lambda: 1_700_000_000.0
    await ctrl.poll_camilla()
    assert ctrl.snapshot()["dsp"]["clip"] == {"count": 0, "last_at": None}
    ctrl.camilla.clipped += 3
    await ctrl.poll_camilla()
    ctrl.camilla.clipped += 2
    ctrl.wall = lambda: 1_700_000_050.0
    await ctrl.poll_camilla()
    assert ctrl.snapshot()["dsp"]["clip"] == {"count": 5, "last_at": 1_700_000_050.0}
    await ctrl.handle_cmd(None, "dsp.clip_reset", {})
    assert ctrl.snapshot()["dsp"]["clip"] == {"count": 0, "last_at": None}
    assert ctrl.snapshot()["dsp"]["clipped"] is False and ctrl.camilla.clip_resets == 1
    ctrl.camilla.clipped += 1
    await ctrl.poll_camilla()
    assert ctrl.snapshot()["dsp"]["clip"]["count"] == 1


async def test_clip_counter_restart_counts_from_zero(ctrl):
    await ctrl.poll_camilla()
    ctrl.camilla.clipped = 10
    await ctrl.poll_camilla()
    ctrl.camilla.clipped = 4                                      # CamillaDSP restarted: its counter went back
    await ctrl.poll_camilla()
    assert ctrl.snapshot()["dsp"]["clip"]["count"] == 14


# ------------------------------------------------------------------ headroom

@pytest.mark.parametrize("bass,treble,bands", [
    (6.0, 0.0, [0, 0, 0, 0, 0]), (0.0, 6.0, [0, 0, 0, 0, 0]), (6.0, 6.0, [0, 3, 0, 0, 0]),
    (4.0, -3.0, [2, 2, 0, 3, 5]), (-4.0, 0.0, [6, 0, 0, 0, 0]), (10.0, 10.0, [12, 12, 12, 12, 12]),
])
async def test_headroom_covers_boosts_and_shelves(bass, treble, bands):
    cfg = settings.effective()
    cfg["dsp"].update(bass_db=bass, treble_db=treble)
    for b, g in zip(cfg["dsp"]["bands"], bands):
        b["gain_db"] = float(g)
    hr = camilla_gen.headroom_db(cfg)
    freqs = [20 * 1000 ** (i / 599) for i in range(600)]
    flat_with_preamp = camilla_gen.response_db(cfg, freqs)["L"]
    assert max(flat_with_preamp) <= 1e-6 and hr >= 0     # the preamp always absorbs the worst-case boost
    assert max(flat_with_preamp) >= -0.15                # ...and does not waste more than the 0.1 dB rounding (+ grid)


# ------------------------------------------------------------------ presets

async def test_save_preset_captures_bands_bass_treble_only(ctrl):
    await setv(ctrl, "dsp.bass_db", 2.5)
    await setv(ctrl, "dsp.treble_db", -1.0)
    await setv(ctrl, "dsp.balance_db", 3.0)
    await setv(ctrl, "sub.level_db", -4.0)
    bands = [{**b, "gain_db": g} for b, g in zip(ctrl.cfg["dsp"]["bands"], (1, 0, -2, 0, 0.5))]
    await setv(ctrl, "dsp.bands", bands)
    r = await ctrl.handle_cmd(None, "dsp.preset_save", {"name": "  my  room "})
    assert r == {"name": "MY ROOM", "replaced": False}
    p = ctrl.cfg["dsp"]["presets"]["MY ROOM"]
    assert set(p) == {"bands", "bass_db", "treble_db"} and p["bass_db"] == 2.5 and p["bands"][2]["gain_db"] == -2
    assert ctrl.snapshot()["dsp"]["preset"] == "MY ROOM" and ctrl.snapshot()["dsp"]["user_presets"] == ["MY ROOM"]
    await ctrl.flush_settings()
    on_disk = json.loads(paths.SETTINGS.read_text())["values"]["dsp"]
    assert list(on_disk["presets"]) == ["MY ROOM"]                # built-ins stay in defaults.json, not copied to settings.json
    # applying it later restores bands and shelves but leaves balance and the sub block alone
    await setv(ctrl, "dsp.bass_db", 0.0)
    await ctrl.handle_cmd(None, "dsp.preset", {"name": "flat"})
    await ctrl.handle_cmd(None, "dsp.preset", {"name": "MY ROOM"})
    assert ctrl.cfg["dsp"]["bass_db"] == 2.5 and ctrl.cfg["dsp"]["balance_db"] == 3.0 and ctrl.cfg["sub"]["level_db"] == -4.0
    msgs = [m for m in ctrl.client.ws.sent if m["type"] == "settings"]
    assert "MY ROOM" in msgs[-1]["data"]["values"]["dsp"]["presets"]


async def test_save_overwrites_own_preset_but_not_builtin(ctrl):
    await ctrl.handle_cmd(None, "dsp.preset_save", {"name": "A"})
    await setv(ctrl, "dsp.bass_db", 5.0)
    r = await ctrl.handle_cmd(None, "dsp.preset_save", {"name": "a"})
    assert r["replaced"] is True and ctrl.cfg["dsp"]["presets"]["A"]["bass_db"] == 5.0
    for name in ("warm", "WARM", "Flat"):
        with pytest.raises(CommandError, match="built-in"):
            await ctrl.handle_cmd(None, "dsp.preset_save", {"name": name})
    assert ctrl.cfg["dsp"]["presets"]["warm"]["bass_db"] == 3


async def test_save_refuses_the_swedish_names_of_the_builtins(ctrl):
    for name in ("LJUS", "ljus", "VARM", "Varm"):
        with pytest.raises(CommandError, match="built-in"):
            await ctrl.handle_cmd(None, "dsp.preset_save", {"name": name})


@pytest.mark.parametrize("bad", ["", "   ", "X" * 17, "BAD/NAME", "ÅNGSTRÖM", "tab\tname", "-DASH", "A\nB", 5, None])
async def test_save_rejects_bad_names_all_or_nothing(ctrl, bad):
    before = copy.deepcopy(ctrl._user)
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "dsp.preset_save", {"name": bad})
    assert ctrl._user == before


async def test_save_name_charset_and_limits(ctrl):
    assert (await ctrl.handle_cmd(None, "dsp.preset_save", {"name": "x" * 16}))["name"] == "X" * 16
    assert (await ctrl.handle_cmd(None, "dsp.preset_save", {"name": "Jazz 2.0+ - night_1"[:16]}))["name"] == "JAZZ 2.0+ - NIGH"


async def test_preset_count_cap(ctrl):
    for i in range(20):
        await ctrl.handle_cmd(None, "dsp.preset_save", {"name": f"P{i}"})
    with pytest.raises(CommandError, match="at most"):
        await ctrl.handle_cmd(None, "dsp.preset_save", {"name": "ONE MORE"})
    await ctrl.handle_cmd(None, "dsp.preset_save", {"name": "P3"})   # replacing is still fine


async def test_delete_preset(ctrl):
    await ctrl.handle_cmd(None, "dsp.preset_save", {"name": "TEMP"})
    await ctrl.handle_cmd(None, "dsp.preset_save", {"name": "KEEP"})
    assert await ctrl.handle_cmd(None, "dsp.preset_delete", {"name": "temp"}) == {"name": "TEMP"}
    assert ctrl.snapshot()["dsp"]["user_presets"] == ["KEEP"] and ctrl.snapshot()["dsp"]["preset"] == "KEEP"
    await ctrl.handle_cmd(None, "dsp.preset_delete", {"name": "KEEP"})
    assert ctrl.snapshot()["dsp"]["user_presets"] == [] and ctrl.snapshot()["dsp"]["preset"] == "custom"
    for name in ("warm", "FLAT"):
        with pytest.raises(CommandError, match="built-in"):
            await ctrl.handle_cmd(None, "dsp.preset_delete", {"name": name})
    with pytest.raises(CommandError, match="unknown"):
        await ctrl.handle_cmd(None, "dsp.preset_delete", {"name": "NOPE"})
    assert "warm" in ctrl.cfg["dsp"]["presets"]
    await ctrl.flush_settings()
    on_disk = json.loads(paths.SETTINGS.read_text())["values"]
    settings.validate(on_disk)
    assert "presets" not in on_disk.get("dsp", {})                   # the last saved preset is gone: no empty override left behind


async def test_preset_changes_do_not_resend_unchanged_dsp(ctrl):
    n = ctrl.camilla.configs_set
    await ctrl.handle_cmd(None, "dsp.preset_save", {"name": "SAME AS NOW"})
    await settle()
    assert ctrl.camilla.configs_set == n                          # saving changes no audio


async def test_presets_setting_is_not_ui_writable(ctrl):
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "settings.set", {"key": "dsp.presets", "value": {}})


# ------------------------------------------------------------------ sample rate: stored, never half-applied

async def test_sample_rate_is_stored_but_not_applied_to_camilladsp_alone(ctrl):
    n = ctrl.camilla.configs_set
    assert await ctrl.handle_cmd(None, "settings.set", {"key": "audio.sample_rate", "value": 96000}) == "install"
    await settle()
    assert ctrl.cfg["audio"]["sample_rate"] == 96000                    # remembered for install.sh
    assert ctrl.camilla.configs_set == n                                # but no config reload, no bridge restart


async def test_chain_keeps_the_installed_rate_until_install_sh_runs(env):
    c = Controller(LogCamilla(), MockMpd(), clock=Clock(), ramp_s=0, throttle_s=0, dsp_min_interval_s=0, version="test",
                   chain_rate=lambda: 44100)
    await c.handle_cmd(None, "settings.set", {"key": "audio.sample_rate", "value": 48000})
    await c.apply_dsp(force=True)
    assert c.camilla.config["devices"]["samplerate"] == 44100            # rendered for what PipeWire runs
    assert c.snapshot()["audio"]["rate_pending"] == {"requested": 48000, "running": 44100}
    await c.handle_cmd(None, "settings.set", {"key": "audio.sample_rate", "value": 44100})
    assert c.snapshot()["audio"]["rate_pending"] is None


async def test_bridges_are_released_before_the_main_reopens_the_legs(ctrl):
    order = []

    class Bridges:
        async def release_changed(self, plans):
            order.append("release")
            return []

        async def sync(self, *a, **k):
            order.append("sync")

        async def stop_all(self):
            order.append("stop_all")

    ctrl.bridges = Bridges()
    orig = ctrl.camilla.set_config

    async def set_config(cfg):
        order.append("set_config")
        return await orig(cfg)
    ctrl.camilla.set_config = set_config
    await setv(ctrl, "audio.output_bits", 16)                            # device level: the legs are reopened
    assert order.index("release") < order.index("set_config") < order.index("sync")


async def test_a_failed_playback_open_is_retried_with_the_bridges_stopped(ctrl):
    calls = []

    class Bridges:
        async def release_changed(self, plans):
            return []

        async def sync(self, *a, **k):
            calls.append("sync")

        async def stop_all(self):
            calls.append("stop_all")

    ctrl.bridges = Bridges()
    ctrl.camilla.playback_errors = ["PlaybackError: snd_pcm_hw_params_set_rate Invalid argument (22)"]
    n = ctrl.camilla.configs_set
    await setv(ctrl, "audio.output_bits", 16)
    assert ctrl.camilla.configs_set == n + 2 and "stop_all" in calls    # sent twice


async def test_rate_there_and_back_again_sends_nothing_and_leaves_no_pending_note(env):
    c = Controller(LogCamilla(), MockMpd(), clock=Clock(), ramp_s=0, throttle_s=0, dsp_min_interval_s=0, version="test", chain_rate=lambda: 44100)
    await c.apply_dsp(force=True)
    n = c.camilla.configs_set
    for v in (48000, 96000, 44100):
        await c.handle_cmd(None, "settings.set", {"key": "audio.sample_rate", "value": v})
    await settle()
    assert c.camilla.configs_set == n and c.snapshot()["audio"]["rate_pending"] is None
