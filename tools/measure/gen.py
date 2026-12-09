#!/usr/bin/env python3
"""Write the loopback test sequence (48 kHz stereo 24-bit WAV) and its JSON plan.

Sequence: 1 s silence | click (1-sample impulse, both channels) | 0.5 s silence |
log sweep 20 Hz-20 kHz at -12 dBFS on L | gap | same on R | gap | 1 kHz tone -20 dBFS (2 s, both) | 1 s silence.

    python gen.py test.wav [--plan test.json] [--sweep-seconds 5] [--gap 1.5]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

FS = 48000
F1, F2 = 20.0, 20000.0
SWEEP_DB = -12.0
TONE_DB = -20.0
TONE_HZ = 1000.0
CLICK_AMP = 0.5
FADE_S = 0.005


def db(x: float) -> float:
    return 10 ** (x / 20)


def sweep(length_s: float, fs: int = FS, f1: float = F1, f2: float = F2, level_db: float = SWEEP_DB) -> np.ndarray:
    """Farina exponential sweep with short raised-cosine fades (peak amplitude 10**(level_db/20))."""
    n = int(round(length_s * fs))
    t = np.arange(n) / fs
    T = n / fs
    k = np.log(f2 / f1)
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
    k = np.log(f2 / f1)
    x = np.sin(2 * np.pi * f1 * T / k * (np.exp(t * k / T) - 1))
    env = np.exp(-t * k / T)
    return x[::-1] * env


def build(sweep_s: float = 5.0, gap_s: float = 1.5, fs: int = FS) -> tuple[np.ndarray, dict]:
    sw = sweep(sweep_s, fs)
    n_sw = len(sw)
    gap = int(round(gap_s * fs))
    tone_n = 2 * fs
    pos = 0
    segs: dict[str, dict] = {}

    def add(name, n, chans):
        nonlocal pos
        segs[name] = {"start": pos, "end": pos + n, "channels": chans}
        pos += n

    add("silence_head", fs, [])
    add("click", 1, ["L", "R"])
    add("silence_post_click", fs // 2, [])
    add("sweep_L", n_sw, ["L"])
    add("gap1", gap, [])
    add("sweep_R", n_sw, ["R"])
    add("gap2", gap, [])
    add("tone", tone_n, ["L", "R"])
    add("silence_tail", fs, [])
    sig = np.zeros((pos, 2))
    sig[segs["click"]["start"], :] = CLICK_AMP
    sig[segs["sweep_L"]["start"]:segs["sweep_L"]["end"], 0] = sw
    sig[segs["sweep_R"]["start"]:segs["sweep_R"]["end"], 1] = sw
    s, e = segs["tone"]["start"], segs["tone"]["end"]
    tone = np.sin(2 * np.pi * TONE_HZ * np.arange(tone_n) / fs) * db(TONE_DB)
    nf = int(0.005 * fs)
    w = 0.5 - 0.5 * np.cos(np.pi * np.arange(nf) / nf)
    tone[:nf] *= w
    tone[-nf:] *= w[::-1]
    sig[s:e, :] = tone[:, None]
    plan = {
        "version": 1, "fs": fs, "total_samples": pos,
        "sweep": {"f1": F1, "f2": F2, "seconds": sweep_s, "samples": n_sw, "level_dbfs": SWEEP_DB},
        "tone": {"hz": TONE_HZ, "level_dbfs": TONE_DB},
        "click": {"index": segs["click"]["start"], "amplitude": CLICK_AMP},
        "segments": segs,
    }
    return sig, plan


def write_wav(path, data: np.ndarray, fs: int = FS) -> None:
    """24-bit PCM stereo WAV (stdlib only)."""
    import wave
    ints = np.clip(np.round(data * 8388607.0), -8388608, 8388607).astype("<i4")
    raw = ints.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(data.shape[1])
        w.setsampwidth(3)
        w.setframerate(fs)
        w.writeframes(raw)


def read_wav_info(path) -> tuple[np.ndarray, int, int]:
    """Any PCM/float WAV -> (float array [n, ch] in -1..1, rate, container bits: 16 | 32 | 64 | 8).
    16-bit (arecord -f S16_LE, the USB CODEC) and 24-bit (arrives as a 32-bit container) are both fine."""
    from scipy.io import wavfile
    fs, x = wavfile.read(str(path))
    if x.ndim == 1:
        x = x[:, None]
    bits = x.dtype.itemsize * 8
    if x.dtype == np.int16:
        x = x / 32768.0
    elif x.dtype == np.int32:
        x = x / 2147483648.0
    elif x.dtype == np.uint8:
        x = (x - 128) / 128.0
    else:
        x = x.astype(np.float64)
    return x.astype(np.float64), fs, bits


def read_wav(path) -> tuple[np.ndarray, int]:
    """Any PCM/float WAV -> (float array [n, ch] in -1..1, rate)."""
    x, fs, _ = read_wav_info(path)
    return x, fs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("wav", help="output WAV")
    ap.add_argument("--plan", help="output JSON plan (default: next to the WAV)")
    ap.add_argument("--sweep-seconds", type=float, default=5.0)
    ap.add_argument("--gap", type=float, default=1.5, help="seconds between the segments (default 1.5)")
    a = ap.parse_args(argv)
    sig, plan = build(a.sweep_seconds, a.gap)
    write_wav(a.wav, sig, plan["fs"])
    plan_path = Path(a.plan) if a.plan else Path(a.wav).with_suffix(".json")
    plan_path.write_text(json.dumps(plan, indent=1))
    print(f"{a.wav}: {plan['total_samples'] / plan['fs']:.1f} s, plan {plan_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
