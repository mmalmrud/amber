import copy

import pytest

from amber import settings
from amber.backend.volume import VolumeModel


@pytest.fixture
def cfg(env):
    return settings.effective()


def model(cfg, **kw):
    return VolumeModel(lambda: cfg, **kw)


def test_starts_at_startup_volume_clamped(cfg):
    assert model(cfg).db == cfg["audio"]["startup_volume_db"] == -40.0
    cfg["audio"]["startup_volume_db"] = 0.0
    assert model(cfg).db == cfg["audio"]["max_volume_db"]        # clamped to the max


def test_set_clamps_to_max_and_min(cfg):
    m = model(cfg)
    assert m.set_db(10) == -6.0
    assert m.set_db(-500) == -80.0
    assert m.set_db(-30.13) == -30.25                             # quarter-dB grid


def test_steps_use_configured_size(cfg):
    m = model(cfg)
    assert m.step(3) == -37.0
    cfg["audio"]["volume_step_db"] = 0.5
    assert m.step(-4) == -39.0
    assert m.step(1000) == -6.0


def test_headphones_have_own_volume_cap_and_start_level(cfg):
    m = model(cfg, headphones_db=-30.0)
    m.set_db(-12)
    assert m.on_headphones(True) == -45.0                         # first plug-in: low start level (min of remembered, start)
    assert m.output == "headphones" and m.max_db() == -20.0
    assert m.set_db(0) == -20.0                                   # hard cap
    assert m.set_db(-25) == -25.0
    assert m.on_headphones(False) == -12.0                        # speaker volume remembered
    assert m.on_headphones(True) == -25.0                         # later plug-ins restore the remembered level
    assert m.on_headphones(True) == -25.0


def test_remembered_headphone_volume_below_start_is_kept(cfg):
    m = model(cfg, headphones_db=-60.0)
    assert m.on_headphones(True) == -60.0


def test_cap_change_reclamps(cfg):
    m = model(cfg)
    m.on_headphones(True)
    m.set_db(-25)
    cfg["headphones"]["volume_cap_db"] = -40.0
    m.reclamp()
    assert m.db == -40.0
    cfg["audio"]["max_volume_db"] = -50.0
    m.reclamp()
    assert m.speakers_db == -50.0 and m.max_db(False) == -50.0


def test_mute_flag(cfg):
    m = model(cfg)
    m.set_muted(True)
    assert m.muted
