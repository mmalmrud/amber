#!/usr/bin/env python3
"""Click latency through the main chain, captured on the Behringer UCA line in (run ON the Pi with ~/amber/.venv/bin/python).

    click_latency.py LABEL [N=20] [--gain-db -10] [--capture hw:CARD=CODEC,DEV=0]

Each repetition: start `arecord` on the UCA (the bench wires the panel's headphone out to its line in), wait 0.8 s, then play a short
tone burst with `pw-play` into PipeWire's default sink (the main chain: PipeWire -> Loopback -> CamillaDSP -> primary card, via the
output bridge when extras run), and find the burst in the recording. Result per run: onset in the recording minus the time between the
two process spawns. That number contains the chain latency PLUS the (roughly constant, not separately known) process start-up
times of pw-play and arecord, so ONLY DIFFERENCES between labels run with this same script are meaningful (e.g. extras off vs on);
absolute latency comes from ALSA delay readings (see docs/spikes/outputs-spike.md, section 12). Prints mean, std and the median
of N runs, as JSON on the last line.
"""
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import wave

import numpy as np

RATE = 44100
CAP_RATE = 48000


def burst_wav(path, gain_db):
    n = int(RATE * 0.004)
    t = np.arange(n) / RATE
    sig = np.sin(2 * np.pi * 2000 * t) * np.hanning(n) * 10 ** (gain_db / 20)
    pcm = np.zeros((int(RATE * 0.3), 2), dtype=np.int16)
    pcm[:n, :] = (sig * 32767).astype(np.int16)[:, None]
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())


def onset_s(path):
    with wave.open(path, "rb") as w:
        raw = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).reshape(-1, w.getnchannels()).astype(float)
    env = np.abs(raw).max(axis=1)
    k = int(0.002 * CAP_RATE)
    env = np.convolve(env, np.ones(k) / k, mode="same")           # 2 ms smoothing
    floor = np.median(env[: int(0.5 * CAP_RATE)])
    peak = env.max()
    if peak < floor * 6 + 20:
        return None, peak, floor
    idx = int(np.argmax(env > floor + 0.5 * (peak - floor)))
    return idx / CAP_RATE, peak, floor


def one(wav, cap):
    fd, rec = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    t0 = time.monotonic()
    p = subprocess.Popen(["arecord", "-q", "-D", cap, "-f", "S16_LE", "-r", str(CAP_RATE), "-c", "2", "-d", "3", rec])
    time.sleep(0.8)
    tp = time.monotonic()
    subprocess.run(["pw-play", wav], check=False)
    p.wait()
    try:
        on, peak, floor = onset_s(rec)
    finally:
        os.unlink(rec)
    return None if on is None else on - (tp - t0), peak


if __name__ == "__main__":
    a = sys.argv[1:]
    label, n, gain, cap = a[0], 20, -10.0, "hw:CARD=CODEC,DEV=0"
    rest = a[1:]
    if rest and not rest[0].startswith("--"):
        n = int(rest.pop(0))
    while rest:
        k = rest.pop(0)
        if k == "--gain-db":
            gain = float(rest.pop(0))
        elif k == "--capture":
            cap = rest.pop(0)
    fd, wav = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    burst_wav(wav, gain)
    res, peaks = [], []
    for i in range(n):
        r = one(wav, cap)
        if r[0] is not None:
            res.append(r[0] * 1000)
        peaks.append(r[1])
        time.sleep(0.3)
    out = {"label": label, "n_ok": len(res), "n": n, "peak": int(max(peaks)),
           "ms": [round(x, 1) for x in res]}
    if len(res) > 1:
        out.update(mean_ms=round(statistics.mean(res), 1), std_ms=round(statistics.stdev(res), 1), median_ms=round(statistics.median(res), 1))
    print(json.dumps(out))
    os.unlink(wav)
