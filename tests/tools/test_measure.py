"""tools/measure: analyze.py must recover a known synthetic chain from gen.py's own sequence."""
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
import gen  # noqa: E402
from amber import camilla_gen  # noqa: E402

FS = 48000


def biquad(sig, kind, f, gain, q):
    b0, b1, b2, a1, a2 = camilla_gen._biquad_coeffs({"type": kind, "freq": f, "gain": gain, "q": q}, FS)
    return sp.lfilter([b0, b1, b2], [1, a1, a2], sig), (b0, b1, b2, a1, a2)


def resp_db(coeffs_list, freqs):
    h = np.ones(len(freqs), complex)
    for b0, b1, b2, a1, a2 in coeffs_list:
        _, hh = sp.freqz([b0, b1, b2], [1, a1, a2], worN=2 * np.pi * np.array(freqs) / FS)
        h *= hh
    return 20 * np.log10(np.abs(h))


def chain(sig, *, drift_ppm=0.0, offset_s=0.37, noise=1e-5, seed=1):
    rng = np.random.default_rng(seed)
    L, R = sig[:, 0].copy(), sig[:, 1].copy()
    L, c1 = biquad(L, "Peaking", 100, 6.0, 1.0)
    L, c2 = biquad(L, "Highshelf", 8000, -3.0, 0.7)
    R = -R * 10 ** (-1.5 / 20)
    R = np.concatenate([np.zeros(12), R[:-12]])                       # R is 12 samples late
    R = R + 0.02 * R ** 2 * 10 ** (-0)                                 # H2 distortion on R
    out = np.stack([L, R], 1)
    out[:, 1] += 10 ** (-60 / 20) * L                                  # L -> R crosstalk at -60 dB
    out = np.concatenate([np.zeros((int(offset_s * FS), 2)), out])[: -int(0.2 * FS)]   # unknown start, truncated tail
    if drift_ppm:
        out = sp.resample(out, int(round(len(out) * (1 + drift_ppm * 1e-6))), axis=0)
    out = out + rng.normal(0, noise, out.shape)
    return out, [c1, c2]


@pytest.fixture(scope="module")
def plan_sig():
    return gen.build(5.0, 1.5)


def run(sig_plan, **kw):
    sig, plan = sig_plan
    rec, filt = chain(sig, **kw)
    return analyze.analyse(rec, FS, plan), filt, plan


def check(res, filt):
    f = res["response"]["freqs"]
    exp = resp_db(filt, f)
    exp -= exp[f.index(1000)]
    got = np.array(res["response"]["L_db"])
    tol = np.where((np.array(f) < 25) | (np.array(f) > 16000), 1.0, 0.6)
    assert np.all(np.abs(got - exp) < tol), np.round(got - exp, 2)
    assert abs(res["response"]["L_db"][f.index(100)] - exp[f.index(100)]) < 0.6
    ch = res["channels"]
    assert ch["L"]["polarity"] == 1 and ch["R"]["polarity"] == -1
    assert abs(ch["R"]["gain_1k_db"] + 1.5) < 0.1 and abs(ch["R"]["sweep_gain_1k_db"] + 1.5) < 0.3
    assert abs(res["interchannel_delay_ms"] - 12 / FS * 1000) < 0.03
    assert abs(res["click_time_s"] - (1.0 + 0.37)) < 0.003
    assert -62 < ch["R"]["thdn_db"] < -58          # H2 at -60 dB
    assert ch["L"]["thdn_db"] < -75
    assert -102.5 < ch["L"]["noise_floor_dbfs"] < -99.5
    assert -62 < ch["R"]["crosstalk_in_db_1k"] < -57   # L sweep seen on R
    assert ch["L"]["crosstalk_in_db_1k"] < -75


def test_recovers_chain(plan_sig):
    res, filt, _ = run(plan_sig)
    check(res, filt)
    assert not res["drift_applied"]


def test_small_drift_ignored(plan_sig):
    res, filt, _ = run(plan_sig, drift_ppm=50)
    assert abs(res["drift_ppm"] - 50) < 30 and not res["drift_applied"]
    check(res, filt)


def test_large_drift_corrected(plan_sig):
    res, filt, _ = run(plan_sig, drift_ppm=400, offset_s=0.1)
    assert abs(res["drift_ppm"] - 400) < 60 and res["drift_applied"]
    ch = res["channels"]
    assert ch["L"]["thdn_db"] < -70
    assert abs(ch["R"]["gain_1k_db"] + 1.5) < 0.15


def test_reference_subtraction(plan_sig):
    sig, plan = plan_sig
    flat = np.stack([sig[:, 0], sig[:, 1]], 1)
    ref = analyze.analyse(flat + np.random.default_rng(2).normal(0, 1e-5, flat.shape), FS, plan)
    assert abs(ref["response"]["L_db"][ref["response"]["freqs"].index(1000)]) < 1e-6
    assert max(abs(v) for v in ref["response"]["L_db"]) < 0.5      # flat chain is flat
    res, filt, _ = run(plan_sig)
    dev = analyze.deviation(res, ref)
    f = res["response"]["freqs"]
    exp = resp_db(filt, f)
    exp -= exp[f.index(1000)]
    assert abs(dev["L_db"][f.index(100)] - exp[f.index(100)]) < 0.6
    assert dev["R"]["polarity_inverted_vs_ref"] and not dev["L"]["polarity_inverted_vs_ref"]
    assert abs(dev["R"]["gain_1k_delta_db"] + 1.5) < 0.1
    assert "INVERTED" in analyze.format_report(res, dev)


def test_cli_roundtrip(tmp_path):
    wav, plan = tmp_path / "t.wav", tmp_path / "t.json"
    assert gen.main([str(wav), "--sweep-seconds", "2", "--plan", str(plan)]) == 0
    p = json.loads(plan.read_text())
    assert p["segments"]["sweep_L"]["end"] - p["segments"]["sweep_L"]["start"] == 2 * FS
    x, fs = gen.read_wav(wav)                              # 24-bit file read back by the same reader the analysis uses
    assert fs == FS and x.shape == (p["total_samples"], 2)
    assert abs(x[p["click"]["index"], 0] - 0.5) < 1e-6 and abs(x[:, 0].max() - 0.5) < 1e-6
    out = tmp_path / "r.json"
    r = subprocess.run([sys.executable, str(TOOLS / "analyze.py"), str(wav), "--plan", str(plan), "--out", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    res = json.loads(out.read_text())
    assert abs(res["channels"]["L"]["gain_1k_db"]) < 0.05 and res["channels"]["L"]["polarity"] == 1
    assert res["channels"]["L"]["thdn_db"] < -100   # 24-bit quantisation only


# ------------------------------------------------------------------ arecord-style input: 16 bit, 44.1 k / 48 k

def write_s16(path, data, fs):
    from scipy.io import wavfile
    wavfile.write(str(path), fs, np.clip(np.round(data * 32768.0), -32768, 32767).astype("<i2"))


@pytest.mark.parametrize("rate", [48000, 44100])
def test_analyze_accepts_16_bit_recordings_at_44k1_and_48k(plan_sig, tmp_path, rate):
    sig, plan = plan_sig
    rec, filt = chain(sig, noise=0.0)
    rec = rec * 0.1                                        # a low-level run: -20 dB
    if rate != FS:
        rec = sp.resample_poly(rec, rate, FS, axis=0)
    wav = tmp_path / "rec.wav"
    write_s16(wav, rec, rate)
    x, fs, bits = gen.read_wav_info(wav)
    assert (fs, bits) == (rate, 16)
    res = analyze.analyse(x, fs, plan, bits)
    assert res["input"] == {"fs": rate, "bits": 16, "peak_dbfs": res["input"]["peak_dbfs"], "clipped": False}
    assert res["fs"] == FS                                 # results are on the plan's grid whatever the recording rate
    f = res["response"]["freqs"]
    exp = resp_db(filt, f)
    exp -= exp[f.index(1000)]
    got = np.array(res["response"]["L_db"])
    tol = np.where((np.array(f) < 25) | (np.array(f) > 16000), 1.2, 0.7)
    assert np.all(np.abs(got - exp) < tol), np.round(got - exp, 2)
    assert abs(res["channels"]["R"]["gain_1k_db"] + 1.5 - 20 * math.log10(0.1)) < 0.2
    assert "16-bit" in analyze.format_report(res, None)


def test_analyze_flags_a_clipped_recording(plan_sig, tmp_path):
    sig, plan = plan_sig
    rec, _ = chain(sig, noise=0.0)
    wav = tmp_path / "hot.wav"
    write_s16(wav, rec * 40, FS)                           # driven far into the rail
    x, fs, bits = gen.read_wav_info(wav)
    res = analyze.analyse(x, fs, plan, bits)
    assert res["input"]["clipped"] is True and "CLIPPED" in analyze.format_report(res, None)
