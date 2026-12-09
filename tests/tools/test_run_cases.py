"""tools/measure/run_cases.py without any audio: case parsing, the expected-curve maths, comparison, commands, the dry run."""
import copy
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
sp = pytest.importorskip("scipy.signal")

TOOLS = Path(__file__).resolve().parents[2] / "tools" / "measure"
sys.path.insert(0, str(TOOLS))
import analyze  # noqa: E402
import run_cases as rc  # noqa: E402
from amber import camilla_gen, settings  # noqa: E402

CASES = TOOLS / "cases.json"


@pytest.fixture
def cfg():
    return settings.load_defaults()               # pure defaults: independent of any settings.json on the machine


@pytest.fixture(scope="module")
def parsed():
    return rc.load_cases(CASES)


def by_name(parsed):
    return {c.name: c for c in parsed[1]}


# ------------------------------------------------------------------ cases.json

def test_cases_file_covers_the_requested_matrix(parsed):
    neutral, cases = parsed
    names = by_name(parsed)
    assert names["flat"].reference and sum(c.reference for c in cases) == 1
    for i in range(1, 6):
        assert names[f"band{i}_plus6"].bands == {i: 6.0} and names[f"band{i}_minus6"].bands == {i: -6.0}
    for k in ("bass", "treble", "balance"):
        assert names[f"{k}_plus6"].set == {f"dsp.{k}_db": 6} and names[f"{k}_minus6"].set == {f"dsp.{k}_db": -6}
    assert names["bypass_level_match"].set["dsp.bypass"] is True
    assert {c.preset for c in cases if c.preset} == set(settings.load_defaults()["dsp"]["presets"])
    assert names["sub_mono"].pair == "sub" and names["sub_stereo"].pair == "sub"
    assert names["sub_mono"].set == {"output.mode": "sub_mono"}
    assert len({c.name for c in cases}) == len(cases)
    assert neutral["set"]["dsp.bypass"] is False and neutral["set"]["output.mode"] == "sub_off"


def doc(**over):
    d = {"version": 1, "neutral": {"set": {"dsp.bass_db": 0}, "bands": {}}, "cases": [{"name": "flat", "reference": True}]}
    d.update(over)
    return d


@pytest.mark.parametrize("mutate,msg", [
    (lambda d: d.update(version=2), "version"),
    (lambda d: d.update(cases=[]), "no cases"),
    (lambda d: d.update(neutral={}), "neutral"),
    (lambda d: d["cases"].append({"name": "flat"}), "duplicate"),
    (lambda d: d["cases"].append({"name": "bad name"}), "name"),
    (lambda d: d["cases"].append({"name": "x", "bands": {"6": 1}}), "1..5"),
    (lambda d: d["cases"].append({"name": "x", "bands": {"2": 40}}), "within"),
    (lambda d: d["cases"].append({"name": "x", "bands": {"a": 1}}), "not a number"),
    (lambda d: d["cases"].append({"name": "x", "set": {"audio.sample_rate": 44100}}), "cannot set"),
    (lambda d: d["cases"].append({"name": "x", "set": {"dsp.bypass": 1}}), "true/false"),
    (lambda d: d["cases"].append({"name": "x", "set": {"output.mode": "5.1"}}), "output.mode"),
    (lambda d: d["cases"].append({"name": "x", "pair": "rear"}), "pair"),
    (lambda d: d["cases"].append({"name": "x", "freq_range": [500, 100]}), "freq_range"),
    (lambda d: d["cases"].append({"name": "x", "tolerance_db": 0}), "tolerance"),
    (lambda d: d["cases"].append({"name": "x", "volume": 1}), "unknown fields"),
    (lambda d: d["cases"].append({"name": "x", "ref": "nope"}), "not a reference"),
])
def test_case_parsing_rejects_bad_files(mutate, msg):
    d = doc()
    mutate(d)
    with pytest.raises(rc.CaseError, match=msg):
        rc.load_cases(d)


def test_case_defaults_apply():
    neutral, (c, x) = rc.load_cases(doc(defaults={"tolerance_db": 0.4, "freq_range": [50, 8000]},
                                         cases=[{"name": "flat", "reference": True}, {"name": "x", "bands": {"2": 1.5}, "tolerance_db": 1.5}]))
    assert c.tolerance_db == 0.4 and c.freq_range == (50.0, 8000.0) and c.pair == "mains"
    assert x.tolerance_db == 1.5 and x.bands == {2: 1.5} and x.ref == "flat"


# ------------------------------------------------------------------ commands and effective config

def test_commands_apply_neutral_first_then_the_case(parsed):
    neutral, _ = parsed
    c = by_name(parsed)["band3_plus6"]
    bands = [{"freq": f, "gain_db": 2.0, "q": 1.0} for f in (60, 250, 1000, 3500, 10000)]    # the user's current (dirty) state
    cmds = rc.commands_for(c, neutral, bands)
    assert cmds[0][0] == "settings.set" and cmds[0][1]["key"] == "dsp.bands"
    assert [b["gain_db"] for b in cmds[0][1]["value"]] == [0, 0, 6.0, 0, 0]               # neutral wiped the rest, freq/q kept
    assert [b["freq"] for b in cmds[0][1]["value"]] == [60, 250, 1000, 3500, 10000]
    keys = [a["key"] for n, a in cmds[1:]]
    assert set(keys) == {"dsp.bypass", "dsp.bass_db", "dsp.treble_db", "dsp.balance_db", "output.mode"}
    assert all(n == "settings.set" for n, _ in cmds)


def test_preset_case_uses_the_preset_command_last(parsed):
    neutral, _ = parsed
    cmds = rc.commands_for(by_name(parsed)["preset_warm"], neutral, settings.load_defaults()["dsp"]["bands"])
    assert cmds[-1] == ("dsp.preset", {"name": "warm"})
    assert [a["key"] for n, a in cmds[:-1]][0] == "dsp.bands"


def test_overlay_cfg_matches_the_commands(cfg, parsed):
    neutral, _ = parsed
    c = by_name(parsed)["bypass_level_match"]
    eff = rc.overlay_cfg(cfg, c, neutral)
    d = eff["dsp"]
    assert d["bypass"] is True and d["bass_db"] == 4 and [b["gain_db"] for b in d["bands"]] == [0, 4, 6, 0, 0]
    assert cfg["dsp"]["bypass"] is False                                                     # the input is untouched
    w = rc.overlay_cfg(cfg, by_name(parsed)["preset_warm"], neutral)
    assert w["dsp"]["bass_db"] == 3 and w["dsp"]["treble_db"] == -2 and w["dsp"]["balance_db"] == 0
    bad = rc.Case(name="x", preset="nope")
    with pytest.raises(rc.CaseError):
        rc.overlay_cfg(cfg, bad, neutral)


# ------------------------------------------------------------------ expected curve maths

def independent_response(rendered: dict, freqs, ch: int) -> np.ndarray:
    """Magnitude of channel `ch`'s program filters, from the biquad parameters render() actually emits (scipy freqz)."""
    names = next(s["names"] for s in rendered["pipeline"] if s["type"] == "Filter" and s["channels"] == [ch])
    h = np.ones(len(freqs), complex)
    fs = float(rendered["devices"]["samplerate"])
    for n in names:
        f = rendered["filters"][n]
        p = f["parameters"]
        if f["type"] == "Gain":
            h *= 10 ** (p["gain"] / 20)
        elif f["type"] == "Biquad":
            b0, b1, b2, a1, a2 = camilla_gen._biquad_coeffs(p, fs)
            _, hh = sp.freqz([b0, b1, b2], [1, a1, a2], worN=2 * np.pi * np.array(freqs) / fs)
            h *= hh
    return 20 * np.log10(np.abs(h))


def test_expected_curve_equals_the_rendered_filters_for_every_mains_case(cfg, parsed):
    neutral, cases = parsed
    freqs = analyze.ONE_THIRD_OCT
    for c in cases:
        if c.pair != "mains":
            continue
        eff = rc.overlay_cfg(cfg, c, neutral)
        exp = rc.expected_db(eff, c, freqs)
        rendered = camilla_gen.render(eff, eff["output"]["mode"])
        for name, ch in (("L", 0), ("R", 1)):
            assert np.allclose(exp[name], independent_response(rendered, freqs, ch), atol=1e-6), (c.name, name)


def test_expected_levels_of_the_headline_cases(cfg, parsed):
    neutral, _ = parsed
    names = by_name(parsed)
    def at(case, f=1000.0):
        eff = rc.overlay_cfg(cfg, names[case], neutral)
        e = rc.expected_db(eff, names[case], [f])
        return e["L"][0], e["R"][0], camilla_gen.headroom_db(eff)
    assert at("flat") == (0.0, 0.0, 0.0)
    l, r, _ = at("balance_plus6")
    assert l == pytest.approx(-6.0) and r == pytest.approx(0.0)
    l, r, _ = at("balance_minus6")
    assert l == pytest.approx(0.0) and r == pytest.approx(-6.0)
    l, r, hr = at("bypass_level_match", 300.0)
    assert l == pytest.approx(-hr) == pytest.approx(r) and hr > 5                              # EQ gone, preamp stays: flat at -headroom
    assert at("eq_boost_for_comparison", 1000.0)[0] > at("bypass_level_match", 1000.0)[0]
    l, _, hr = at("band3_plus6")
    assert l == pytest.approx(6.0 - hr, abs=0.02) and hr == pytest.approx(6.0, abs=0.11)


def test_expected_for_sub_pairs(cfg, parsed):
    neutral, _ = parsed
    names = by_name(parsed)
    f = [40.0, 80.0, 200.0]
    mono = rc.expected_db(rc.overlay_cfg(cfg, names["sub_mono"], neutral), names["sub_mono"], f)["L"]
    st = rc.expected_db(rc.overlay_cfg(cfg, names["sub_stereo"], neutral), names["sub_stereo"], f)["L"]
    assert [m - s for m, s in zip(mono, st)] == pytest.approx([-6.0] * 3)                       # mono sums L and R at -6 dB each
    assert st[1] < st[0] and st[2] < st[1]                                                     # low-pass


# ------------------------------------------------------------------ comparison

def fake_result(cfg_curve: dict, offset_db: float = 0.0, err: dict | None = None) -> dict:
    f = analyze.ONE_THIRD_OCT
    r = {"response": {"freqs": f}, "input": {"clipped": False}}
    for ch in ("L", "R"):
        v = np.array(cfg_curve[ch]) + offset_db
        if err and ch in err:
            v = v + err[ch]
        r["response"][f"{ch}_abs_db"] = list(v)
    return r


def test_compare_removes_the_analog_path_and_flags_errors(cfg, parsed):
    neutral, _ = parsed
    c = by_name(parsed)["band3_plus6"]
    f = analyze.ONE_THIRD_OCT
    exp = rc.expected_db(rc.overlay_cfg(cfg, c, neutral), c, f)
    analog = {"L": [(-3.0 if x < 40 else -0.5) for x in f], "R": [-0.7] * len(f)}              # the rig's own (non-flat) response
    ref = fake_result(analog)
    good = fake_result({ch: np.array(exp[ch]) + np.array(analog[ch]) for ch in exp})
    out = rc.compare(c, good, ref, exp)
    assert out["pass"] and out["channels"]["L"]["max_abs_error_db"] < 1e-6 and out["channels"]["L"]["measured_1k_db"] == pytest.approx(exp["L"][f.index(1000)], abs=1e-2)
    bump = np.zeros(len(f))
    bump[f.index(250)] = 1.2
    bad = fake_result({ch: np.array(exp[ch]) + np.array(analog[ch]) for ch in exp}, err={"R": bump})
    out = rc.compare(c, bad, ref, exp)
    assert not out["pass"] and out["channels"]["L"]["pass"] and not out["channels"]["R"]["pass"]
    assert out["channels"]["R"]["worst_hz"] == 250 and out["channels"]["R"]["max_abs_error_db"] == pytest.approx(1.2, abs=0.01)
    bump = np.zeros(len(f))
    bump[0] = 5.0                                                                              # 20 Hz is outside 40..12500
    assert rc.compare(c, fake_result({ch: np.array(exp[ch]) + np.array(analog[ch]) for ch in exp}, err={"L": bump}), ref, exp)["pass"]


def test_compare_without_reference_for_the_reference_case():
    """The flat reference IS the analog path (fec4b29): its absolute level and roll-off are informational, it is judged on L/R match."""
    c = rc.Case(name="flat", reference=True)
    f = analyze.ONE_THIRD_OCT
    zero = {"L": [0.0] * len(f), "R": [0.0] * len(f)}
    assert rc.compare(c, fake_result(zero, -4.0), None, zero)["pass"] is True                 # an absolute -4 dB is fine when L and R agree
    assert rc.compare(c, fake_result(zero), None, zero)["pass"] is True
    rolloff = {"L": [(-3.0 if x < 40 else 0.0) for x in f], "R": [(-3.0 if x < 40 else 0.0) for x in f]}
    assert rc.compare(c, fake_result(rolloff), None, zero)["pass"] is True                    # a shared analog roll-off too
    bump = np.zeros(len(f))
    bump[f.index(1000) + 3] = c.tolerance_db + 1.0
    out = rc.compare(c, fake_result(zero, err={"R": bump}), None, zero)
    assert out["pass"] is False and out["channels"]["L"]["lr_max_diff_db"] > c.tolerance_db   # L and R differ: fail


# ------------------------------------------------------------------ signal, commands, guards

def test_signal_level_scales_the_plan_consistently():
    sig, plan = rc.build_signal(-30.0)
    s = plan["segments"]["sweep_L"]
    assert plan["sweep"]["level_dbfs"] == -30.0
    assert 20 * math.log10(np.max(np.abs(sig[s["start"]:s["end"], 0]))) == pytest.approx(-30.0, abs=0.01)
    assert plan["tone"]["level_dbfs"] == pytest.approx(-38.0) and plan["click"]["amplitude"] == pytest.approx(sig[plan["click"]["index"], 0])
    assert rc.record_seconds(plan) == math.ceil(plan["total_samples"] / plan["fs"]) + 4


def test_arecord_addresses_the_card_by_id():
    cmd = rc.arecord_cmd("CODEC", 22, "/tmp/x.wav")
    assert cmd[:3] == ["arecord", "-D", "hw:CARD=CODEC,DEV=0"]
    assert cmd[3:9] == ["-f", "S16_LE", "-r", "48000", "-c", "2"] and cmd[-1] == "/tmp/x.wav" and "-d" in cmd
    for bad in ("", "hw:2", "a b", "C,ODEC", "../x"):
        with pytest.raises(rc.CaseError):
            rc.arecord_cmd(bad, 5, "x.wav")
    assert rc.player_cmd("pw-play --target amber_loopback {wav}", "/t/s.wav") == ["pw-play", "--target", "amber_loopback", "/t/s.wav"]


class FakeBackend:
    def __init__(self, **over):
        self.state = {"standby": False, "volume": {"muted": False, "db": -30.0}, "output": {"headphones": False}}
        self.values = {"hardware": {"dac_present": False, "test_output": {"enabled": True, "pair": "mains"}}}
        for k, v in over.items():
            getattr(self, k).update(v) if isinstance(v, dict) and k in ("state", "values") else setattr(self, k, v)


class Args:
    sweep_db, volume_db, max_total_db = -24.0, -30.0, -40.0


def test_preflight_refuses_unsafe_situations():
    ok = rc.preflight(FakeBackend(), [], Args)
    assert ok == []
    be = FakeBackend()
    be.state["standby"] = True
    be.state["volume"]["muted"] = True
    be.state["output"]["headphones"] = True
    be.values["hardware"]["test_output"]["enabled"] = False
    a = Args()
    a.volume_db = -10.0
    why = " ".join(rc.preflight(be, [], a))
    for needle in ("standby", "muted", "test output is not active", "headphones are plugged", "above --max-total-db"):
        assert needle in why


def test_snapshot_captures_what_the_run_changes(cfg):
    snap = rc.snapshot_settings(cfg)
    assert set(snap) >= {"dsp.bands", "dsp.bass_db", "dsp.treble_db", "dsp.balance_db", "dsp.bypass", "output.mode", "preset", "presets"}
    snap["dsp.bands"][0]["gain_db"] = 9
    assert cfg["dsp"]["bands"][0]["gain_db"] == 0                                              # a copy


# ------------------------------------------------------------------ CLI

def clean_env():
    """No AMBER_* overrides leaking in from other tests (the dry run reads the effective settings of the real data dir)."""
    import os
    env = {k: v for k, v in os.environ.items() if not k.startswith("AMBER")}
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
    return env


def test_dry_run_prints_the_plan_and_needs_no_backend_or_audio():
    r = subprocess.run([sys.executable, str(TOOLS / "run_cases.py"), "--dry-run"], capture_output=True, text=True,
                       env=clean_env(), timeout=60)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "nothing is played" in out and "hw:CARD=CODEC,DEV=0" in out and "S16_LE" in out
    assert "- flat [reference]" in out and "- band3_plus6" in out and "- bypass_level_match" in out and "- sub_stereo" in out
    assert out.count("\n- ") == len(rc.load_cases(CASES)[1])
    assert "expected L @" in out


def test_dry_run_only_and_bad_arguments(tmp_path):
    env = clean_env()
    r = subprocess.run([sys.executable, str(TOOLS / "run_cases.py"), "--dry-run", "--only", "preset_warm"], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0 and "- preset_warm" in r.stdout and "- band1_plus6" not in r.stdout
    r = subprocess.run([sys.executable, str(TOOLS / "run_cases.py"), "--dry-run", "--only", "nope"], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 2 and "unknown cases" in r.stderr
    bad = tmp_path / "c.json"
    bad.write_text("{}")
    r = subprocess.run([sys.executable, str(TOOLS / "run_cases.py"), "--dry-run", "--cases", str(bad)], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 2 and "version" in r.stderr
