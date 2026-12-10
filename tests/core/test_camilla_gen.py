import copy
import os
import shutil
import subprocess

import pytest
import yaml

from amber import camilla_gen as g
from amber import paths, settings

BINARY = os.environ.get("CAMILLADSP_BIN") or "/tmp/camilladsp/camilladsp"
have_binary = os.path.exists(BINARY) or shutil.which("camilladsp")


@pytest.fixture
def cfg(env):
    return settings.effective()


def mod(cfg, **dotted):
    c = copy.deepcopy(cfg)
    for k, v in dotted.items():
        a, b = k.split("__")
        c[a][b] = v
    return c


def steps_for(conf, ch):
    """Filter names applied to output channel `ch` after the mixer."""
    names = []
    seen_mixer = False
    for s in conf["pipeline"]:
        if s["type"] == "Mixer":
            seen_mixer = True
        elif seen_mixer and s["channels"] == [ch]:
            names += s["names"]
    return names


def mixer_dest(conf, ch):
    return next(m for m in conf["mixers"]["to8"]["mapping"] if m["dest"] == ch)


def test_all_modes_render_basic_shape(cfg):
    for mode in g.MODES:
        c = g.render(cfg, mode)
        assert c["devices"]["capture"]["channels"] == 2
        assert c["devices"]["playback"]["channels"] == 8
        assert c["mixers"]["to8"]["channels"] == {"in": 2, "out": 8}
        assert sorted(m["dest"] for m in c["mixers"]["to8"]["mapping"]) == list(range(8))
        for s in c["pipeline"]:
            for n in s.get("names", []):
                assert n in c["filters"], f"{mode}: pipeline uses undefined filter {n}"


def test_unknown_mode(cfg):
    with pytest.raises(ValueError):
        g.render(cfg, "sub_quad")


def test_no_dac_plays_to_dev_null_dac_uses_alsa(cfg):
    assert g.render(cfg, "sub_off")["devices"]["playback"] == {
        "type": "File", "channels": 8, "filename": "/dev/null", "format": "S32LE"}
    pb = g.render(mod(cfg, hardware__dac_present=True), "sub_off")["devices"]["playback"]
    assert pb["type"] == "Alsa" and pb["device"] == "hw:sndrpihifiberry" and pb["channels"] == 8


def test_mixer_routing_per_mode(cfg):
    off, mono, st = (g.render(cfg, m) for m in g.MODES)
    for c in (off, mono, st):                       # mains, VU feed and headphones are L/R copies
        for dest, srcch in ((0, 0), (1, 1), (2, 0), (3, 1), (6, 0), (7, 1)):
            assert [s["channel"] for s in mixer_dest(c, dest)["sources"]] == [srcch]
    assert all(s.get("mute") for d in (4, 5) for s in mixer_dest(off, d)["sources"])
    for d in (4, 5):                                # mono: L+R on both, -6 dB each
        srcs = mixer_dest(mono, d)["sources"]
        assert [(s["channel"], s["gain"]) for s in srcs] == [(0, -6.0), (1, -6.0)]
    assert [s["channel"] for s in mixer_dest(st, 4)["sources"]] == [0]
    assert [s["channel"] for s in mixer_dest(st, 5)["sources"]] == [1]


def test_sub_filters_and_bass_management(cfg):
    c = g.render(mod(cfg, output__mode="sub_mono"), "sub_mono")
    assert c["filters"]["sub_lp"]["parameters"] == {"type": "LinkwitzRileyLowpass", "freq": 80.0, "order": 4}
    assert c["filters"]["mains_hp"]["parameters"]["type"] == "LinkwitzRileyHighpass"
    assert "mains_hp" in steps_for(c, 0) and "sub_lp" in steps_for(c, 4)
    assert "sub_lp" not in steps_for(c, 0) and "mains_hp" not in steps_for(c, 4)
    c = g.render(mod(cfg, sub__slope=12, sub__crossover_hz=60, sub__delay_ms=4.5, sub__invert=True, sub__level_db=-3), "sub_stereo")
    assert c["filters"]["sub_lp"]["parameters"]["order"] == 2 and c["filters"]["sub_lp"]["parameters"]["freq"] == 60.0
    assert c["filters"]["sub_delay"]["parameters"] == {"delay": 4.5, "unit": "ms", "subsample": False}
    assert c["filters"]["sub_gain"]["parameters"] == {"gain": -3.0, "scale": "dB", "inverted": True}
    c = g.render(mod(cfg, sub__bass_management=False), "sub_stereo")
    assert "mains_hp" not in c["filters"] and "mains_hp" not in steps_for(c, 0)
    off = g.render(cfg, "sub_off")                  # sub off: mains stay full range, no sub chain
    assert "mains_hp" not in off["filters"] and "sub_lp" not in off["filters"]


def test_headphone_pair_is_fixed(cfg):
    c = g.render(mod(cfg, output__mode="sub_stereo"), "sub_stereo")
    names = steps_for(c, 6)
    assert names[0] == "gate_hp" and not {"mains_hp", "sub_lp", "sub_gain"} & set(names)


def test_gates_and_faders(cfg):
    c = g.render(cfg, "sub_stereo")
    f = c["filters"]
    assert f["gate_spk"]["parameters"]["fader"] == "Aux1" and f["gate_hp"]["parameters"]["fader"] == "Aux2"
    assert "gate_spk" in steps_for(c, 0) and "gate_spk" in steps_for(c, 5) and "gate_spk" not in steps_for(c, 2)
    assert c["devices"]["volume_limit"] == cfg["audio"]["max_volume_db"]


def test_headphone_variant_hard_mutes_speaker_pairs(cfg):
    c = g.render(cfg, "sub_mono", headphones=True)
    for d in (0, 1, 4, 5):
        assert all(s.get("mute") for s in mixer_dest(c, d)["sources"])
    for d in (2, 3, 6, 7):
        assert not any(s.get("mute") for s in mixer_dest(c, d)["sources"])
    plain = g.render(cfg, "sub_mono")
    assert not any(s.get("mute") for d in (0, 1, 4, 5) for s in mixer_dest(plain, d)["sources"])


def test_vu_feed(cfg):
    assert mixer_dest(g.render(cfg, "sub_off"), 2)["sources"][0]["gain"] == 0.0      # -18 dBFS reference = no trim
    c = g.render(mod(cfg, vu__reference_db=-12), "sub_off")
    assert mixer_dest(c, 2)["sources"][0]["gain"] == -6.0
    assert "vu_comp" not in c["filters"]
    c = g.render(mod(cfg, vu__tap="pre"), "sub_off")
    assert c["filters"]["vu_comp"]["parameters"]["fader"] == "Aux3"
    assert "vu_comp" in steps_for(c, 2) and "vu_comp" in steps_for(c, 3) and "vu_comp" not in steps_for(c, 0)


def eq_cfg(cfg, **over):
    c = copy.deepcopy(cfg)
    c["dsp"].update(over)
    return c


def test_flat_has_no_eq_and_no_headroom_loss(cfg):
    assert g.headroom_db(cfg) == 0.0
    c = g.render(cfg, "sub_off")
    assert c["filters"]["preamp"]["parameters"]["gain"] == 0.0
    assert not [n for n in c["filters"] if n.startswith(("peq", "bass", "treble"))]


def test_auto_headroom_follows_max_boost(cfg):
    bands = copy.deepcopy(cfg["dsp"]["bands"])
    bands[2]["gain_db"] = 6.0
    c = eq_cfg(cfg, bands=bands)
    hr = g.headroom_db(c)
    assert 6.0 <= hr <= 6.2
    assert g.render(c, "sub_off")["filters"]["preamp"]["parameters"]["gain"] == -hr
    cut = copy.deepcopy(bands)
    cut[2]["gain_db"] = -6.0
    assert g.headroom_db(eq_cfg(cfg, bands=cut)) == 0.0            # cuts need no headroom
    assert g.headroom_db(eq_cfg(cfg, bass_db=5.0)) >= 5.0          # shelves count
    two = copy.deepcopy(bands)
    two[1].update(freq=1000, gain_db=6.0)                          # overlapping boosts add up
    assert g.headroom_db(eq_cfg(cfg, bands=two)) > hr + 5


def test_level_matched_bypass_keeps_preamp(cfg):
    bands = copy.deepcopy(cfg["dsp"]["bands"])
    bands[0]["gain_db"] = 4.0
    on = g.render(eq_cfg(cfg, bands=bands, bass_db=2.0), "sub_off")
    off = g.render(eq_cfg(cfg, bands=bands, bass_db=2.0, bypass=True), "sub_off")
    assert any(n.startswith("peq") for n in on["filters"]) and "bass" in on["filters"]
    assert not any(n.startswith(("peq", "bass", "treble")) for n in off["filters"])
    assert off["filters"]["preamp"] == on["filters"]["preamp"] and on["filters"]["preamp"]["parameters"]["gain"] < 0


def test_balance_attenuates_the_far_side_only(cfg):
    right = g.render(eq_cfg(cfg, balance_db=3.0), "sub_off")
    assert right["filters"]["balance_l"]["parameters"]["gain"] == -3.0 and "balance_r" not in right["filters"]
    left = g.render(eq_cfg(cfg, balance_db=-2.0), "sub_off")
    assert left["filters"]["balance_r"]["parameters"]["gain"] == -2.0 and "balance_l" not in left["filters"]
    assert not {"balance_l", "balance_r"} & set(g.render(cfg, "sub_off")["filters"])


def test_audio_settings(cfg):
    c = g.render(mod(cfg, audio__output_bits=16, audio__sample_rate=96000, audio__resampler="high", audio__dither="shaped",
                     audio__limiter_db=-2.0), "sub_off")
    assert c["devices"]["samplerate"] == 96000 and c["devices"]["playback"]["format"] == "S16LE"
    assert c["devices"]["resampler"] is None          # equal capture/playback rate: no 1:1 resampler
    assert c["filters"]["dither"]["parameters"] == {"type": "Shibata96", "bits": 16}
    assert c["filters"]["limiter"]["parameters"]["clip_limit"] == -2.0
    assert steps_for(c, 0)[-2:] == ["limiter", "dither"] and steps_for(c, 7)[-2:] == ["limiter", "dither"]
    c = g.render(mod(cfg, audio__limiter_enabled=False, audio__dither="off"), "sub_off")
    assert "limiter" not in c["filters"] and "dither" not in c["filters"]
    c = g.render(cfg, "sub_off")
    assert c["filters"]["dither"]["parameters"]["type"] == "Flat"


def test_room_correction_per_mode(cfg, env):
    paths.ROOM_CORRECTION.mkdir(parents=True)
    (paths.ROOM_CORRECTION / "sub_mono.json").write_text(
        '{"mains": [{"type": "Biquad", "parameters": {"type": "Peaking", "freq": 50, "gain": -4, "q": 3}}], "sub": []}')
    c = g.render(cfg, "sub_mono")
    assert steps_for(c, 0)[0] == "rc_mains_1" and "rc_mains_1" in steps_for(c, 1)
    assert not any(n.startswith("rc_") for n in g.render(cfg, "sub_stereo")["filters"])
    assert not any(n.startswith("rc_") for n in g.render(mod(cfg, room_correction__enabled=False), "sub_mono")["filters"])


def test_write_all_only_writes_on_change(cfg, env):
    first = g.write_all(cfg)
    assert sorted(p.name for p in first) == sorted(["sub_off.yml", "sub_mono.yml", "sub_stereo.yml", "active.yml"])
    for p in first:
        text = p.read_text()
        assert text.startswith("# GENERATED by amber - do not edit\n")
        assert yaml.safe_load(text)["devices"]["playback"]["channels"] == 8
    stamps = {p: p.stat().st_mtime_ns for p in first}
    assert g.write_all(cfg) == []
    assert {p: p.stat().st_mtime_ns for p in first} == stamps
    changed = g.write_all(mod(cfg, sub__crossover_hz=100.0))
    assert sorted(p.name for p in changed) == ["sub_mono.yml", "sub_stereo.yml"]   # sub_off and active (sub_off) unchanged
    changed = g.write_all(mod(mod(cfg, sub__crossover_hz=100.0), output__mode="sub_stereo"))
    assert [p.name for p in changed] == ["active.yml"]
    assert "(active)" in (paths.GENERATED / "active.yml").read_text().splitlines()[1] and "sub_stereo" in (paths.GENERATED / "active.yml").read_text().splitlines()[1]


def test_write_all_uses_effective_settings(env):
    settings.set_value("sub.crossover_hz", 120)
    settings.set_value("output.mode", "sub_mono")
    g.write_all()
    active = yaml.safe_load((paths.GENERATED / "active.yml").read_text())
    assert active["filters"]["sub_lp"]["parameters"]["freq"] == 120.0


def check_with_binary(conf, mode, tmp_path):
    f = tmp_path / f"{mode}.yml"
    f.write_text(g.to_yaml(conf, mode))
    exe = BINARY if os.path.exists(BINARY) else shutil.which("camilladsp")
    r = subprocess.run([exe, "--check", str(f)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(not have_binary, reason="camilladsp binary not found (set CAMILLADSP_BIN or put it in /tmp/camilladsp)")
@pytest.mark.parametrize("variant", ["default", "full"])
@pytest.mark.parametrize("headphones", [False, True])
@pytest.mark.parametrize("mode", g.MODES)
def test_camilladsp_accepts_config(cfg, tmp_path, mode, headphones, variant):
    if variant == "full":
        c = copy.deepcopy(cfg)
        c["hardware"]["dac_present"] = True
        c["dsp"]["bands"] = [{"freq": f, "gain_db": 3.0, "q": 1.4} for f in (50, 200, 900, 4000, 12000)]
        c["dsp"].update(bass_db=4.0, treble_db=-3.0, balance_db=-2.5)
        c["sub"].update(slope=12, delay_ms=3.2, invert=True, level_db=-4.0, crossover_hz=65)
        c["vu"].update(tap="pre", reference_db=-14)
        c["audio"].update(sample_rate=44100, output_bits=16, dither="shaped", resampler="fast", limiter_db=-3.0)
        cfg = c
    check_with_binary(g.render(cfg, mode, headphones=headphones), mode, tmp_path)


@pytest.mark.skipif(not have_binary, reason="camilladsp binary not found")
@pytest.mark.parametrize("rate", [44100, 48000, 96000])
@pytest.mark.parametrize("dither", ["off", "tpdf", "shaped"])
def test_camilladsp_accepts_rate_and_dither_combos(cfg, tmp_path, rate, dither):
    c = mod(mod(cfg, audio__sample_rate=rate), audio__dither=dither)
    check_with_binary(g.render(c, "sub_stereo"), "combo", tmp_path)


@pytest.mark.skipif(not have_binary, reason="camilladsp binary not found")
def test_generated_files_pass_check(cfg, env, tmp_path):
    exe = BINARY if os.path.exists(BINARY) else shutil.which("camilladsp")
    for p in g.write_all(cfg):
        r = subprocess.run([exe, "--check", str(p)], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, p.name + r.stdout + r.stderr


def test_rate_adjust_and_resampler(cfg):
    d = g.render(cfg, "sub_off")["devices"]               # default: no DAC -> File playback
    assert d["playback"]["type"] == "File" and d["enable_rate_adjust"] is False and d["resampler"] is None
    d = g.render(mod(cfg, hardware__dac_present=True), "sub_off")["devices"]
    assert d["playback"]["type"] == "Alsa" and d["enable_rate_adjust"] is True and d["resampler"] is None
    assert g._resampler({"resampler": "high"}, 44100, 48000) == {"type": "AsyncSinc", "profile": "Accurate"}


# ------------------------------------------------------------------ analog loopback test output

def with_test_output(cfg, **kw):
    c = copy.deepcopy(cfg)
    c["hardware"]["test_output"].update(enabled=True, **kw)
    return c


def test_test_output_off_by_default(cfg):
    conf = g.render(cfg, "sub_off")
    assert conf["devices"]["playback"]["type"] == "File"
    assert "test_out" not in conf["mixers"]


@pytest.mark.parametrize("pair,chs", [("mains", [0, 1]), ("vu", [2, 3]), ("sub", [4, 5]), ("headphones", [6, 7])])
def test_test_output_selects_pair(cfg, pair, chs):
    conf = g.render(with_test_output(cfg, pair=pair), "sub_stereo")
    pb = conf["devices"]["playback"]
    assert pb == {"type": "Alsa", "channels": 2, "device": "hdmi:CARD=vc4hdmi0,DEV=0", "format": "S16LE"}
    m = conf["mixers"]["test_out"]
    assert m["channels"] == {"in": 8, "out": 2}
    assert [mp["sources"][0]["channel"] for mp in m["mapping"]] == chs
    assert conf["pipeline"][-1] == {"type": "Mixer", "name": "test_out"}
    assert conf["devices"]["enable_rate_adjust"] is True
    # the 8-channel processing is unchanged
    assert conf["mixers"]["to8"]["channels"]["out"] == 8
    assert "gate_spk" in conf["filters"]


def test_test_output_ignored_with_dac(cfg):
    c = with_test_output(cfg)
    c["hardware"]["dac_present"] = True
    conf = g.render(c, "sub_off")
    assert conf["devices"]["playback"]["channels"] == 8 and "test_out" not in conf["mixers"]


@pytest.mark.skipif(not have_binary, reason="camilladsp binary not found")
@pytest.mark.parametrize("fmt", ["S16LE", "S32LE"])
@pytest.mark.parametrize("pair", ["mains", "vu", "sub", "headphones"])
@pytest.mark.parametrize("mode", g.MODES)
def test_camilladsp_accepts_test_output(cfg, tmp_path, mode, pair, fmt):
    check_with_binary(g.render(with_test_output(cfg, pair=pair, format=fmt), mode), mode, tmp_path)


def test_settings_cli_roundtrip(env, capsys):
    assert settings._cli(["set", "hardware.test_output.enabled", "true"]) == 0
    assert settings.get("hardware.test_output.enabled") is True
    assert "Alsa" in (paths.GENERATED / "active.yml").read_text()
    assert settings._cli(["set", "hardware.test_output.pair", "sub"]) == 0
    assert settings._cli(["get", "hardware.test_output.pair"]) == 0
    assert settings._cli(["set", "hardware.test_output.pair", "bogus"]) == 1
    assert settings._cli(["unset", "hardware.test_output.enabled"]) == 0
    assert settings.get("hardware.test_output.enabled") is False


# ---------------------------------------------------------------- expected response (tools/measure)

def _grid():
    return [20 * 1000 ** (i / 199) for i in range(200)]


def test_response_db_flat_is_zero(cfg):
    r = g.response_db(cfg, _grid())
    assert max(map(abs, r["L"])) < 1e-9 and r["L"] == r["R"]


def test_response_db_band_and_preamp(cfg):
    cfg["dsp"]["bands"][2]["gain_db"] = 6.0               # 1 kHz, Q 1
    r = g.response_db(cfg, [1000.0, 100.0, 15000.0])["L"]
    assert r[0] == pytest.approx(0.0, abs=0.11)           # +6 boost minus the 6.0 dB preamp (headroom rounds up to 0.1)
    assert r[1] == pytest.approx(-6.0, abs=0.2) and r[2] == pytest.approx(-6.0, abs=0.2)
    cfg["dsp"]["bypass"] = True                           # level matched: EQ gone, preamp stays
    r = g.response_db(cfg, [1000.0, 100.0])["L"]
    assert r == pytest.approx([-g.headroom_db(cfg)] * 2, abs=1e-9)


def test_response_db_shelves_and_balance(cfg):
    cfg["dsp"].update(bass_db=-6.0, treble_db=-6.0, balance_db=3.0)
    r = g.response_db(cfg, [30.0, 1000.0, 19000.0])
    assert r["L"][0] == pytest.approx(-6.0 - 3.0, abs=0.7) and r["L"][2] == pytest.approx(-9.0, abs=1.0)
    assert r["L"][1] == pytest.approx(-3.0, abs=0.3) and r["R"][1] == pytest.approx(0.0, abs=0.3)


def test_response_db_matches_camilla_biquads(cfg):
    """The helper must use the very coefficients render() describes."""
    cfg["dsp"]["bands"][3].update(gain_db=-4.0, q=2.0)
    f = cfg["dsp"]["bands"][3]["freq"]
    peq = g.render(cfg, "sub_off")["filters"]["peq4"]["parameters"]
    assert peq == {"type": "Peaking", "freq": f, "gain": -4.0, "q": 2.0}
    assert g.response_db(cfg, [f])["L"][0] == pytest.approx(-4.0, abs=0.01)


def test_response_db_crossover_pairs(cfg):
    cfg["sub"].update(crossover_hz=80, slope=24, level_db=-3.0, bass_management=True)
    fs = [20.0, 80.0, 1000.0]
    mains = g.response_db(cfg, fs, mode="sub_stereo", pair="mains")["L"]
    assert mains[0] < -20 and mains[1] == pytest.approx(-6.0, abs=0.3) and mains[2] == pytest.approx(0.0, abs=0.05)
    sub = g.response_db(cfg, fs, mode="sub_stereo", pair="sub")["L"]
    assert sub[0] == pytest.approx(-3.0, abs=0.3) and sub[1] == pytest.approx(-9.0, abs=0.3) and sub[2] < -40
    mono = g.response_db(cfg, fs, mode="sub_mono", pair="sub")["L"]
    assert mono[0] == pytest.approx(sub[0] - 6.0, abs=1e-9)
    assert g.response_db(cfg, fs, mode="sub_off", pair="mains")["L"][0] == pytest.approx(0.0, abs=1e-9)
    assert max(g.response_db(cfg, fs, mode="sub_off", pair="sub")["L"]) < -100
    cfg["sub"]["bass_management"] = False
    assert g.response_db(cfg, fs, mode="sub_stereo", pair="mains")["L"][0] == pytest.approx(0.0, abs=1e-9)


def test_room_correction_sits_before_the_crossover_on_every_speaker_path(cfg, env):
    """The sweep is measured through the whole chain, sub included: the correction goes ahead of the high-pass (mains) and of the
    low-pass (sub), so it corrects mains and sub together. It is never on the headphone or the VU channels."""
    paths.ROOM_CORRECTION.mkdir(parents=True)
    (paths.ROOM_CORRECTION / "sub_mono.json").write_text(
        '{"mains": [{"type": "Biquad", "parameters": {"type": "Peaking", "freq": 50, "gain": -4, "q": 3}}], "sub": []}')
    c = g.render(cfg, "sub_mono")
    lay = g.layout(cfg)
    mains, vu, sub, hp = lay.dest["mains"], lay.dest["vu"], lay.dest["sub"], lay.dest["headphones"]
    for ch in mains:
        st = steps_for(c, ch)
        assert st.index("rc_mains_1") < st.index("mains_hp")
    for ch in sub:
        st = steps_for(c, ch)
        assert st.index("rc_mains_1") < st.index("sub_lp")
    for ch in [*vu, *hp]:
        assert "rc_mains_1" not in steps_for(c, ch)
    other = g.render(cfg, "sub_stereo")                              # no profile for this mode: nothing is applied
    assert not any(n.startswith("rc_") for n in other["filters"])
    g.render(cfg, "sub_mono", room={"mains": [], "sub": []})
    assert not any(n.startswith("rc_") for n in g.render(cfg, "sub_mono", room={"mains": [], "sub": []})["filters"])    # the preview replaces the file
