import json

import pytest

from amber import paths, settings


def leaves(tree, schema_keys, prefix=""):
    for k, v in tree.items():
        if k.startswith("_"):
            continue
        dotted = prefix + k
        if dotted in schema_keys or not isinstance(v, dict):
            yield dotted, v
        else:
            yield from leaves(v, schema_keys, dotted + ".")


def test_defaults_and_schema_agree(env):
    schema = settings.load_schema()
    assert schema["schema_version"] == 3
    keys = schema["keys"]
    found = dict(leaves(settings.load_defaults(), keys))
    assert set(found) == set(keys), "every setting needs both a default and a schema entry"
    assert settings.validate(settings.load_defaults()) == []


def test_schema_flags(env):
    keys = settings.load_schema()["keys"]
    for k, spec in keys.items():
        assert spec["apply"] in ("live", "restart", "reboot", "install"), k
        assert isinstance(spec["ui"], bool), k
        if spec["ui"]:
            assert "label" in spec, f"{k} is shown in the UI and needs a label"
        if spec["type"] == "enum":
            assert spec["values"], k
    assert all(not s["ui"] for k, s in keys.items() if k.startswith(("hardware.", "services.")))
    assert keys["display.glow"]["apply"] == "live"
    assert keys["audio.sample_rate"]["apply"] == "install"
    assert keys["hardware.dac_present"]["ui"] is False
    d = settings.load_defaults()["hardware"]
    assert d["dac_present"] is False and d["dac_overlay"] == "hifiberry-dac8x"
    assert "_comment" in d and "dac_device" not in d and "channel_map" not in d      # replaced by devices + outputs (schema 3)
    defaults = settings.load_defaults()
    assert list(defaults["devices"]) == ["alsa:sndrpihifiberry"] and defaults["devices"]["alsa:sndrpihifiberry"]["role"] == "primary"
    assert {n: defaults["outputs"][n]["channels"] for n in ("mains", "vu", "sub", "headphones")} == {
        "mains": [0, 1], "vu": [2, 3], "sub": [4, 5], "headphones": [6, 7]}
    assert (d["gpio"]["encoder_a"], d["gpio"]["encoder_b"], d["gpio"]["encoder_push"], d["gpio"]["headphone_detect"]) == (5, 6, 17, 16)
    assert d["gpio"]["vu_backlight"] == 12 and d["vu_backlight_present"] is False


def test_effective_merges_overrides(env):
    assert settings.get("display.glow") == "medium"
    assert settings.set_value("display.glow", "high") == "live"
    assert settings.get("display.glow") == "high"
    assert settings.effective()["display"]["scanlines"] == "low"      # untouched sibling survives
    assert settings.load_user() == {"display": {"glow": "high"}}
    doc = json.loads(paths.SETTINGS.read_text())
    assert doc == {"schema_version": 3, "values": {"display": {"glow": "high"}}}


def test_set_back_to_default_drops_override(env):
    settings.set_value("display.glow", "high")
    settings.set_value("display.glow", "medium")
    assert settings.load_user() == {}


def test_apply_levels_returned(env):
    assert settings.set_value("audio.sample_rate", 96000) == "install"
    assert settings.set_value("hardware.gpio.encoder_a", 5, origin="cli") == "reboot"


def test_ui_origin_refuses_non_ui_keys(env):
    with pytest.raises(settings.SettingsError):
        settings.set_value("hardware.dac_present", True)
    assert settings.set_value("hardware.dac_present", True, origin="cli") == "restart"
    assert settings.get("hardware.dac_present") is True


@pytest.mark.parametrize("key,value", [
    ("display.glow", "ultra"), ("display.brightness", 500), ("display.brightness", 50.5),
    ("sub.invert", 1), ("sub.crossover_hz", "80"), ("sub.crossover_hz", float("nan")),
    ("audio.sample_rate", 12345), ("audio.sample_rate", True), ("dsp.preset", 3),
    ("dsp.bands", [{"freq": 100, "gain_db": 0, "q": 1}]),
    ("dsp.bands", [{"freq": 100, "gain_db": 30, "q": 1}] * 5),
    ("no.such.key", 1),
])
def test_rejects_bad_values(env, key, value):
    with pytest.raises(settings.SettingsError):
        settings.set_value(key, value)
    assert not paths.SETTINGS.exists()


def test_validate_nested(env):
    assert settings.validate({"display": {"glow": "low"}, "hardware": {"gpio": {"encoder_a": 5}, "_comment": "x"}}) == []
    errors = settings.validate({"display": {"glow": "x", "nope": 1}, "bogus": {"a": 1}})
    assert len(errors) == 3


@pytest.mark.parametrize("pin", [0, 1, 2, 3, 18, 22, 27])
def test_gpio_reserved_pins_refused(env, pin):
    with pytest.raises(settings.SettingsError, match="reserved"):
        settings.set_value("hardware.gpio.encoder_a", pin, origin="cli")
    assert settings.validate({"hardware": {"gpio": {"headphone_detect": pin}}})
    assert not paths.SETTINGS.exists()


@pytest.mark.parametrize("pin", [4, 7, 8, 11, 13])
def test_gpio_free_pins_accepted(env, pin):
    assert settings.validate({"hardware": {"gpio": {"encoder_a": pin}}}) == []


def test_gpio_duplicates_refused(env):
    with pytest.raises(settings.SettingsError, match="GPIO 6 is already used by hardware.gpio.encoder_a"):
        settings.set_value("hardware.gpio.encoder_a", 6, origin="cli")
    assert settings.validate({"hardware": {"gpio": {"encoder_a": 16}}}) == [
        "hardware.gpio.headphone_detect: GPIO 16 is already used by hardware.gpio.encoder_a"]
    assert settings.set_value("hardware.gpio.encoder_a", 7, origin="cli") == "reboot"      # a free pin is fine


def test_gpio_backlight_needs_hardware_pwm(env):
    assert settings.set_value("hardware.gpio.vu_backlight", 13, origin="cli") == "reboot"
    with pytest.raises(settings.SettingsError, match="no hardware PWM"):
        settings.set_value("hardware.gpio.vu_backlight", 4, origin="cli")
    with pytest.raises(settings.SettingsError, match="reserved"):
        settings.set_value("hardware.gpio.vu_backlight", 18, origin="cli")


def test_get_unknown(env):
    with pytest.raises(settings.SettingsError):
        settings.get("nope.nope")


def test_missing_required(env, monkeypatch, tmp_path):
    schema = {"schema_version": 1, "keys": {
        "a.name": {"type": "string", "ui": False, "apply": "restart", "required": True, "prompt": "Name?"},
        "a.kind": {"type": "enum", "values": ["x", "y"], "ui": False, "apply": "restart", "required": True, "default": "x"},
        "a.opt": {"type": "int", "ui": False, "apply": "live"}}}
    (tmp_path / "schema.json").write_text(json.dumps(schema))
    (tmp_path / "defaults.json").write_text(json.dumps({"a": {"opt": 1}}))
    monkeypatch.setattr(paths, "SCHEMA", tmp_path / "schema.json")
    monkeypatch.setattr(paths, "DEFAULTS", tmp_path / "defaults.json")
    missing = settings.missing_required()
    assert [m["key"] for m in missing] == ["a.name", "a.kind"]
    assert missing[0]["prompt"] == "Name?" and missing[1]["choices"] == ["x", "y"] and missing[1]["default"] == "x"
    settings.set_value("a.name", "amber", origin="cli")
    assert [m["key"] for m in settings.missing_required()] == ["a.kind"]


def test_settings_json_keeps_bak_and_falls_back_to_it_when_corrupt(env, caplog):
    settings.set_value("display.glow", "high")
    bak = paths.SETTINGS.with_name("settings.json.bak")
    assert json.loads(bak.read_text()) == json.loads(paths.SETTINGS.read_text())
    paths.SETTINGS.write_text('{"schema_version": 1, "values": {"display": {"glow"')     # torn write
    assert settings.effective()["display"]["glow"] == "high"
    assert "corrupt" in caplog.text
    settings.set_value("display.scanlines", "off")                                       # next write repairs it
    assert json.loads(paths.SETTINGS.read_text())["values"]["display"] == {"glow": "high", "scanlines": "off"}


def test_corrupt_settings_without_bak_still_raises(env):
    paths.SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    paths.SETTINGS.write_text("{nope")
    with pytest.raises(ValueError):
        settings.effective()


def test_string_setting_length_rules(env):
    from amber import settings
    with pytest.raises(settings.SettingsError):
        settings.set_value("bluetooth.device_name", "")
    with pytest.raises(settings.SettingsError):
        settings.set_value("bluetooth.device_name", "   ")
    with pytest.raises(settings.SettingsError):
        settings.set_value("bluetooth.device_name", "x" * 33)
    assert settings.set_value("bluetooth.device_name", "Living room") == "live"


def test_string_values_and_pattern_rules(env):
    spec = {"type": "string", "pattern": "[a-z]+", "values": ["abc", "x"]}
    assert settings._check_value("k", spec, "abc") is None
    assert settings._check_value("k", spec, "abc1")
    assert settings._check_value("k", {"type": "string", "values": ["x"]}, "y")


def test_encoder_nav_defaults_on_and_persists(env):
    """UX2-44: display.encoder_nav is a live UI bool, on by default, and an off value survives a reload from settings.json."""
    spec = settings.load_schema()["keys"]["display.encoder_nav"]
    assert spec["type"] == "bool" and spec["ui"] is True and spec["apply"] == "live" and spec["label"]
    assert settings.get("display.encoder_nav") is True
    assert settings.set_value("display.encoder_nav", False) == "live"
    assert json.loads(paths.SETTINGS.read_text())["values"] == {"display": {"encoder_nav": False}}
    assert settings.get("display.encoder_nav") is False and settings.effective()["display"]["encoder_nav"] is False
    with pytest.raises(settings.SettingsError):
        settings.set_value("display.encoder_nav", "maybe")
    settings.set_value("display.encoder_nav", True)
    assert settings.load_user() == {}
