"""Room-correction maths: log sweep and its deconvolution, response smoothing, microphone calibration files,
position averaging, target curves, the PEQ fit and its guard rails. numpy only (no scipy: the Pi's venv has numpy).

Everything here is pure: arrays in, arrays out. The wizard (backend/roomcorr.py) drives it; tools/measure/gen.py
reuses sweep() and inverse_filter() so the generator and the analysis can never disagree.

Conventions: frequencies in Hz, levels in dB, `grid` = the 1/24-octave log grid below (20 Hz .. 20 kHz). A "response"
is dB relative to the digital level that was played (so it includes the whole chain: DSP, DAC, amp, speaker, room, mic).
Responses are always compared after normalising to their mean level over REF_BAND, so absolute gain never matters.
"""
from __future__ import annotations

import math
import re
from typing import Any

import numpy as np

from amber import camilla_gen

FS = 48000
F1, F2 = 20.0, 20000.0
FADE_S = 0.005
REF_BAND = (200.0, 4000.0)        # where the level of a response is read (above the room's modal region)
GRID_PER_OCT = 24

# ---- guard rails (the wizard's limits; settings can only make boost/range tighter or looser inside these)
MAX_BANDS = 10
MAX_CUT_DB = 12.0
MAX_BOOST_HARD_DB = 6.0           # no setting may exceed this
MAX_TOTAL_GAIN_DB = 0.0           # the whole correction chain never amplifies above this (a preamp cut makes sure)
Q_MIN, Q_MAX = 0.5, 10.0
BOOST_Q_MAX = 2.0                 # a dip narrower than this (measured at half depth in dB, about a third of its biquad Q) is a null: position specific, never boosted
OUTLIER_DB = 5.0                  # rms difference (over the correction range) that flags a position


def db(x: float) -> float:
    return 10 ** (x / 20)


def to_db(x, floor: float = 1e-12):
    return 20 * np.log10(np.maximum(np.abs(x), floor))


def log_grid(per_oct: int = GRID_PER_OCT, f1: float = F1, f2: float = F2) -> np.ndarray:
    n = int(round(math.log2(f2 / f1) * per_oct)) + 1
    return f1 * 2.0 ** (np.arange(n) / per_oct)


GRID = log_grid()


# ------------------------------------------------------------------ sweep and deconvolution

def sweep(length_s: float, fs: int = FS, f1: float = F1, f2: float = F2, level_db: float = -12.0) -> np.ndarray:
    """Farina exponential sweep with short raised-cosine fades (peak amplitude 10**(level_db/20))."""
    n = int(round(length_s * fs))
    t = np.arange(n) / fs
    T = n / fs
    k = math.log(f2 / f1)
    x = np.sin(2 * np.pi * f1 * T / k * (np.exp(t * k / T) - 1))
    nf = int(FADE_S * fs)
    w = 0.5 - 0.5 * np.cos(np.pi * np.arange(nf) / nf)
    x[:nf] *= w
    x[-nf:] *= w[::-1]
    return x * db(level_db)


def inverse_filter(length_s: float, fs: int = FS, f1: float = F1, f2: float = F2) -> np.ndarray:
    """Time-reversed sweep with a -6 dB/octave envelope (so that sweep (*) inverse is a band-limited impulse)."""
    n = int(round(length_s * fs))
    t = np.arange(n) / fs
    T = n / fs
    k = math.log(f2 / f1)
    x = np.sin(2 * np.pi * f1 * T / k * (np.exp(t * k / T) - 1))
    return x[::-1] * np.exp(-t * k / T)


def fft_convolve(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    n = len(a) + len(b) - 1
    nfft = 1 << (n - 1).bit_length()
    return np.fft.irfft(np.fft.rfft(a, nfft) * np.fft.rfft(b, nfft), nfft)[:n]


IR_PRE_S, IR_POST_S, IR_FADE_S = 0.002, 0.40, 0.08


def crop_ir(conv: np.ndarray, peak: int, fs: int, pre_s: float, post_s: float, fade_s: float) -> np.ndarray:
    """The part of a deconvolved sweep around its peak, with a raised-cosine fade-out (shared with tools/measure/analyze.py)."""
    x = conv[max(0, peak - int(pre_s * fs)):min(len(conv), peak + int(post_s * fs))].copy()
    nf = min(int(fade_s * fs), len(x) // 2)
    if nf:
        x[-nf:] *= 0.5 + 0.5 * np.cos(np.pi * np.arange(nf) / nf)
    return x


def impulse_response(rec: np.ndarray, fs: int, sweep_s: float, level_db: float, *, f1: float = F1, f2: float = F2) -> dict:
    """Deconvolve a recording of the sweep. -> {"ir": the cropped impulse response normalised so that its magnitude is the
    transfer gain relative to the digital level played, "delay_s", "peak_dbfs" of the recording, "noise_dbfs" (rms of the
    first quarter second of the recording: the sweep has not started), "snr_db" (IR peak against the rms of the deconvolved
    noise after the IR), "clipped" (the recording touched full scale)}. The recording start does not have to be known."""
    rec = np.asarray(rec, dtype=float)
    inv = inverse_filter(sweep_s, fs, f1, f2)
    ideal = fft_convolve(sweep(sweep_s, fs, f1, f2, level_db), inv)
    ref_peak = float(np.max(np.abs(ideal)))
    ideal_at = int(np.argmax(np.abs(ideal)))
    conv = fft_convolve(rec, inv)
    p = int(np.argmax(np.abs(conv)))
    ir = crop_ir(conv, p, fs, IR_PRE_S, IR_POST_S, IR_FADE_S) / ref_peak
    n_from = p + int(IR_POST_S * fs) + int(0.05 * fs)
    noise = conv[n_from:n_from + int(0.5 * fs)]
    noise_rms = float(np.sqrt(np.mean(noise ** 2))) if len(noise) > 100 else 0.0
    snr = float(20 * math.log10(abs(conv[p]) / noise_rms)) if noise_rms > 0 else 120.0
    head = rec[: int(0.25 * fs)]
    return {
        "ir": ir, "delay_s": (p - ideal_at) / fs, "snr_db": snr,
        "peak_dbfs": float(to_db(np.max(np.abs(rec)))) if len(rec) else -120.0,
        "noise_dbfs": float(to_db(np.sqrt(np.mean(head ** 2)))) if len(head) else -120.0,
        "clipped": bool(len(rec) and np.max(np.abs(rec)) >= 0.999),
    }


def smoothed_response(ir: np.ndarray, fs: int, grid: np.ndarray = GRID, frac: float = 6.0) -> np.ndarray:
    """Magnitude (dB) of the impulse response on `grid`, power-averaged over +-1/(2*frac) octave around each point."""
    nfft = 1 << 17
    pw = np.abs(np.fft.rfft(ir, nfft)) ** 2
    cs = np.concatenate([[0.0], np.cumsum(pw)])
    df = fs / nfft
    lo = np.clip(np.floor(grid * 2 ** (-0.5 / frac) / df).astype(int), 0, len(pw) - 1)
    hi = np.clip(np.ceil(grid * 2 ** (0.5 / frac) / df).astype(int), lo + 1, len(pw))
    return 10 * np.log10(np.maximum((cs[hi] - cs[lo]) / (hi - lo), 1e-24))


# ------------------------------------------------------------------ microphone calibration file

class CalError(ValueError):
    """The calibration file is not usable; the message says why (shown on the panel)."""


CAL_MAX_BYTES = 200 * 1024
CAL_DB_LIMIT = 30.0
_HEADER = re.compile(r"sens\s*factor\s*=\s*(-?[\d.]+)\s*db", re.I)
_AGAIN = re.compile(r"again\s*=\s*(-?[\d.]+)\s*db", re.I)
_SERNO = re.compile(r"ser(?:no|ial)\s*[:=]?\s*([A-Za-z0-9]+)", re.I)


def parse_cal(data: bytes | str) -> dict:
    """miniDSP / UMIK style file: an optional header line `"Sens Factor =-1.378dB, AGain =18dB, SERNO: 7012345"`, then rows
    `frequency  correction_dB` (space, tab or comma separated). Lines starting with * # ; are comments.
    -> {"serial", "sens_factor_db", "again_db", "freqs", "db", "f_lo", "f_hi"}; CalError with a reason otherwise."""
    if isinstance(data, bytes):
        if len(data) > CAL_MAX_BYTES:
            raise CalError("FILE TOO LARGE (MAX 200 KB)")
        if b"\x00" in data:
            raise CalError("NOT A TEXT FILE")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("latin-1")
    else:
        text = data
    serial = sens = again = None
    rows: list[tuple[float, float]] = []
    for raw in text.splitlines():
        line = raw.strip().strip('"').strip()
        if not line:
            continue
        comment = line[0] in "*#;"
        if comment:
            line = line.lstrip("*#; ")
        if not rows and (m := _HEADER.search(line)):
            sens = float(m.group(1))
            if (g := _AGAIN.search(line)):
                again = float(g.group(1))
            if (s := _SERNO.search(line)):
                serial = s.group(1)
            continue
        if comment:
            continue
        parts = re.split(r"[\s,;]+", line)
        try:
            f, v = float(parts[0]), float(parts[1])
        except (ValueError, IndexError):
            if rows:
                raise CalError(f"BAD LINE: {raw.strip()[:30]}")
            if serial is None and (s := _SERNO.search(line)):
                serial = s.group(1)
            continue                                  # free text before the data
        if not (math.isfinite(f) and math.isfinite(v)):
            raise CalError("BAD NUMBER IN FILE")
        rows.append((f, v))
    if len(rows) < 10:
        raise CalError("NO FREQUENCY / DB TABLE FOUND")
    freqs = np.array([r[0] for r in rows])
    vals = np.array([r[1] for r in rows])
    if np.any(freqs <= 0) or np.any(np.diff(freqs) <= 0):
        raise CalError("FREQUENCIES MUST INCREASE")
    if freqs[0] > 30 or freqs[-1] < 15000:
        raise CalError(f"MUST COVER 20 HZ - 20 KHZ (FILE: {freqs[0]:g} - {freqs[-1]:g} HZ)")
    if np.max(np.abs(vals)) > CAL_DB_LIMIT:
        raise CalError(f"CORRECTION OUT OF RANGE (+-{CAL_DB_LIMIT:g} DB)")
    return {"serial": serial, "sens_factor_db": sens, "again_db": again, "freqs": freqs, "db": vals,
            "f_lo": float(freqs[0]), "f_hi": float(freqs[-1])}


def cal_on_grid(cal: dict | None, grid: np.ndarray = GRID) -> np.ndarray:
    """The microphone's deviation (dB) on `grid`, interpolated on log frequency; flat outside the file's range."""
    if not cal:
        return np.zeros(len(grid))
    return np.interp(np.log(grid), np.log(cal["freqs"]), cal["db"])


# ------------------------------------------------------------------ levels, averaging, targets

def ref_mask(grid: np.ndarray = GRID) -> np.ndarray:
    return (grid >= REF_BAND[0]) & (grid <= REF_BAND[1])


def normalise(resp: np.ndarray, grid: np.ndarray = GRID) -> np.ndarray:
    """Shift so that the mean over REF_BAND is 0 dB."""
    return resp - float(np.mean(resp[ref_mask(grid)]))


def average_positions(responses: list[np.ndarray], grid: np.ndarray = GRID, *, lo_hz: float = 25.0, hi_hz: float = 300.0,
                      groups: list | None = None) -> dict:
    """Average the magnitude responses of several mic positions (power average, each normalised to its own reference level:
    distance changes the level but not the room's shape). Impulse responses are never averaged (phase differs per position).
    -> {"avg": dB array, "dev": rms deviation per position over [lo_hz, hi_hz], "outliers": [indices]}."""
    if not responses:
        raise ValueError("no responses")
    norm = [normalise(np.asarray(r, float), grid) for r in responses]
    avg = 10 * np.log10(np.mean([10 ** (r / 10) for r in norm], axis=0))
    avg = normalise(avg, grid)
    band = (grid >= lo_hz) & (grid <= hi_hz)
    dev = []
    for i, r in enumerate(norm):                      # against the average of all the OTHER measurements: an outlier cannot hide in its own mean
        others = [x for j, x in enumerate(norm) if (groups[j] != groups[i] if groups else j != i)]   # `groups`: the measurements of one position (L and R) are not independent
        ref = normalise(10 * np.log10(np.mean([10 ** (x / 10) for x in others], axis=0)), grid) if others else avg
        dev.append(float(np.sqrt(np.mean((r[band] - ref[band]) ** 2))))
    outliers = [i for i, d in enumerate(dev) if len(norm) >= 3 and d > OUTLIER_DB]
    return {"avg": avg, "dev": dev, "outliers": outliers}


def _shelf(grid: np.ndarray, gain_db: float, f0: float) -> np.ndarray:
    return gain_db / (1.0 + (grid / f0) ** 4)


TARGETS = {
    "flat": lambda g: np.zeros(len(g)),
    "warm": lambda g: _shelf(g, 2.0, 100.0),
    "harman": lambda g: _shelf(g, 4.0, 80.0),
}


def target_curve(name: str, grid: np.ndarray = GRID) -> np.ndarray:
    if name not in TARGETS:
        raise ValueError(f"unknown target curve {name!r}")
    t = np.asarray(TARGETS[name](grid), float)
    return t - float(np.mean(t[ref_mask(grid)]))


# ------------------------------------------------------------------ PEQ

def peq_response(grid: np.ndarray, freq: float, q: float, gain: float, fs: int = FS) -> np.ndarray:
    """Magnitude (dB) of one RBJ peaking biquad (the same coefficients CamillaDSP uses) on `grid`."""
    b0, b1, b2, a1, a2 = camilla_gen._biquad_coeffs({"type": "Peaking", "freq": freq, "gain": gain, "q": q}, fs)
    z1 = np.exp(-1j * 2 * np.pi * grid / fs)
    z2 = z1 * z1
    return 20 * np.log10(np.abs((b0 + b1 * z1 + b2 * z2) / (1 + a1 * z1 + a2 * z2)))


def composite(bands: list[dict], grid: np.ndarray = GRID, fs: int = FS) -> np.ndarray:
    out = np.zeros(len(grid))
    for b in bands:
        out += peq_response(grid, b["freq"], b["q"], b["gain"], fs)
    return out


def _q_from_octaves(bw_oct: float) -> float:
    return 1.0 / (2.0 * math.sinh(math.log(2) / 2.0 * max(bw_oct, 0.05)))


def fit_peq(grid: np.ndarray, measured: np.ndarray, target: np.ndarray, *, min_hz: float = 25.0, max_hz: float = 300.0,
            max_boost_db: float = 3.0, max_cut_db: float = MAX_CUT_DB, max_bands: int = 8, tol_db: float = 1.0,
            fs: int = FS) -> dict:
    """Greedy parametric-EQ fit of `measured` (dB, normalised) onto `target`, only inside [min_hz, max_hz].
    Each round takes the largest remaining deviation, sizes a peaking filter from the width of that deviation, and subtracts
    its response. Cuts of peaks come first (a boost counts 0.7); a boost never goes into a narrow dip (BOOST_Q_MAX: nulls are
    position specific). -> {"bands": [{"freq","q","gain"}], "preamp_db": <= 0, "corrected": dB array (without preamp)}"""
    mmax = min(max_boost_db, MAX_BOOST_HARD_DB)
    resid = np.asarray(measured, float) - np.asarray(target, float)
    mask = (grid >= min_hz) & (grid <= max_hz)
    allowed = mask.copy()
    bands: list[dict] = []
    for _ in range(min(max_bands, MAX_BANDS)):
        r = np.where(allowed, resid, 0.0)
        score = np.where(r > 0, r, -r * 0.7)
        i = int(np.argmax(score))
        if score[i] < tol_db:
            break
        sign = 1 if r[i] > 0 else -1
        half = abs(resid[i]) / 2
        lo = hi = i
        while lo > 0 and np.sign(resid[lo - 1]) == sign and abs(resid[lo - 1]) > half:
            lo -= 1
        while hi < len(grid) - 1 and np.sign(resid[hi + 1]) == sign and abs(resid[hi + 1]) > half:
            hi += 1
        bw = math.log2(grid[min(hi + 1, len(grid) - 1)] / grid[max(lo - 1, 0)])
        q = min(max(_q_from_octaves(bw), Q_MIN), Q_MAX)
        gain = -float(resid[i])
        if gain > 0:
            if q > BOOST_Q_MAX or mmax <= 0:
                allowed[max(lo - 1, 0):hi + 2] = False       # a null: leave it alone
                continue
            gain = min(gain, mmax)
        else:
            gain = max(gain, -max_cut_db)
        band = {"freq": round(float(grid[i]), 1), "q": round(q, 2), "gain": round(gain, 1)}
        if abs(band["gain"]) < 0.3:
            break
        resp = peq_response(grid, band["freq"], band["q"], band["gain"], fs)
        if np.sum(np.abs(resid + resp) * mask) >= np.sum(np.abs(resid) * mask):
            allowed[max(lo - 1, 0):hi + 2] = False           # no better: do not keep it
            continue
        resid = resid + resp
        bands.append(band)
    # refine: with frequency and Q fixed, re-solve each gain by least squares over the correction range (a few sweeps)
    base = np.asarray(measured, float) - np.asarray(target, float)
    for _ in range(3):
        for k, band in enumerate(bands):
            others = base + composite([b for j, b in enumerate(bands) if j != k], grid, fs)
            unit = peq_response(grid, band["freq"], band["q"], 1.0, fs)
            den = float(np.sum((unit * mask) ** 2))
            if den <= 0:
                continue
            g = -float(np.sum(others * unit * mask)) / den
            g = min(max(g, -max_cut_db), mmax if band["q"] <= BOOST_Q_MAX else 0.0)
            band["gain"] = round(g, 1)
    bands = [b for b in bands if abs(b["gain"]) >= 0.3]
    comp = composite(bands, grid, fs)
    preamp = -max(0.0, float(np.max(comp)) - MAX_TOTAL_GAIN_DB)
    return {"bands": bands, "preamp_db": round(preamp - 0.05, 1) if preamp < 0 else 0.0,
            "corrected": np.asarray(measured, float) + comp}


class GuardError(ValueError):
    pass


def guard_issues(bands: list[dict], preamp_db: float, *, min_hz: float, max_hz: float, max_boost_db: float,
                 grid: np.ndarray = GRID, fs: int = FS) -> list[str]:
    """Every rule the wizard enforces, checked independently of the fit (also run again just before saving)."""
    issues = []
    if len(bands) > MAX_BANDS:
        issues.append(f"MORE THAN {MAX_BANDS} BANDS")
    boost_cap = min(max_boost_db, MAX_BOOST_HARD_DB)
    for b in bands:
        if not (min_hz - 0.5 <= b["freq"] <= max_hz + 0.5):
            issues.append(f"BAND {b['freq']:g} HZ OUTSIDE {min_hz:g}-{max_hz:g} HZ")
        if b["gain"] > boost_cap + 1e-6:
            issues.append(f"BOOST {b['gain']:g} DB ABOVE THE {boost_cap:g} DB LIMIT")
        if b["gain"] < -MAX_CUT_DB - 1e-6:
            issues.append(f"CUT {b['gain']:g} DB BEYOND {MAX_CUT_DB:g} DB")
        if not (Q_MIN - 1e-6 <= b["q"] <= Q_MAX + 1e-6):
            issues.append(f"Q {b['q']:g} OUT OF RANGE")
        if b["gain"] > 0 and b["q"] > BOOST_Q_MAX + 1e-6:
            issues.append(f"NARROW BOOST AT {b['freq']:g} HZ")
    if preamp_db > 0:
        issues.append("PREAMP MUST NOT BOOST")
    peak = float(np.max(composite(bands, grid, fs))) + preamp_db if bands else preamp_db
    if peak > MAX_TOTAL_GAIN_DB + 0.1:
        issues.append(f"TOTAL GAIN +{peak:.1f} DB ABOVE THE {MAX_TOTAL_GAIN_DB:g} DB LIMIT")
    return issues


def camilla_filters(bands: list[dict], preamp_db: float) -> list[dict]:
    """The filter definitions data/room-correction/<mode>.json holds for camilla_gen (an optional preamp first)."""
    out = []
    if preamp_db < -0.05:
        out.append({"type": "Gain", "parameters": {"gain": float(preamp_db), "scale": "dB", "inverted": False}})
    for b in bands:
        out.append({"type": "Biquad", "parameters": {"type": "Peaking", "freq": b["freq"], "q": b["q"], "gain": b["gain"]}})
    return out


def bands_from_filters(filters: list[dict]) -> tuple[list[dict], float]:
    """Inverse of camilla_filters (for status, undo and the guard re-check)."""
    bands, pre = [], 0.0
    for f in filters or []:
        p = f.get("parameters", {})
        if f.get("type") == "Gain":
            pre += float(p.get("gain", 0.0))
        elif f.get("type") == "Biquad" and p.get("type") == "Peaking":
            bands.append({"freq": float(p["freq"]), "q": float(p["q"]), "gain": float(p["gain"])})
    return bands, pre


def level_match_db(bands: list[dict], preamp_db: float, grid: np.ndarray = GRID, fs: int = FS) -> float:
    """Mean gain of the whole correction over REF_BAND: how much louder (+) or quieter (-) A (corrected) is than B (bypassed)."""
    return float(np.mean((composite(bands, grid, fs) + preamp_db)[ref_mask(grid)]))


def design(responses: list[np.ndarray], *, cal: dict | None = None, target: str = "flat", min_hz: float = 25.0, max_hz: float = 300.0,
           max_boost_db: float = 3.0, max_bands: int = 8, grid: np.ndarray = GRID, fs: int = FS,
           groups: list | None = None) -> dict:
    """responses: per measurement a raw response on `grid` (dB, mic not yet calibrated). The mic calibration is removed,
    the positions averaged, then the correction fitted. -> everything the result screen needs (plain lists, rounded)."""
    calib = cal_on_grid(cal, grid)
    resp = [np.asarray(r, float) - calib for r in responses]
    avg = average_positions(resp, grid, lo_hz=min_hz, hi_hz=max_hz, groups=groups)
    tgt = target_curve(target, grid)
    fit = fit_peq(grid, avg["avg"], tgt, min_hz=min_hz, max_hz=max_hz, max_boost_db=max_boost_db, max_bands=max_bands, fs=fs)
    issues = guard_issues(fit["bands"], fit["preamp_db"], min_hz=min_hz, max_hz=max_hz, max_boost_db=max_boost_db, grid=grid, fs=fs)
    return {"grid": grid, "measured": avg["avg"], "corrected": fit["corrected"], "target": tgt, "bands": fit["bands"],
            "preamp_db": fit["preamp_db"], "dev": avg["dev"], "outliers": avg["outliers"], "issues": issues,
            "level_match_db": level_match_db(fit["bands"], fit["preamp_db"], grid, fs)}
