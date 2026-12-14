#!/usr/bin/env python3
"""CPU of one CamillaDSP stdin bridge per resampler profile (run ON the Pi, ~/amber/.venv/bin/python; needs numpy, pyyaml).
A paced stereo 44.1 kHz noise feed (1024 frames per 23.2 ms), File playback to /dev/null, 40 s per profile, first 5 s ignored;
prints percent of one core (includes about 0.7 % base cost, see the 'none' row). Throwaway instance on port 1238, scratch config /tmp/ib/prof.yml."""
import subprocess, sys, time, os, struct, random, yaml
profiles = [("AsyncSinc","VeryFast"),("AsyncSinc","Fast"),("AsyncSinc","Balanced"),("AsyncSinc","Accurate"),("AsyncPoly","Cubic"),("none",None)]
import numpy as np
hz = os.sysconf("SC_CLK_TCK")
rng = np.random.default_rng(1)
chunk = np.clip(rng.normal(0, 3000, (1024, 2)), -32768, 32767).astype("<i2").tobytes()
for typ, prof in profiles:
    dev = {"samplerate": 44100, "chunksize": 1024, "queuelimit": 4, "enable_rate_adjust": False,
           "capture": {"type": "Stdin", "channels": 2, "format": "S16LE"},
           "playback": {"type": "File", "channels": 2, "filename": "/dev/null", "format": "S16LE"}}
    if typ == "AsyncSinc": dev["resampler"] = {"type": typ, "profile": prof}
    elif typ == "AsyncPoly": dev["resampler"] = {"type": typ, "interpolation": prof}
    yaml.safe_dump({"devices": dev}, open("/tmp/ib/prof.yml", "w"))
    p = subprocess.Popen(["/usr/local/bin/camilladsp", "-p", "1238", "-a", "127.0.0.1", "/tmp/ib/prof.yml"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    def ticks():
        f = open(f"/proc/{p.pid}/stat").read().rsplit(")", 1)[1].split(); return int(f[11]) + int(f[12])
    t_end0 = time.time(); n = 0; t0 = None
    while time.time() - t_end0 < 40:
        if time.time() - t_end0 > 5 and t0 is None: t0 = (time.time(), ticks())
        p.stdin.write(chunk); p.stdin.flush(); n += 1
        time.sleep(max(0, t_end0 + n * 1024 / 44100 - time.time()))
    t1 = (time.time(), ticks())
    print(f"{typ} {prof}: {(t1[1]-t0[1])/hz/(t1[0]-t0[0])*100:.2f} % of one core", flush=True)
    p.stdin.close(); p.terminate(); p.wait()
