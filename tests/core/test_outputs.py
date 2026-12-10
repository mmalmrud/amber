"""Output model (schema 3): migration m0003, validation, and the generator's per-output trim/delay/mute and extra outputs."""
import copy
import json

import pytest

from amber import camilla_gen as g
from amber import paths, settings

DAC = "alsa:sndrpihifiberry"
CODEC = "usb:08bb:2902@usb1/1-2"


def out(device=DAC, channels=(0, 1), trim=0.0, delay=0.0, mute=False):
    return {"device": device, "channels": list(channels), "trim_db": trim, "delay_ms": delay, "mute": mute}


@pytest.fixture
def cfg(env):
    return settings.effective()


def with_extra(cfg, flag=True, **kw):
    c = copy.deepcopy(cfg)
    c["outputs"]["extra"] = {"extra1": out(CODEC, (0, 1), **kw)}
    c["outputs"]["extra_enabled"] = flag
    c["devices"][CODEC] = {"name": "USB Audio CODEC", "card_id": "CODEC", "channels": 2, "rates": [44100, 48000],
                           "formats": ["S16_LE"], "role": "extra", "last_seen": None}
    return c


def steps_for(conf, ch):
    names, seen = [], False
    for s in conf["pipeline"]:
        if s["type"] == "Mixer":
            seen = True
        elif seen and s["channels"] == [ch]:
            names += s["names"]
    return [n for n in names if n not in ("limiter", "dither")]


# ------------------------------------------------------------------ migration

def migrate_from(env, monkeypatch, values, version=2):
    monkeypatch.setattr(paths, "MIGRATIONS_DIR", paths.ROOT / "config" / "migrations")
    paths.SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    paths.SETTINGS.write_text(json.dumps({"schema_version": version, "values": values}))
    report = settings.migrate()
    return report, json.loads(paths.SETTINGS.read_text())


def test_schema_is_v3_and_defaults_describe_todays_layout(env):
    assert settings.load_schema()["schema_version"] == 3
    d = settings.load_defaults()
    assert list(d["devices"]) == [DAC] and d["devices"][DAC]["role"] == "primary" and d["devices"][DAC]["channels"] == 8
    for name, chans in {"mains": [0, 1], "vu": [2, 3], "sub": [4, 5], "headphones": [6, 7]}.items():
        assert d["outputs"][name] == out(DAC, chans)
    assert d["outputs"]["extra"] == {} and d["outputs"]["extra_enabled"] is True and d["outputs"]["bridge_latency_ms"] == 15.0
    assert settings.validate({k: v for k, v in d.items() if k in ("devices", "outputs")}) == []


def test_migration_of_untouched_settings_adds_nothing(env, monkeypatch):
    report, doc = migrate_from(env, monkeypatch, {"display": {"glow": "low"}, "hardware": {"dac_present": True}})
    assert "m0003_output_routing.py" in report.applied
    assert doc == {"schema_version": 3, "values": {"display": {"glow": "low"}, "hardware": {"dac_present": True}}}


def test_migration_drops_factory_values_and_keeps_test_output(env, monkeypatch):
    old = {"hardware": {"dac_device": "hw:sndrpihifiberry", "channel_map": {"mains": [0, 1], "vu": [2, 3], "sub": [4, 5], "headphones": [6, 7]},
                        "test_output": {"enabled": True}}}
    _, doc = migrate_from(env, monkeypatch, old)
    assert doc["values"] == {"hardware": {"test_output": {"enabled": True}}}


def test_migration_of_a_custom_channel_map(env, monkeypatch):
    old = {"hardware": {"dac_present": True, "channel_map": {"mains": [2, 3], "vu": [0, 1], "sub": [6, 7], "headphones": [4, 5]}}}
    _, doc = migrate_from(env, monkeypatch, old)
    v = doc["values"]
    assert v["hardware"] == {"dac_present": True} and "devices" not in v
    assert v["outputs"] == {"mains": out(DAC, (2, 3)), "vu": out(DAC, (0, 1)), "sub": out(DAC, (6, 7)), "headphones": out(DAC, (4, 5))}
    assert settings.validate(v) == []


def test_migration_of_another_dac(env, monkeypatch):
    old = {"hardware": {"dac_present": True, "dac_device": "hw:CARD=Other,DEV=0"}}
    _, doc = migrate_from(env, monkeypatch, old)
    v = doc["values"]
    assert v["devices"]["alsa:Other"]["role"] == "primary" and v["devices"][DAC]["role"] == "extra"
    assert all(v["outputs"][n]["device"] == "alsa:Other" for n in ("mains", "vu", "sub", "headphones"))
    eff = settings.effective()
    assert g.primary_device(eff)[0] == "alsa:Other"
    assert g.render(eff, "sub_off")["devices"]["playback"]["device"] == "hw:Other"
    assert g.render(eff, "sub_off")["devices"]["playback"]["channels"] == 8


def test_migration_is_idempotent(env, monkeypatch):
    old = {"hardware": {"channel_map": {"mains": [2, 3], "vu": [0, 1], "sub": [4, 5], "headphones": [6, 7]}}}
    _, doc = migrate_from(env, monkeypatch, old)
    mod = settings._load_migration(paths.ROOT / "config" / "migrations" / "m0003_output_routing.py")
    again = mod(copy.deepcopy(doc["values"]), None)
    assert again == doc["values"]


# ------------------------------------------------------------------ validation / missing devices

def test_output_validation(env):
    bad = [
        ("outputs.mains", out(channels=(0,))), ("outputs.mains", out(channels=(1, 1))), ("outputs.mains", out(device="card0")),
        ("outputs.mains", {**out(), "extra": 1}), ("outputs.mains", out(trim=20)), ("outputs.mains", out(delay=-1)),
        ("outputs.mains", {**out(), "mute": 1}), ("outputs.sub", out(channels=())), ("outputs.sub", out(channels=(1, 2, 3))),
        ("outputs.extra", {"mains": out()}), ("outputs.extra", {"Bad Name": out()}),
        ("outputs.extra", {f"e{i}": out(CODEC) for i in range(5)}),
    ]
    for key, value in bad:
        with pytest.raises(settings.SettingsError):
            settings.set_value(key, value)
    assert settings.set_value("outputs.sub", out(channels=(4,)), origin="ui") == "live"
    assert settings.set_value("outputs.extra", {"extra1": out(CODEC, (0,), trim=-3, delay=12.5)}) == "live"
    with pytest.raises(settings.SettingsError):
        settings.set_value("outputs.extra_enabled", True, origin="ui")        # CLI only


def test_device_registry_validation(env):
    good = {CODEC: {"name": "x", "card_id": "CODEC", "channels": 2, "rates": [48000], "formats": ["S16_LE"], "role": "extra", "last_seen": "2026-12-09T10:00:00Z"}}
    assert settings.validate({"devices": good}) == []
    for patch in ({"role": "main"}, {"channels": 0}, {"rates": ["48000"]}, {"last_seen": 5}):
        assert settings.validate({"devices": {CODEC: {**good[CODEC], **patch}}})
    assert settings.validate({"devices": {"card2": good[CODEC]}})
    assert settings.validate({"devices": {"usb:08bb:2902:SN123": good[CODEC], "usb:1234:abcd@usb1/1-4.2": good[CODEC], "alsa:CODEC_1": good[CODEC]}}) == []


def test_settings_stay_valid_and_render_with_a_missing_device(env, cfg):
    """Nothing checks that a registered card is plugged in; outputs on other devices are simply not rendered (not active)."""
    c = with_extra(cfg)
    c["hardware"]["dac_present"] = True
    assert settings.validate({"outputs": {"extra": c["outputs"]["extra"]}, "devices": {CODEC: c["devices"][CODEC]}}) == []
    conf = g.render(c, "sub_mono")
    plain = copy.deepcopy(cfg)
    plain["hardware"]["dac_present"] = True
    assert conf == g.render(plain, "sub_mono")                                     # identical to no extra at all
    c["outputs"]["extra"]["ghost"] = out("usb:dead:beef:UNKNOWN")                    # not even in the registry
    assert g.render(c, "sub_mono") == conf
    assert g.render(c, "sub_mono", active={CODEC, "usb:dead:beef:UNKNOWN"})["mixers"]["to12"]["channels"]["out"] == 12   # 2-channel blocks


# ------------------------------------------------------------------ generator

def test_layout_follows_the_primary_device(cfg):
    c = copy.deepcopy(cfg)
    c["devices"][DAC]["channels"] = 10
    c["outputs"]["sub"]["channels"] = [8, 9]
    conf = g.render(c, "sub_stereo")
    assert conf["mixers"]["to10"]["channels"] == {"in": 2, "out": 10} and conf["devices"]["playback"]["channels"] == 10
    assert sorted(m["dest"] for m in conf["mixers"]["to10"]["mapping"]) == [0, 1, 2, 3, 6, 7, 8, 9]
    assert g.layout(c).dest["sub"] == [8, 9]


def test_layout_errors(cfg):
    c = copy.deepcopy(cfg)
    c["outputs"]["sub"]["channels"] = [3, 4]
    with pytest.raises(ValueError, match="share channel"):
        g.render(c, "sub_off")
    c = copy.deepcopy(cfg)
    c["outputs"]["sub"]["channels"] = [8]
    with pytest.raises(ValueError, match="primary device has 8"):
        g.layout(c)
    c = copy.deepcopy(cfg)
    c["devices"]["usb:1111:2222@usb1/1-3"] = {**c["devices"][DAC], "role": "primary"}
    with pytest.raises(ValueError, match="exactly one primary"):
        g.layout(c)


def test_one_channel_sub(cfg):
    c = copy.deepcopy(cfg)
    c["outputs"]["sub"]["channels"] = [4]
    for mode in ("sub_mono", "sub_stereo"):
        m = next(m for m in g.render(c, mode)["mixers"]["to8"]["mapping"] if m["dest"] == 4)
        assert [s["channel"] for s in m["sources"]] == [0, 1] and all(s["gain"] == -6.0 for s in m["sources"])
    assert 5 not in [m["dest"] for m in g.render(c, "sub_mono")["mixers"]["to8"]["mapping"]]


def test_per_output_trim_delay_mute(cfg):
    c = copy.deepcopy(cfg)
    c["outputs"]["mains"].update(trim_db=-3.5, delay_ms=4.0)
    c["outputs"]["headphones"].update(mute=True)
    c["outputs"]["vu"].update(trim_db=1.0)
    conf = g.render(c, "sub_off")
    f = conf["filters"]
    assert f["out_mains_trim"] == {"type": "Gain", "parameters": {"gain": -3.5, "scale": "dB", "inverted": False, "mute": False}}
    assert f["out_mains_delay"] == {"type": "Delay", "parameters": {"delay": 4.0, "unit": "ms", "subsample": False}}
    assert f["out_headphones_trim"]["parameters"] == {"gain": 0.0, "scale": "dB", "inverted": False, "mute": True}
    assert "out_headphones_delay" not in f and "out_sub_trim" not in f
    for ch in (0, 1):
        assert steps_for(conf, ch) == ["gate_spk", "out_mains_trim", "out_mains_delay"]
    for ch in (6, 7):
        assert steps_for(conf, ch) == ["gate_hp", "out_headphones_trim"]
    assert steps_for(conf, 2) == ["out_vu_trim"] and steps_for(conf, 4) == []
    # a trim change is a parameter change: same `devices:`, same pipeline (a neutral, unmuted output has no filter at all)
    c2 = copy.deepcopy(c)
    c2["outputs"]["mains"]["trim_db"] = -6.0
    a, b = g.render(c, "sub_off"), g.render(c2, "sub_off")
    assert a["devices"] == b["devices"] and a["pipeline"] == b["pipeline"] and a["mixers"] == b["mixers"]


def test_trim_goes_before_limiter_and_dither(cfg):
    c = copy.deepcopy(cfg)
    c["outputs"]["mains"].update(trim_db=-1.0)
    c["audio"].update(limiter_enabled=True, dither="tpdf")
    names = [s["names"] for s in g.render(c, "sub_off")["pipeline"] if s.get("channels") == [0] and "gate_spk" in s["names"]][0]
    assert names == ["gate_spk", "out_mains_trim", "limiter", "dither"]


def test_extra_outputs_flag_off_changes_nothing(cfg):
    for mode in g.MODES:
        assert g.render(with_extra(cfg, flag=False), mode, active={CODEC}) == g.render(cfg, mode)


def test_extra_outputs_rendered_behind_the_flag(cfg):
    c = with_extra(cfg, trim=-2.0, delay=60.0)
    c["outputs"]["bridge_latency_ms"] = 0.0          # (the compensation delay on the primary is tested in test_bridge_gen)
    c["hardware"]["dac_present"] = True
    cfg["hardware"]["dac_present"] = True
    for mode in g.MODES:
        conf = g.render(c, mode, active={CODEC})
        assert conf["mixers"]["to10"]["channels"] == {"in": 2, "out": 10}
        assert conf["devices"]["playback"]["channels"] == 10
        by = {m["dest"]: m for m in conf["mixers"]["to10"]["mapping"]}
        assert sorted(by) == [0, 1, 2, 3, 4, 5, 6, 7, 8, 9] if mode != "sub_off" else True
        assert by[8]["sources"] == [{"channel": 0, "gain": 0.0, "scale": "dB"}] and by[9]["sources"][0]["channel"] == 1
        for ch in (8, 9):
            assert steps_for(conf, ch) == ["gate_spk", "out_extra1_trim", "out_extra1_delay"]
        assert conf["filters"]["out_extra1_delay"]["parameters"]["delay"] == 60.0
        # the primary block is exactly what it is without the extra
        base = g.render(cfg, mode)
        assert [m for m in conf["mixers"]["to10"]["mapping"] if m["dest"] < 8] == base["mixers"]["to8"]["mapping"]
        for ch in range(8):
            assert steps_for(conf, ch) == steps_for(base, ch)
    assert g.render(c, "sub_off", headphones=True, active={CODEC})["mixers"]["to10"]["mapping"][-1]["sources"][0]["mute"] is True


def test_extra_outputs_use_the_multi_device_with_a_dac(cfg):
    c = with_extra(cfg)
    c["hardware"]["dac_present"] = True
    pb = g.render(c, "sub_off", active={CODEC})["devices"]["playback"]
    assert pb == {"type": "Alsa", "channels": 10, "device": "amber_multi_8_1", "format": "S32LE"}
    c["outputs"]["extra_enabled"] = False
    assert g.render(c, "sub_off")["devices"]["playback"] == {"type": "Alsa", "channels": 8, "device": "hw:sndrpihifiberry", "format": "S32LE"}


def test_two_extra_cards_get_consecutive_blocks_and_mono_sum(cfg):
    c = with_extra(cfg)
    c["outputs"]["extra"]["extra2"] = out("usb:1111:2222:SER1", (0,))
    c["hardware"]["dac_present"] = True
    act = {CODEC, "usb:1111:2222:SER1"}
    conf = g.render(c, "sub_off", active=act)
    lay = g.layout(c, act)
    assert lay.dest["extra1"] == [8, 9] and lay.dest["extra2"] == [10] and lay.total == 12      # a block per card, 2 channels
    m = next(m for m in conf["mixers"]["to12"]["mapping"] if m["dest"] == 10)
    assert [s["channel"] for s in m["sources"]] == [0, 1] and all(s["gain"] == -6.0 for s in m["sources"])


def test_extras_with_the_hdmi_test_output(cfg):
    c = with_extra(cfg)
    c["hardware"]["test_output"]["enabled"] = True
    conf = g.render(c, "sub_off", active={CODEC})
    assert conf["mixers"]["test_out"]["channels"] == {"in": 10, "out": 4}
    assert conf["devices"]["playback"]["channels"] == 4
