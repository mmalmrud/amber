#!/usr/bin/env python3
"""Sample the main CamillaDSP and the output bridges while music plays (run ON the Pi, e.g. with ~/amber/.venv/bin/python).

    bridge_soak.py DURATION_S OUT.csv [--ports 1234,1241,1242] [--interval 5]

Every INTERVAL seconds one CSV row per port: processing load, buffer level, rate adjust, and the CPU % / scheduling class of the process
that owns the port. Underruns are NOT sampled here: count them from the journal over the same window (see `count_events` below, or
`bridge_soak.py --count SINCE UNTIL`), together with `pw-top -b -n 2` ERR deltas for PipeWire.
"""
import asyncio
import json
import os
import subprocess
import sys
import time

import aiohttp

CMDS = ("GetProcessingLoad", "GetBufferLevel", "GetRateAdjust")


def owner_pid(port):
    out = subprocess.run(["ss", "-ltnpH", f"sport = :{port}"], capture_output=True, text=True).stdout
    i = out.find("pid=")
    return int(out[i + 4:].split(",")[0]) if i >= 0 else None


def cpu_ticks(pid):
    try:
        f = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
        return int(f[11]) + int(f[12])
    except OSError:
        return None


def sched(pid):
    try:
        out = subprocess.run(["chrt", "-p", str(pid)], capture_output=True, text=True).stdout.split("\n")[0]
        return out.rsplit(" ", 1)[1].replace("SCHED_", "")
    except (OSError, IndexError):
        return "?"


async def query(sess, port, cmd):
    try:
        async with sess.ws_connect(f"http://127.0.0.1:{port}", timeout=3) as ws:
            await ws.send_str(json.dumps(cmd))
            msg = json.loads((await asyncio.wait_for(ws.receive(), 3)).data)
            return msg[cmd].get("value")
    except Exception:
        return None


def count_events(since, until):
    """Underruns from the journal: {unit: [timestamps]}; since/until are `journalctl` time strings."""
    res = {}
    for unit in ("camilladsp", "amber-bridge@*"):
        out = subprocess.run(["journalctl", "-u", unit, "--since", since, "--until", until, "-o", "short-iso", "--no-pager"],
                             capture_output=True, text=True).stdout
        for line in out.splitlines():
            if "underrun" in line or " ERROR " in line:
                res.setdefault(unit, []).append(line.split(" ", 1)[0] + " " + line.split("] ", 1)[-1])
    return res


async def main(duration, outpath, ports, interval):
    hz = os.sysconf("SC_CLK_TCK")
    last = {}
    t_end = time.time() + duration
    with open(outpath, "w") as out:
        out.write("t,port,pid,sched,load,buffer,rate_adjust,cpu_pct\n")
        async with aiohttp.ClientSession() as sess:
            while time.time() < t_end:
                t0 = time.time()
                for port in ports:
                    pid = owner_pid(port)
                    vals = [await query(sess, port, c) for c in CMDS]
                    tk = cpu_ticks(pid) if pid else None
                    cpu = ""
                    if tk is not None and port in last and last[port][1] == pid:
                        cpu = f"{(tk - last[port][0]) / hz / (t0 - last[port][2]) * 100:.1f}"
                    if tk is not None:
                        last[port] = (tk, pid, t0)
                    out.write(f"{time.strftime('%H:%M:%S', time.localtime(t0))},{port},{pid},{sched(pid) if pid else ''},"
                              + ",".join("" if v is None else str(v) for v in vals) + f",{cpu}\n")
                out.flush()
                await asyncio.sleep(max(0, interval - (time.time() - t0)))


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "--count":
        print(json.dumps(count_events(a[1], a[2]), indent=1))
        sys.exit()
    ports = [1234, 1241, 1242]
    interval = 5
    if "--ports" in a:
        i = a.index("--ports")
        ports = [int(p) for p in a[i + 1].split(",")]
        del a[i:i + 2]
    if "--interval" in a:
        i = a.index("--interval")
        interval = float(a[i + 1])
        del a[i:i + 2]
    asyncio.run(main(float(a[0]), a[1], ports, interval))
