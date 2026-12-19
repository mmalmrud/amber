"""state.audio.running: the value every apply-level setting RUNS with (what the shell's apply sub-menu marks). Restart-level settings run
with what this backend started with; the sample rate is the rate the chain is installed for, re-read after an install (the installer does
not always restart the backend: a 96 kHz APPLY used to leave the backend believing 48 kHz)."""
import pytest

from amber import settings
from amber.backend.controller import Controller
from amber.backend.mpd import MockMpd
from test_dsp_apply import Clock, LogCamilla

pytestmark = pytest.mark.asyncio


def make(env, **kw):
    return Controller(LogCamilla(), MockMpd(), clock=Clock(), ramp_s=0, throttle_s=0, dsp_min_interval_s=0, version="test", **kw)


async def setv(c, key, value):
    return await c.handle_cmd(None, "settings.set", {"key": key, "value": value})


async def test_restart_level_running_value_is_what_the_backend_started_with(env):
    c = make(env)
    run = c.snapshot()["audio"]["running"]
    assert run["audio.output_bits"] == c.cfg["audio"]["output_bits"] and "audio.sample_rate" in run
    assert await setv(c, "audio.output_bits", 16) == "restart"
    assert c.snapshot()["audio"]["running"]["audio.output_bits"] == run["audio.output_bits"]      # saved, not running
    assert "pending" not in c.snapshot()["audio"] and "rate_pending" not in c.snapshot()["audio"]
    settings.write_user(c._user)
    assert make(env).snapshot()["audio"]["running"]["audio.output_bits"] == 16               # the restart applied it


async def test_running_rate_is_reread_after_an_install_without_a_backend_restart(env):
    rate = [48000]
    c = make(env, chain_rate=lambda: rate[0])
    assert c.snapshot()["audio"]["running"]["audio.sample_rate"] == 48000
    assert await setv(c, "audio.sample_rate", 96000) == "install"
    assert c.snapshot()["audio"]["running"]["audio.sample_rate"] == 48000          # not installed yet
    rate[0] = 96000                                                                  # install.sh ran and restarted CamillaDSP only
    c.updates = type("U", (), {"state": lambda self: {"status": "idle"}})()
    c._updates_changed()
    assert c.snapshot()["audio"]["running"]["audio.sample_rate"] == 96000
    assert c.chain_cfg()["audio"]["sample_rate"] == 96000


async def test_rate_is_not_reread_while_the_install_runs(env):
    rate = [48000]
    c = make(env, chain_rate=lambda: rate[0])
    rate[0] = 96000
    c.updates = type("U", (), {"state": lambda self: {"status": "applying"}})()
    c._updates_changed()
    assert c.snapshot()["audio"]["running"]["audio.sample_rate"] == 48000
