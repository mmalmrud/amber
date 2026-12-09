#!/usr/bin/env python3
"""Analyse a loopback recording of the gen.py test sequence.

    python analyze.py rec.wav --plan test.json [--ref ref.json] [--out result.json] [--plot out.png]

Alignment is by the sync click (cross-correlation), sweep gaps are scaled by an estimated clock drift when
it is >= 100 ppm. Because the recording starts at an unknown time, absolute latency is not measurable;
reported times are relative: the click position in the recording, and per-channel arrival of the sweep
versus the click (path/group-delay difference; the inter-channel delay is exact).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
from scipy import optimize, signal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gen  # noqa: E402

CH = ("L", "R")
ONE_THIRD_OCT = [20, 25, 31.5, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500, 630, 800, 1000,
                 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000, 12500, 16000, 20000]
DRIFT_IGNORE_PPM = 100.0
IR_PRE_S, IR_POST_S, IR_FADE_S = 0.002, 0.25, 0.05


def to_db(x, floor=1e-12):
    return 20 * np.log10(np.maximum(np.abs(x), floor))


# ------------------------------------------------------------------ alignment

def _parabolic(y: np.ndarray, i: int) -> float:
    if 0 < i < len(y) - 1:
        a, b, c = y[i - 1], y[i], y[i + 1]
        d = a - 2 * b + c
        if d != 0:
            return i + 0.5 * (a - c) / d
    return float(i)


def find_click(rec: np.ndarray, plan: dict, with_channel: bool = False):
    """Return (coarse click time in samples, per-channel refined click time). The coarse search correlates
    each channel with the first seconds of the L sequence (click, silence, start of the L sweep)."""
    fs = plan["fs"]
    seg = plan["segments"]
    ci = plan["click"]["index"]
    sig, _ = gen.build(plan["sweep"]["seconds"], (seg["gap1"]["end"] - seg["gap1"]["start"]) / fs, fs)
    tmpl = sig[ci - 16: seg["sweep_L"]["start"] + int(2.0 * fs), 0]
    # Every channel is matched with the L-sequence template. The R sweep is the same waveform, so a quieter L (balance, a
    # swapped or uneven loop) can lose to the R sweep on the other channel: take the EARLIEST strong match (>= 30 % of the
    # best score), which is the L sweep start, not simply the highest.
    cands = []
    for c in range(rec.shape[1]):
        corr = np.abs(signal.fftconvolve(rec[:, c], tmpl[::-1], mode="valid"))
        med = np.median(corr) + 1e-18
        thr = 0.3 * corr.max()
        # local maxima above the threshold, at least 1 s apart
        order = np.argsort(corr)[::-1]
        taken: list[int] = []
        for i in order[:2000]:
            if corr[i] < thr:
                break
            if all(abs(int(i) - t) > fs for t in taken):
                taken.append(int(i))
                cands.append((corr[i] / med, int(i) + 16, c))
    top = max(cands)[0]
    best = min((cd for cd in cands if cd[0] >= 0.3 * top), key=lambda cd: cd[1])
    coarse = best[1]
    best_ch = best[2]
    per = []
    w = int(0.008 * fs)
    for c in range(rec.shape[1]):
        lo = max(0, coarse - w)
        a = np.abs(rec[lo: coarse + w, c])
        i = int(np.argmax(a))
        per.append(lo + _parabolic(a, i))
    if with_channel:
        return float(coarse), per, best_ch
    return float(coarse), per


def _envelope(x: np.ndarray, fs: int) -> np.ndarray:
    n = max(1, int(0.002 * fs))
    return np.convolve(np.abs(x), np.ones(n) / n, mode="same")


def estimate_drift_ppm(rec: np.ndarray, plan: dict, click_t: float) -> float | None:
    """Recording-clock drift from click-to-tone timing (tone onset and end, 50 % envelope crossings)."""
    fs = plan["fs"]
    tone = plan["segments"]["tone"]
    ci = plan["click"]["index"]
    ests = []
    for edge, plan_pos in (("on", tone["start"]), ("off", tone["end"])):
        vals = []
        for c in range(rec.shape[1]):
            exp = int(round(click_t + (plan_pos - ci)))
            lo, hi = exp - int(0.15 * fs), exp + int(0.15 * fs)
            if lo < 0 or hi > rec.shape[0]:
                continue
            mid = int(round(click_t + (tone["start"] + tone["end"]) / 2 - ci))
            if mid + fs // 4 > rec.shape[0]:
                continue
            env = _envelope(rec[:, c], fs)
            plateau = np.median(env[mid - fs // 4: mid + fs // 4])
            if plateau < 1e-4:
                continue
            w = env[lo:hi] > 0.5 * plateau
            if not w.any():
                continue
            idx = np.nonzero(w)[0]
            vals.append(lo + (idx[0] if edge == "on" else idx[-1]))
        if vals:
            pos = float(np.mean(vals))
            ests.append(((pos - click_t) / (plan_pos - ci) - 1) * 1e6)
    return float(np.mean(ests)) if ests else None


# ------------------------------------------------------------------ frequency response

def _smooth_octave(freqs, mag_pow, centres, frac=6):
    """Power average over +-1/(2*frac) octave around each centre."""
    out = []
    for fc in centres:
        lo, hi = fc * 2 ** (-0.5 / frac), fc * 2 ** (0.5 / frac)
        m = (freqs >= lo) & (freqs <= hi)
        out.append(np.mean(mag_pow[m]) if m.any() else np.nan)
    return np.sqrt(np.array(out))


def _crop_ir(conv: np.ndarray, peak: int, fs: int) -> np.ndarray:
    a = max(0, peak - int(IR_PRE_S * fs))
    b = min(len(conv), peak + int(IR_POST_S * fs))
    x = conv[a:b].copy()
    nf = int(IR_FADE_S * fs)
    nf = min(nf, len(x) // 2)
    x[-nf:] *= 0.5 + 0.5 * np.cos(np.pi * np.arange(nf) / nf)
    return x


def _spectrum(ir: np.ndarray, fs: int):
    nfft = 1 << 17
    sp = np.fft.rfft(ir, nfft)
    return np.fft.rfftfreq(nfft, 1 / fs), sp


def _fine_grid(fs):
    """Dense 1/24-octave centres 15 Hz..22 kHz for smoothing/ratios."""
    return 15 * 2 ** (np.arange(0, math.log2(22000 / 15) * 24) / 24)


def _smoothed(ir, fs, centres):
    f, sp = _spectrum(ir, fs)
    return _smooth_octave(f, np.abs(sp) ** 2, centres)


def analyse_sweeps(rec, plan, click_ch: list[float], scale: float) -> dict:
    fs = plan["fs"]
    sw = plan["sweep"]
    n = sw["samples"]
    seg = plan["segments"]
    ci = plan["click"]["index"]
    inv = gen.inverse_filter(sw["seconds"], fs, sw["f1"], sw["f2"])
    ideal = gen.sweep(sw["seconds"], fs, sw["f1"], sw["f2"], sw["level_dbfs"])
    ideal_conv = signal.fftconvolve(ideal, inv)
    ideal_peak = int(np.argmax(np.abs(ideal_conv)))
    centres = _fine_grid(fs)
    ref_mag = _smoothed(_crop_ir(ideal_conv, ideal_peak, fs), fs, centres)
    gap = (seg["gap1"]["end"] - seg["gap1"]["start"])
    pad = int(0.25 * fs)
    tail = int(min(1.0 * fs, max(0.3 * fs, gap - 0.4 * fs)))
    out: dict = {}
    for src, name in enumerate(CH):
        s0 = seg[f"sweep_{name}"]["start"]
        # alignment is always to the L-click so that the inter-channel delay stays visible
        start = click_ch[0] + (s0 - ci) * scale
        a = int(round(start)) - pad
        b = int(round(start)) + n + tail
        if a < 0 or b > rec.shape[0]:
            raise ValueError(f"recording too short for the {name} sweep (need samples {a}..{b}, have {rec.shape[0]})")
        convs = [signal.fftconvolve(rec[a:b, c], inv) for c in range(rec.shape[1])]
        exp = n - 1 + pad
        win = int(0.1 * fs)
        main = np.abs(convs[src])
        i = exp - win + int(np.argmax(main[exp - win: exp + win]))
        i_f = _parabolic(main, i)
        arrival = a + (i_f - (n - 1))                     # time the sweep "start" arrived, in rec samples
        out[name] = {"conv": convs, "peak": i, "arrival": arrival, "a": a}
    res = {}
    for src, name in enumerate(CH):
        o = out[name]
        dst = 1 - src
        ir = _crop_ir(o["conv"][src], o["peak"], fs)
        mag = _smoothed(ir, fs, centres) / ref_mag
        ir_x = _crop_ir(o["conv"][dst], o["peak"], fs)
        mag_x = _smoothed(ir_x, fs, centres) / ref_mag
        s0 = seg[f"sweep_{name}"]["start"]
        res[name] = {
            "gain": np.interp(np.log(ONE_THIRD_OCT), np.log(centres), mag),
            "gain_1k": float(np.interp(math.log(1000), np.log(centres), mag)),
            "xtalk": np.interp(np.log(ONE_THIRD_OCT), np.log(centres), mag_x),
            "polarity_ir": 1 if o["conv"][src][o["peak"]] >= 0 else -1,
            "delay_vs_click_ms": (o["arrival"] - (click_ch[0] + (s0 - ci) * scale)) / fs * 1000,
            "arrival": o["arrival"],
        }
    return res


# ------------------------------------------------------------------ tone / noise

def thd_n(x: np.ndarray, fs: int, f_hz: float) -> tuple[float, float]:
    """Fit a sinusoid (+DC) by least squares; return (amplitude, THD+N ratio of the 20 Hz-20 kHz residual)."""
    t = np.arange(len(x)) / fs
    nfft = 1 << int(math.ceil(math.log2(len(x) * 8)))
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x)), nfft))
    fr = np.fft.rfftfreq(nfft, 1 / fs)
    near = (fr > f_hz - 20) & (fr < f_hz + 20)
    f0 = float(fr[near][np.argmax(spec[near])])

    def fit(f):
        A = np.stack([np.cos(2 * np.pi * f * t), np.sin(2 * np.pi * f * t), np.ones_like(t)], 1)
        coef, *_ = np.linalg.lstsq(A, x, rcond=None)
        return coef, x - A @ coef

    r = optimize.minimize_scalar(lambda f: np.sum(fit(f)[1] ** 2), bounds=(f0 - 0.3, f0 + 0.3),
                                 method="bounded", options={"xatol": 1e-4})
    coef, resid = fit(r.x)
    amp = math.hypot(coef[0], coef[1])
    sp = np.fft.rfft(resid)
    fr = np.fft.rfftfreq(len(resid), 1 / fs)
    sp[(fr < 20) | (fr > 20000)] = 0
    rms = math.sqrt(np.sum(np.abs(sp) ** 2) * 2 / len(resid) ** 2) if len(resid) else 0.0
    return amp, rms / (amp / math.sqrt(2))


def band_rms_dbfs(x: np.ndarray, fs: int) -> float:
    x = x - np.mean(x)
    sp = np.fft.rfft(x)
    fr = np.fft.rfftfreq(len(x), 1 / fs)
    sp[(fr < 20) | (fr > 20000)] = 0
    rms = math.sqrt(np.sum(np.abs(sp) ** 2) * 2 / len(x) ** 2)
    return 20 * math.log10(max(rms, 1e-12))


# ------------------------------------------------------------------ top level

def analyse(rec: np.ndarray, fs_rec: int, plan: dict, bits: int | None = None) -> dict:
    """rec: float [n, ch] in -1..1 at any rate (44.1 k and 48 k recordings are resampled to the plan's rate), any bit depth.
    `bits` is the recording's container depth, reported only; at 16 bit the quantisation floor is about -98 dBFS, which
    caps the noise and THD figures (the frequency response is unaffected)."""
    fs = plan["fs"]
    peak = float(np.max(np.abs(rec))) if rec.size else 0.0
    if fs_rec != fs:
        from math import gcd
        g = gcd(fs, fs_rec)
        rec = signal.resample_poly(rec, fs // g, fs_rec // g, axis=0)
    if rec.shape[1] < 2:
        raise ValueError("recording must be stereo")
    rec = rec[:, :2]
    seg = plan["segments"]
    ci = plan["click"]["index"]
    # The click can be below the noise at quiet levels, but the L sweep start in the template is not: if the best match is
    # on the second channel, L and R are swapped somewhere in the loop (cable/adapter). Swap back so the figures are per
    # source channel, and report it.
    coarse, click_ch, best_ch = find_click(rec, plan, with_channel=True)
    swapped = best_ch == 1
    if swapped:
        rec = rec[:, ::-1].copy()
        coarse, click_ch = find_click(rec, plan)
    drift = estimate_drift_ppm(rec, plan, click_ch[0])
    applied = drift is not None and abs(drift) >= DRIFT_IGNORE_PPM
    scale = 1 + drift * 1e-6 if applied else 1.0
    sweeps = analyse_sweeps(rec, plan, click_ch, scale)

    def at(pos):
        return click_ch[0] + (pos - ci) * scale

    tone = seg["tone"]
    ta, tb = int(round(at(tone["start"]))) + int(0.3 * fs), int(round(at(tone["end"]))) - int(0.3 * fs)
    na, nb = int(round(at(seg["silence_tail"]["start"]))) + int(0.1 * fs), min(rec.shape[0], int(round(at(seg["silence_tail"]["end"]))) - int(0.1 * fs))
    channels = {}
    for c, name in enumerate(CH):
        sw = sweeps[name]
        amp, thd = thd_n(rec[ta:tb, c], fs, plan["tone"]["hz"])
        tone_db = 20 * math.log10(amp)
        noise = band_rms_dbfs(rec[na:nb, c], fs) if nb - na >= int(0.3 * fs) else None
        xt = sweeps[CH[1 - c]]["xtalk"]
        i1k = ONE_THIRD_OCT.index(1000)
        mid = [i for i, f in enumerate(ONE_THIRD_OCT) if 100 <= f <= 10000]
        channels[name] = {
            "tone_level_dbfs": round(tone_db, 2),
            "gain_1k_db": round(tone_db - plan["tone"]["level_dbfs"], 2),
            "sweep_gain_1k_db": round(float(to_db(sw["gain_1k"])), 2),
            "thdn_db": round(20 * math.log10(max(thd, 1e-9)), 1),
            "thdn_percent": round(thd * 100, 5),
            "noise_floor_dbfs": None if noise is None else round(noise, 1),
            # from the click (a broadband impulse is immune to clock drift, unlike the IR peak of a stretched sweep)
            "polarity": 1 if rec[int(round(click_ch[c])), c] >= 0 else -1,
            "polarity_from_sweep": sw["polarity_ir"],
            "delay_vs_click_ms": round(sw["delay_vs_click_ms"], 3),
            # crosstalk INTO this channel from the other channel's sweep (in dB re the other channel's own response)
            "crosstalk_in_db_1k": round(float(to_db(xt[i1k] / sweeps[CH[1 - c]]["gain"][i1k])), 1),
            "crosstalk_in_worst_100_10k_db": round(float(np.max(to_db(xt[mid] / sweeps[CH[1 - c]]["gain"][mid]))), 1),
        }
    i1k = ONE_THIRD_OCT.index(1000)
    resp = {"freqs": ONE_THIRD_OCT}
    for name in CH:
        g = sweeps[name]["gain"]
        resp[f"{name}_db"] = [round(float(v), 2) for v in to_db(g / g[i1k])]
        resp[f"{name}_abs_db"] = [round(float(v), 2) for v in to_db(g)]
    for dst, srcn in ((1, "L"), (0, "R")):
        x = sweeps[srcn]["xtalk"] / sweeps[srcn]["gain"]
        resp[f"xtalk_{srcn}_to_{CH[dst]}_db"] = [round(float(v), 1) for v in to_db(x)]
    return {
        "fs": fs,
        "input": {"fs": fs_rec, "bits": bits, "peak_dbfs": round(20 * math.log10(max(peak, 1e-9)), 2), "clipped": peak >= 0.999},
        "channels_swapped": bool(swapped),
        "click_time_s": round(click_ch[0] / fs, 6),
        # R minus L arrival, from the click (sample-accurate, drift-free); the sweep-based value is only
        # as good as the drift estimate
        "interchannel_delay_ms": round((click_ch[1] - click_ch[0]) / fs * 1000, 4),
        "interchannel_delay_sweep_ms": round((sweeps["R"]["arrival"] - sweeps["L"]["arrival"]
                                        - (seg["sweep_R"]["start"] - seg["sweep_L"]["start"]) * scale) / fs * 1000, 4),
        "drift_ppm": None if drift is None else round(drift, 1),
        "drift_applied": bool(applied),
        "channels": channels,
        "response": resp,
    }


def deviation(res: dict, ref: dict) -> dict:
    """DSP effect = result minus reference (both curves normalised to 1 kHz), plus level/polarity/delay deltas."""
    out = {"freqs": res["response"]["freqs"]}
    for name in CH:
        out[f"{name}_db"] = [round(a - b, 2) for a, b in zip(res["response"][f"{name}_db"], ref["response"][f"{name}_db"])]
        r, f = res["channels"][name], ref["channels"][name]
        out[name] = {
            "gain_1k_delta_db": round(r["gain_1k_db"] - f["gain_1k_db"], 2),
            "polarity_inverted_vs_ref": r["polarity"] != f["polarity"],
            "delay_vs_click_delta_ms": round(r["delay_vs_click_ms"] - f["delay_vs_click_ms"], 3),
        }
    out["interchannel_delay_delta_ms"] = round(res["interchannel_delay_ms"] - ref["interchannel_delay_ms"], 4)
    return out


def format_report(res: dict, dev: dict | None) -> str:
    L = []
    i = res.get("input")
    if i:
        L.append(f"input: {i['fs']} Hz, {i['bits']}-bit container, peak {i['peak_dbfs']} dBFS" + ("  *** CLIPPED: lower the level ***" if i["clipped"] else ""))
    if res.get("channels_swapped"):
        L.append("NOTE: L and R are swapped in the loop (the L sweep arrived on the second capture channel); corrected for the figures below")
    L.append(f"click at {res['click_time_s']:.4f} s into the recording; drift {res['drift_ppm']} ppm"
             f" ({'corrected' if res['drift_applied'] else 'ignored'})")
    L.append(f"inter-channel delay (R-L, from click): {res['interchannel_delay_ms']:+.4f} ms (from sweeps: {res['interchannel_delay_sweep_ms']:+.4f} ms)")
    hdr = f"{'':>34}{'L':>12}{'R':>12}"
    L.append(hdr)
    rows = [("1 kHz tone level (dBFS)", "tone_level_dbfs"), ("gain at 1 kHz, tone (dB)", "gain_1k_db"),
            ("gain at 1 kHz, sweep (dB)", "sweep_gain_1k_db"), ("THD+N (dB)", "thdn_db"), ("THD+N (%)", "thdn_percent"),
            ("noise floor 20-20k (dBFS)", "noise_floor_dbfs"), ("polarity", "polarity"),
            ("sweep vs click delay (ms)", "delay_vs_click_ms"),
            ("crosstalk into ch @1k (dB)", "crosstalk_in_db_1k"), ("crosstalk into ch worst 100-10k (dB)", "crosstalk_in_worst_100_10k_db")]
    for label, key in rows:
        L.append(f"{label:>34}" + "".join(f"{str(res['channels'][n][key]):>12}" for n in CH))
    L.append("")
    cols = ["Hz", "L dB", "R dB"] + (["L dev", "R dev"] if dev else [])
    L.append("".join(f"{c:>9}" for c in cols))
    for i, f in enumerate(res["response"]["freqs"]):
        row = [f"{f:g}", f"{res['response']['L_db'][i]:+.2f}", f"{res['response']['R_db'][i]:+.2f}"]
        if dev:
            row += [f"{dev['L_db'][i]:+.2f}", f"{dev['R_db'][i]:+.2f}"]
        L.append("".join(f"{c:>9}" for c in row))
    if dev:
        L.append("")
        for n in CH:
            d = dev[n]
            L.append(f"vs ref {n}: gain@1k {d['gain_1k_delta_db']:+.2f} dB, polarity {'INVERTED' if d['polarity_inverted_vs_ref'] else 'same'}, "
                     f"sweep-vs-click delay {d['delay_vs_click_delta_ms']:+.3f} ms")
        L.append(f"vs ref inter-channel delay change {dev['interchannel_delay_delta_ms']:+.4f} ms")
    return "\n".join(L)


def plot(res: dict, dev: dict | None, path: str) -> bool:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib not installed: no plot", file=sys.stderr)
        return False
    f = res["response"]["freqs"]
    fig, ax = plt.subplots(2 if dev else 1, 1, figsize=(9, 7 if dev else 4.5), sharex=True, squeeze=False)
    a = ax[0][0]
    for n in CH:
        a.semilogx(f, res["response"][f"{n}_db"], marker="o", ms=3, label=n)
    a.set_ylabel("dB re 1 kHz")
    a.set_title("Response (1/6 oct smoothed)")
    a.grid(True, which="both", alpha=.3)
    a.legend()
    if dev:
        b = ax[1][0]
        for n in CH:
            b.semilogx(f, dev[f"{n}_db"], marker="o", ms=3, label=f"{n} - ref")
        b.set_ylabel("dB vs reference")
        b.grid(True, which="both", alpha=.3)
        b.legend()
    ax[-1][0].set_xlabel("Hz")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("wav")
    ap.add_argument("--plan", required=True)
    ap.add_argument("--ref", help="result.json of a flat/bypass reference run")
    ap.add_argument("--out", help="write the result JSON here")
    ap.add_argument("--plot", help="PNG (needs matplotlib)")
    a = ap.parse_args(argv)
    plan = json.loads(Path(a.plan).read_text())
    rec, fs, bits = gen.read_wav_info(a.wav)
    res = analyse(rec, fs, plan, bits)
    dev = deviation(res, json.loads(Path(a.ref).read_text())) if a.ref else None
    if dev:
        res["deviation"] = dev
    print(format_report(res, dev))
    if a.out:
        Path(a.out).write_text(json.dumps(res, indent=1))
    if a.plot:
        plot(res, dev, a.plot)
    return 0


if __name__ == "__main__":
    sys.exit(main())
