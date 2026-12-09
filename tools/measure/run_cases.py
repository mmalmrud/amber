#!/usr/bin/env python3
"""Run the DSP measurement cases on the Pi (on-Pi rig: main chain -> test output -> USB CODEC line-in -> arecord).

    python tools/measure/run_cases.py --dry-run                      # print the plan, touch nothing
    python tools/measure/run_cases.py [--only band3_plus6 ...] [--ref results/<earlier>/flat.json]

Per case: set the DSP settings through the backend WebSocket, play ONE low-level sweep sequence (tools/measure/gen.py)
through the main chain (the PipeWire "Amber" sink -> loopback -> CamillaDSP -> test output), record the CODEC with
`arecord -D hw:CARD=CODEC,DEV=0 -f S16_LE -r 48000 -c 2` (the card is addressed by id, never by index), analyse with
analyze.py and compare against the response computed from camilla_gen's own biquad coefficients
(`camilla_gen.response_db`). All settings (and the volume) are restored at the end, also after an error or Ctrl-C.

The measured curve of a case is taken RELATIVE to the "flat" reference run of the same session (or --ref): that removes the
analog path (HDMI codec, panel amp, CODEC), so what is compared is only what the DSP did. Absolute levels survive that
(a bypass level-match case must come out at -headroom, a balance case -6 dB on one side).

This is AUDIBLE (low level): the volume is set to --volume-db and the sweep to --sweep-db; the run refuses when their sum is
above --max-total-db. Run it only when the speakers/headphones are safe to play (or the amp is off).

Cases live in tools/measure/cases.json (see load_cases for the format). Results: results/<timestamp>/<case>.{wav,json,txt}
and summary.json.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import math
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "src"))

import numpy as np  # noqa: E402
import analyze  # noqa: E402
import gen  # noqa: E402
from amber import camilla_gen  # noqa: E402

ALLOWED_SET = ("dsp.bypass", "dsp.bass_db", "dsp.treble_db", "dsp.balance_db", "output.mode")
PAIRS = ("mains", "vu", "sub", "headphones")
MODES = camilla_gen.MODES
RECORD_FS = 48000
DEFAULT_PLAYER = "pw-play --target amber_loopback {wav}"
SWEEP_S, GAP_S = 5.0, 1.5
PLAN_TIMEOUT_PAD_S = 4.0


class CaseError(ValueError):
    pass


@dataclass
class Case:
    name: str
    set: dict[str, Any] = field(default_factory=dict)        # settings.set keys (ALLOWED_SET)
    bands: dict[int, float] = field(default_factory=dict)    # 1-based band -> gain_db (freq and q stay as they are)
    preset: str | None = None                                # applied with dsp.preset AFTER the neutral state
    pair: str = "mains"
    tolerance_db: float = 0.75
    freq_range: tuple[float, float] = (40.0, 12500.0)
    ref: str = "flat"                                        # name of the reference case this one is compared with
    reference: bool = False                                  # this case IS a reference (expected 0 dB; its result is saved for --ref)
    note: str = ""


# ------------------------------------------------------------------ case parsing

def load_cases(src: Any) -> tuple[dict, list[Case]]:
    """src = path or already-parsed dict. Returns (neutral, cases).
    {"version": 1,
     "defaults": {"tolerance_db": 0.75, "pair": "mains", "freq_range": [40, 12500]},
     "neutral":  {"set": {"dsp.bypass": false, ...}, "bands": {"1": 0, ...}},     # applied before every case
     "cases": [{"name": ..., "set": {...}, "bands": {"3": 6.0}, "preset": "warm", "pair": ..., "tolerance_db": ...,
                "freq_range": [lo, hi], "ref": "flat", "reference": true, "note": "..."}]}"""
    doc = json.loads(Path(src).read_text()) if not isinstance(src, dict) else src
    if doc.get("version") != 1:
        raise CaseError("cases file: version must be 1")
    d = doc.get("defaults", {})
    neutral = doc.get("neutral") or {}
    n_set = dict(neutral.get("set", {}))
    n_bands = _bands(neutral.get("bands", {}), "neutral")
    for k, v in n_set.items():
        _check_set(k, v, "neutral")
    if not n_set and not n_bands:
        raise CaseError("cases file: a neutral state is required (all bands 0, no tone, no bypass)")
    out: list[Case] = []
    seen: set[str] = set()
    for i, raw in enumerate(doc.get("cases") or []):
        name = raw.get("name")
        if not isinstance(name, str) or not name or not all(c.isalnum() or c in "_-" for c in name):
            raise CaseError(f"case #{i + 1}: name must be letters, digits, _ or -")
        if name in seen:
            raise CaseError(f"duplicate case name {name!r}")
        seen.add(name)
        extra = set(raw) - {"name", "set", "bands", "preset", "pair", "tolerance_db", "freq_range", "ref", "reference", "note"}
        if extra:
            raise CaseError(f"case {name}: unknown fields {sorted(extra)}")
        s = dict(raw.get("set", {}))
        for k, v in s.items():
            _check_set(k, v, name)
        pair = raw.get("pair", d.get("pair", "mains"))
        if pair not in PAIRS:
            raise CaseError(f"case {name}: pair must be one of {PAIRS}")
        rng = raw.get("freq_range", d.get("freq_range", [40, 12500]))
        if not (isinstance(rng, list) and len(rng) == 2 and 0 < rng[0] < rng[1] <= 24000):
            raise CaseError(f"case {name}: freq_range must be [lo, hi] in Hz")
        tol = raw.get("tolerance_db", d.get("tolerance_db", 0.75))
        if not isinstance(tol, (int, float)) or tol <= 0:
            raise CaseError(f"case {name}: tolerance_db must be > 0")
        preset = raw.get("preset")
        if preset is not None and not isinstance(preset, str):
            raise CaseError(f"case {name}: preset must be a name")
        out.append(Case(name=name, set=s, bands=_bands(raw.get("bands", {}), name), preset=preset, pair=pair,
                        tolerance_db=float(tol), freq_range=(float(rng[0]), float(rng[1])), ref=raw.get("ref", "flat"),
                        reference=bool(raw.get("reference", False)), note=str(raw.get("note", ""))))
    if not out:
        raise CaseError("no cases")
    refs = {c.name for c in out if c.reference}
    for c in out:
        if c.ref != c.name and c.ref not in refs and not c.reference and c.ref != "flat":
            raise CaseError(f"case {c.name}: ref {c.ref!r} is not a reference case")
    return {"set": n_set, "bands": n_bands}, out


def _check_set(k: str, v: Any, who: str) -> None:
    if k not in ALLOWED_SET:
        raise CaseError(f"case {who}: cannot set {k!r} (allowed: {', '.join(ALLOWED_SET)})")
    if k == "dsp.bypass" and not isinstance(v, bool):
        raise CaseError(f"case {who}: dsp.bypass must be true/false")
    if k == "output.mode" and v not in MODES:
        raise CaseError(f"case {who}: output.mode must be one of {MODES}")
    if k not in ("dsp.bypass", "output.mode") and (isinstance(v, bool) or not isinstance(v, (int, float)) or abs(v) > 12):
        raise CaseError(f"case {who}: {k} must be a number within +-12")


def _bands(raw: dict, who: str) -> dict[int, float]:
    out = {}
    for k, v in (raw or {}).items():
        try:
            i = int(k)
        except (TypeError, ValueError):
            raise CaseError(f"case {who}: band index {k!r} is not a number") from None
        if not 1 <= i <= 5:
            raise CaseError(f"case {who}: band index must be 1..5")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or abs(v) > 12:
            raise CaseError(f"case {who}: band gain must be a number within +-12 dB")
        out[i] = float(v)
    return out


# ------------------------------------------------------------------ what a case does to the settings

def commands_for(case: Case, neutral: dict, bands: list[dict]) -> list[tuple[str, dict]]:
    """Ordered backend commands: the neutral state first, then the case. `bands` = the current dsp.bands (freq and q are kept)."""
    gains = {i: 0.0 for i in range(1, 6)}
    gains.update(neutral.get("bands", {}))
    cmds: list[tuple[str, dict]] = []
    settings_ = dict(neutral.get("set", {}))
    settings_.update({k: v for k, v in case.set.items()})
    if case.preset is None:
        gains.update(case.bands)
    cmds.append(("settings.set", {"key": "dsp.bands", "value": [{**b, "gain_db": gains[i]} for i, b in enumerate(bands, 1)]}))
    for k, v in settings_.items():
        cmds.append(("settings.set", {"key": k, "value": v}))
    if case.preset is not None:
        cmds.append(("dsp.preset", {"name": case.preset}))
        if case.bands:                                       # tweaks on top of a preset
            cmds.append(("settings.set", {"key": "dsp.bands", "value": "__AFTER_PRESET__"}))
    return cmds


def overlay_cfg(cfg: dict, case: Case, neutral: dict) -> dict:
    """The effective config after `commands_for` (computed locally: dry-run, and a cross-check of the read-back)."""
    c = copy.deepcopy(cfg)
    d = c["dsp"]
    gains = {i: 0.0 for i in range(1, 6)}
    gains.update(neutral.get("bands", {}))
    for k, v in {**neutral.get("set", {}), **case.set}.items():
        sec, key = k.split(".")
        c[sec][key] = v
    if case.preset is not None:
        p = d["presets"].get(case.preset)
        if p is None:
            raise CaseError(f"case {case.name}: unknown preset {case.preset!r}")
        d["bands"], d["bass_db"], d["treble_db"] = copy.deepcopy(p["bands"]), p["bass_db"], p["treble_db"]
        for i, g in case.bands.items():
            d["bands"][i - 1]["gain_db"] = g
        d["preset"] = case.preset
    else:
        for i, b in enumerate(d["bands"], 1):
            b["gain_db"] = case.bands.get(i, gains[i])
    return c


# ------------------------------------------------------------------ expected vs measured

def expected_db(cfg: dict, case: Case, freqs) -> dict[str, list[float]]:
    """Expected absolute response per channel (dB) of the case's pair, from camilla_gen's own coefficients."""
    return camilla_gen.response_db(cfg, freqs, mode=cfg["output"]["mode"], pair=case.pair)


def compare(case: Case, result: dict, ref: dict | None, expected: dict[str, list[float]]) -> dict:
    """Measured (case minus reference, per 1/3-octave centre) against `expected`. result/ref are analyze.analyse() outputs."""
    freqs = result["response"]["freqs"]
    lo, hi = case.freq_range
    idx = [i for i, f in enumerate(freqs) if lo <= f <= hi]
    chans: dict[str, Any] = {}
    ok = True
    for ch in ("L", "R"):
        meas = np.array(result["response"][f"{ch}_abs_db"], dtype=float)
        if ref is not None:
            meas = meas - np.array(ref["response"][f"{ch}_abs_db"], dtype=float)
        exp = np.array(expected[ch], dtype=float)
        err = meas - exp
        sel = err[idx]
        worst = int(np.argmax(np.abs(sel))) if len(sel) else 0
        stat = {
            "max_abs_error_db": round(float(np.max(np.abs(sel))), 2) if len(sel) else None,
            "worst_hz": freqs[idx[worst]] if len(sel) else None,
            "mean_error_db": round(float(np.mean(sel)), 2) if len(sel) else None,
            "error_1k_db": round(float(err[freqs.index(1000)]), 2),
            "measured_1k_db": round(float(meas[freqs.index(1000)]), 2),
            "expected_1k_db": round(float(exp[freqs.index(1000)]), 2),
        }
        stat["pass"] = bool(len(sel)) and stat["max_abs_error_db"] <= case.tolerance_db
        if ref is None:
            # the reference IS the analog path: its absolute level and its roll-off are what the others are measured against.
            # It is judged on its shape relative to 1 kHz being the same in L and R (below), not against a 0 dB expectation.
            stat["pass"] = True
            stat["note"] = "reference: informational (absolute level and analog roll-off), judged on L/R match"
            stat["curve_rel_1k_db"] = [round(float(v), 2) for v in (meas - meas[freqs.index(1000)])[idx]]
        ok &= stat["pass"]
        chans[ch] = stat
    if ref is None and len(idx):
        rel = {ch: np.array(chans[ch]["curve_rel_1k_db"]) for ch in ("L", "R")}
        lr = float(np.max(np.abs(rel["L"] - rel["R"])))
        chans["L"]["lr_max_diff_db"] = chans["R"]["lr_max_diff_db"] = round(lr, 2)
        for ch in ("L", "R"):
            chans[ch]["pass"] = lr <= case.tolerance_db
        ok = lr <= case.tolerance_db
    return {"pass": ok, "tolerance_db": case.tolerance_db, "range_hz": list(case.freq_range), "channels": chans}


# ------------------------------------------------------------------ signal, record, play

def build_signal(level_db: float) -> tuple[np.ndarray, dict]:
    """gen.py's sequence scaled so the sweep peaks at level_db dBFS; the plan carries the scaled levels for analyze.py."""
    sig, plan = gen.build(SWEEP_S, GAP_S)
    off = level_db - gen.SWEEP_DB
    g = 10 ** (off / 20)
    plan["sweep"]["level_dbfs"] = level_db
    plan["tone"]["level_dbfs"] = gen.TONE_DB + off
    plan["click"]["amplitude"] = plan["click"]["amplitude"] * g
    return sig * g, plan


def record_seconds(plan: dict) -> int:
    return int(math.ceil(plan["total_samples"] / plan["fs"] + PLAN_TIMEOUT_PAD_S))


def arecord_cmd(card: str, seconds: int, path: str) -> list[str]:
    """The card is addressed by its id (hw:CARD=<id>,DEV=0): the numeric index changes between boots."""
    if not card or any(c in card for c in " /,:"):
        raise CaseError(f"bad card id {card!r}")
    return ["arecord", "-D", f"hw:CARD={card},DEV=0", "-f", "S16_LE", "-r", str(RECORD_FS), "-c", "2", "-t", "wav", "-d", str(seconds), path]


def player_cmd(template: str, wav: str) -> list[str]:
    return [wav if a == "{wav}" else a for a in shlex.split(template)]


# ------------------------------------------------------------------ backend (WebSocket)

class Backend:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.session = None
        self.ws = None
        self.n = 0
        self.pending: dict[int, asyncio.Future] = {}
        self.state: dict = {}
        self.settings: dict = {}
        self._reader = None

    async def __aenter__(self):
        import aiohttp
        self.session = aiohttp.ClientSession()
        self.ws = await self.session.ws_connect(self.base.replace("http", "ws", 1) + "/ws")
        self._reader = asyncio.create_task(self._read())
        for _ in range(100):
            if self.state and self.settings:
                break
            await asyncio.sleep(0.05)
        return self

    async def __aexit__(self, *a):
        self._reader.cancel()
        await self.ws.close()
        await self.session.close()

    async def _read(self):
        import aiohttp
        async for m in self.ws:
            if m.type != aiohttp.WSMsgType.TEXT:
                continue
            msg = json.loads(m.data)
            if msg["type"] == "state":
                self.state = msg["data"]
            elif msg["type"] == "settings":
                self.settings = msg["data"]
            elif msg["type"] == "reply" and msg["id"] in self.pending:
                self.pending.pop(msg["id"]).set_result(msg)

    async def cmd(self, name: str, args: dict | None = None):
        self.n += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.n] = fut
        await self.ws.send_str(json.dumps({"type": "cmd", "id": self.n, "cmd": name, "args": args or {}}))
        r = await asyncio.wait_for(fut, 10)
        if not r["ok"]:
            raise RuntimeError(f"{name}: {r['error']}")
        return r.get("result")

    @property
    def values(self) -> dict:
        return self.settings["values"]


async def run_subprocess(cmd: list[str], timeout: float) -> int:
    p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _, err = await asyncio.wait_for(p.communicate(), timeout)
    except asyncio.TimeoutError:
        p.kill()
        raise
    if p.returncode:
        raise RuntimeError(f"{cmd[0]} exited {p.returncode}: {err.decode(errors='replace').strip()[:200]}")
    return p.returncode


# ------------------------------------------------------------------ the run

def snapshot_settings(values: dict) -> dict:
    d = values["dsp"]
    return {"dsp.bypass": d["bypass"], "dsp.bass_db": d["bass_db"], "dsp.treble_db": d["treble_db"], "dsp.balance_db": d["balance_db"],
            "output.mode": values["output"]["mode"], "dsp.bands": copy.deepcopy(d["bands"]), "preset": d["preset"],
            "presets": copy.deepcopy(d["presets"])}


async def restore(be: Backend, snap: dict, volume: dict) -> None:
    for k in ("dsp.bands", "dsp.bass_db", "dsp.treble_db", "dsp.balance_db", "dsp.bypass", "output.mode"):
        await be.cmd("settings.set", {"key": k, "value": snap[k]})
    p = snap["presets"].get(snap["preset"])
    cur = be.values["dsp"]
    if p and be.values["dsp"]["preset"] != snap["preset"] and p["bands"] == snap["dsp.bands"] and p["bass_db"] == snap["dsp.bass_db"] and p["treble_db"] == snap["dsp.treble_db"]:
        await be.cmd("dsp.preset", {"name": snap["preset"]})
    await be.cmd("volume.set", {"db": volume["db"]})
    if volume["muted"]:
        await be.cmd("volume.mute", {"on": True})
    _ = cur


def preflight(be: Backend, cases: list[Case], args) -> list[str]:
    """Reasons not to play. Empty = go."""
    s, v = be.state, be.values
    bad = []
    if s["standby"]:
        bad.append("the streamer is in standby")
    if s["volume"]["muted"]:
        bad.append("the volume is muted (unmute it first; the run restores the mute afterwards)")
    t = v["hardware"]["test_output"]
    if v["hardware"]["dac_present"] or not t["enabled"]:
        bad.append("the test output is not active (hardware.dac_present false and hardware.test_output.enabled true are required)")
    if s["output"]["headphones"] and t["pair"] != "headphones":
        bad.append("headphones are plugged in: the speaker gate is closed (use --pair headphones cases or unplug)")
    total = args.sweep_db + args.volume_db
    if total > args.max_total_db:
        bad.append(f"sweep {args.sweep_db} dBFS + volume {args.volume_db} dB = {total} dB is above --max-total-db {args.max_total_db}")
    return bad


async def run(args, cases: list[Case], neutral: dict) -> int:
    out_dir = Path(args.out) / time.strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    sig, plan = build_signal(args.sweep_db)
    wav = out_dir / "_sweep.wav"
    gen.write_wav(wav, sig, plan["fs"])
    (out_dir / "_plan.json").write_text(json.dumps(plan, indent=1))
    refs: dict[str, dict] = {}
    if args.ref:
        refs["flat"] = json.loads(Path(args.ref).read_text())
    summary = []
    async with Backend(args.backend) as be:
        why = preflight(be, cases, args)
        if why:
            print("REFUSING TO PLAY:\n  " + "\n  ".join(why))
            return 2
        snap = snapshot_settings(be.values)
        vol = {"db": be.state["volume"]["db"], "muted": be.state["volume"]["muted"]}
        cur_pair = be.values["hardware"]["test_output"]["pair"]
        try:
            await be.cmd("volume.set", {"db": args.volume_db})
            for case in cases:
                rec = {"name": case.name, "status": "skipped"}
                summary.append(rec)
                if case.pair != cur_pair:
                    rec["reason"] = f"test_output.pair is {cur_pair!r}, the case needs {case.pair!r} (set it with `python -m amber.settings set hardware.test_output.pair {case.pair}` and restart camilladsp)"
                    print(f"SKIP {case.name}: {rec['reason']}")
                    continue
                if not case.reference and case.ref not in refs:
                    rec["reason"] = f"no reference {case.ref!r} (run the reference case first or pass --ref)"
                    print(f"SKIP {case.name}: {rec['reason']}")
                    continue
                cmds = commands_for(case, neutral, be.values["dsp"]["bands"])
                for name, a in cmds:
                    if a.get("value") == "__AFTER_PRESET__":
                        bands = copy.deepcopy(be.values["dsp"]["bands"])
                        for i, g in case.bands.items():
                            bands[i - 1]["gain_db"] = g
                        a = {"key": "dsp.bands", "value": bands}
                    await be.cmd(name, a)
                await asyncio.sleep(args.settle)
                cfg = be.values
                exp = expected_db(cfg, case, analyze.ONE_THIRD_OCT)
                path = out_dir / f"{case.name}.wav"
                print(f"{case.name}: recording + playing ({record_seconds(plan)} s) ...", flush=True)
                rec_task = asyncio.create_task(run_subprocess(arecord_cmd(args.card, record_seconds(plan), str(path)), record_seconds(plan) + 10))
                await asyncio.sleep(0.7)
                await run_subprocess(player_cmd(args.player, str(wav)), plan["total_samples"] / plan["fs"] + 20)
                await rec_task
                x, fs, bits = gen.read_wav_info(path)
                res = analyze.analyse(x, fs, plan, bits)
                (out_dir / f"{case.name}.json").write_text(json.dumps(res, indent=1))
                (out_dir / f"{case.name}.txt").write_text(analyze.format_report(res, None))
                if case.reference:
                    refs[case.name] = res
                cmp = compare(case, res, None if case.reference else refs[case.ref], exp)
                rec.update(status="pass" if cmp["pass"] else "FAIL", **cmp)
                worst = (cmp["channels"]["L"].get("lr_max_diff_db") if case.reference else None)
                if worst is None:
                    worst = max(c["max_abs_error_db"] or 0 for c in cmp["channels"].values())
                print(f"  {rec['status']}: worst error {worst} dB (tolerance {case.tolerance_db})" + ("  [input clipped!]" if res["input"]["clipped"] else ""))
        finally:
            await restore(be, snap, vol)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1))
    n_fail = sum(1 for r in summary if r["status"] == "FAIL")
    print(f"results in {out_dir}: {sum(r['status'] == 'pass' for r in summary)} pass, {n_fail} FAIL, {sum(r['status'] == 'skipped' for r in summary)} skipped")
    return 1 if n_fail else 0


def dry_run(args, cases: list[Case], neutral: dict, cfg: dict) -> None:
    sig, plan = build_signal(args.sweep_db)
    secs = record_seconds(plan)
    print(f"DRY RUN: nothing is played, recorded or changed.\n"
          f"signal: gen.py sequence {plan['total_samples'] / plan['fs']:.1f} s, sweep {args.sweep_db} dBFS, main volume {args.volume_db} dB "
          f"(sum {args.sweep_db + args.volume_db} dB, limit {args.max_total_db} dB)\n"
          f"player: {' '.join(player_cmd(args.player, '<sweep.wav>'))}\n"
          f"record: {' '.join(arecord_cmd(args.card, secs, '<case.wav>'))}\n"
          f"neutral: {json.dumps(neutral)}\ncases ({len(cases)}):")
    for c in cases:
        eff = overlay_cfg(cfg, c, neutral)
        pts = [100.0, 1000.0, 8000.0] if c.pair != "sub" else [40.0, 80.0, 160.0]
        exp = expected_db(eff, c, pts)
        d = eff["dsp"]
        print(f"- {c.name}{' [reference]' if c.reference else ''}: pair {c.pair}, mode {eff['output']['mode']}, ref {c.ref}, tol {c.tolerance_db} dB over {c.freq_range[0]:g}-{c.freq_range[1]:g} Hz"
              f"{', ' + c.note if c.note else ''}")
        print(f"    dsp: bypass {d['bypass']}, bands {[b['gain_db'] for b in d['bands']]}, bass {d['bass_db']}, treble {d['treble_db']}, balance {d['balance_db']}, "
              f"preset {c.preset or '-'}, headroom {camilla_gen.headroom_db(eff)} dB")
        print("    expected L @ " + ", ".join(f"{f:g} Hz {exp['L'][i]:+.2f} dB" for i, f in enumerate(pts)) + " | R @ 1 kHz " + f"{camilla_gen.response_db(eff, [1000.0], mode=eff['output']['mode'], pair=c.pair)['R'][0]:+.2f} dB")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cases", default=str(HERE / "cases.json"))
    ap.add_argument("--only", nargs="*", help="run only these case names (a missing reference is still needed: use --ref)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and the expected values; touch nothing")
    ap.add_argument("--backend", default="http://127.0.0.1:8080")
    ap.add_argument("--out", default=str(Path.home() / "amber" / "data" / "measure"))
    ap.add_argument("--card", default="CODEC", help="ALSA card id of the recording card (never the index)")
    ap.add_argument("--player", default=DEFAULT_PLAYER, help="command template; {wav} is the sweep file")
    ap.add_argument("--volume-db", type=float, default=-30.0, help="main volume during the run (restored afterwards)")
    ap.add_argument("--sweep-db", type=float, default=-24.0, help="sweep peak level in dBFS")
    ap.add_argument("--max-total-db", type=float, default=-40.0, help="refuse when sweep level + volume exceed this")
    ap.add_argument("--settle", type=float, default=0.6, help="seconds to wait after applying settings")
    ap.add_argument("--ref", help="analyze result.json of a flat reference run (e.g. from the mains pair, for sub cases)")
    a = ap.parse_args(argv)
    try:
        neutral, cases = load_cases(a.cases)
    except (CaseError, OSError, ValueError) as e:
        print(f"cases: {e}", file=sys.stderr)
        return 2
    if a.only:
        unknown = set(a.only) - {c.name for c in cases}
        if unknown:
            print(f"unknown cases: {sorted(unknown)}", file=sys.stderr)
            return 2
        cases = [c for c in cases if c.name in a.only or (c.reference and not a.ref and c.name == "flat")]
    if a.dry_run:
        from amber import settings
        dry_run(a, cases, neutral, settings.effective())
        return 0
    return asyncio.run(run(a, cases, neutral))


if __name__ == "__main__":
    sys.exit(main())
