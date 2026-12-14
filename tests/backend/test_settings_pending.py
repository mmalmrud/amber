"""state.audio.pending: every restart-level setting whose value differs from the one this backend started with; there and back clears it."""
import pytest

from amber import settings
from amber.backend.controller import Controller
from amber.backend.mpd import MockMpd
from test_dsp_apply import Clock, LogCamilla


pytestmark = pytest.mark.asyncio


def make(env):
    return Controller(LogCamilla(), MockMpd(), clock=Clock(), ramp_s=0, throttle_s=0, dsp_min_interval_s=0, version="test")


async def setv(c, key, value):
    return await c.handle_cmd(None, "settings.set", {"key": key, "value": value})


async def test_switch_and_switch_back_clears_every_restart_level_audio_setting(env):
    c = make(env)
    assert c.snapshot()["audio"]["pending"] == {}
    for key, other in (("audio.output_bits", 16), ("audio.dither", "off"), ("audio.resampler", "fast"), ("audio.limiter_enabled", False),
                       ("audio.limiter_db", -3.0), ("audio.max_volume_db", -12.0), ("audio.startup_volume_db", -50.0)):
        run = c.cfg["audio"][key.split(".")[1]]
        assert other != run, key
        assert await setv(c, key, other) == "restart"
        assert c.snapshot()["audio"]["pending"][key] == {"requested": other, "running": run}
        await setv(c, key, run)
        assert key not in c.snapshot()["audio"]["pending"], key
    assert c.snapshot()["audio"]["pending"] == {}


async def test_live_settings_are_never_pending_and_several_keys_track_independently(env):
    c = make(env)
    await setv(c, "audio.output_bits", 16)
    await setv(c, "dsp.bypass", True)
    await setv(c, "audio.limiter_db", -3.0)
    assert set(c.snapshot()["audio"]["pending"]) == {"audio.output_bits", "audio.limiter_db"}
    await setv(c, "audio.output_bits", 24)
    assert set(c.snapshot()["audio"]["pending"]) == {"audio.limiter_db"}


async def test_a_new_backend_starts_with_nothing_pending(env):
    c = make(env)
    await setv(c, "audio.output_bits", 16)
    settings.write_user(c._user)
    assert make(env).snapshot()["audio"]["pending"] == {}               # the restart applied it
