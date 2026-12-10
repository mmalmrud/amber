"""The output-routing refactor must not change what CamillaDSP is told for today's settings.

tests/fixtures/render_baseline.json holds the render() output of the code BEFORE the refactor (commit f79d9b2) for the
defaults, the Pi's HDMI test-output settings and a few busier settings, in all three output modes and with the static
headphones variant. The new code must reproduce every one exactly (dict equality: same filters, mixers, pipeline order,
`devices:` section), and the YAML text of the active file must be identical too."""
import json
from pathlib import Path

import pytest
import yaml

from amber import camilla_gen as g
from amber import paths, settings

BASELINE = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "render_baseline.json").read_text())
LEGACY_MAP = "custom_map"


def _cfg(env, overrides):
    cfg = settings.deep_merge(settings.load_defaults(), overrides)
    return cfg


def _migrated(env, monkeypatch, overrides):
    """Overrides written as a schema-2 settings.json (legacy hardware.channel_map included), migrated to v3."""
    monkeypatch.setattr(paths, "MIGRATIONS_DIR", paths.ROOT / "config" / "migrations")
    paths.SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    paths.SETTINGS.write_text(json.dumps({"schema_version": 2, "values": overrides}))
    settings.migrate()
    return settings.effective()


@pytest.mark.parametrize("scenario", sorted(BASELINE))
def test_render_matches_pre_refactor_output(env, monkeypatch, scenario):
    entry = BASELINE[scenario]
    overrides = entry["overrides"]
    cfg = _migrated(env, monkeypatch, overrides) if scenario == LEGACY_MAP else _cfg(env, overrides)
    for mode in g.MODES:
        assert g.render(cfg, mode) == entry[mode], f"{scenario}/{mode}"
    assert g.render(cfg, "sub_stereo", headphones=True) == entry["sub_stereo_hp"]
    assert g.render(cfg, "sub_mono", headphones=True) == entry["sub_mono_hp"]


@pytest.mark.parametrize("scenario", ["defaults", "pi_test_output"])
def test_yaml_text_identical(env, scenario):
    """Key order too: the YAML (what actually reaches CamillaDSP) is the same text as before."""
    entry = BASELINE[scenario]
    cfg = _cfg(env, entry["overrides"])
    for mode in g.MODES:
        old = yaml.safe_dump(entry[mode], sort_keys=False, default_flow_style=False)
        assert yaml.safe_dump(g.render(cfg, mode), sort_keys=False, default_flow_style=False) == old


def test_pi_settings_keep_devices_section_stable(env):
    """With the flag off, per-output changes never touch `devices:` (the in-place apply strategy)."""
    base = BASELINE["pi_test_output"]["sub_off"]["devices"]
    cfg = _cfg(env, BASELINE["pi_test_output"]["overrides"])
    cfg["outputs"]["mains"].update(trim_db=-3.0, delay_ms=4.0, mute=True)
    cfg["outputs"]["sub"].update(trim_db=2.0)
    cfg["outputs"]["extra"] = {"extra1": {"device": "usb:08bb:2902@usb1/1-2", "channels": [0, 1], "trim_db": 0.0, "delay_ms": 0.0, "mute": False}}
    for mode in g.MODES:
        assert g.render(cfg, mode)["devices"] == base                          # mapped, but no card connected: nothing rendered
        assert g.render(cfg, mode, active=set())["devices"] == base
