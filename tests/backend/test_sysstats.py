"""Resource monitor (backend/sysstats.py, command system.stats): parsing of /proc and /sys files, CPU delta, storage, the command."""
import os

import pytest

from amber.backend import sysstats
from amber.backend.camilla import MockCamilla
from amber.backend.controller import Controller
from amber.backend.mpd import MockMpd

STAT1 = "cpu  100 0 100 800 0 0 0 0 0 0\ncpu0 50 0 50 400 0 0 0 0 0 0\nintr 1\n"
STAT2 = "cpu  200 0 200 1000 100 0 0 0 0 0\ncpu0 1 0 1 1 0 0 0 0 0 0\n"
MEM = "MemTotal:        8000000 kB\nMemFree:          100000 kB\nMemAvailable:    6000000 kB\nBuffers: 1 kB\n"


def test_parse_cpu_and_percent():
    a, b = sysstats.parse_cpu(STAT1), sysstats.parse_cpu(STAT2)
    assert a == (1000, 800) and b == (1500, 1100)          # iowait counts as idle
    assert sysstats.cpu_percent(a, b) == 40.0               # 200 busy of 500
    assert sysstats.cpu_percent(a, a) is None               # no time passed
    assert sysstats.parse_cpu("nonsense") is None and sysstats.parse_cpu("cpu 1 2") is None and sysstats.parse_cpu("cpu a b c d") is None


def test_parse_meminfo():
    assert sysstats.parse_meminfo(MEM) == {"total": 8000000 * 1024, "used": 2000000 * 1024, "available": 6000000 * 1024}
    assert sysstats.parse_meminfo("MemTotal: 10 kB\nMemFree: 4 kB\n")["used"] == 6 * 1024     # old kernels: no MemAvailable
    assert sysstats.parse_meminfo("") is None


def test_temp_uptime_and_disk(tmp_path):
    z = tmp_path / "thermal_zone0"
    z.mkdir()
    (z / "temp").write_text("52300\n")
    assert sysstats.read_temp(tmp_path) == 52.3
    assert sysstats.read_temp(tmp_path / "none") is None
    (tmp_path / "uptime").write_text("12345.67 999.0\n")
    assert sysstats.read_uptime(tmp_path) == 12345 and sysstats.read_uptime(tmp_path / "x") is None
    d = sysstats.disk_usage(tmp_path)
    assert d["total"] > 0 and 0 <= d["used"] <= d["total"] and d["free"] <= d["total"]
    assert sysstats.disk_usage(tmp_path / "missing") is None


@pytest.mark.asyncio
async def test_sample_with_fake_proc_and_same_filesystem(tmp_path):
    proc, th = tmp_path / "proc", tmp_path / "th"
    proc.mkdir()
    (proc / "stat").write_text(STAT1)
    (proc / "meminfo").write_text(MEM)
    (proc / "uptime").write_text("90.0 1.0\n")
    s = sysstats.SysStats(tmp_path, root=str(tmp_path), proc=proc, thermal=th)
    r = await s.sample()                                    # first call samples twice (same file: no change) -> no value yet
    assert r["cpu"] is None and r["temp"] is None and r["uptime"] == 90 and r["mem"]["total"] == 8000000 * 1024
    assert [x["name"] for x in r["storage"]] == ["root"]    # data dir on the same filesystem: one entry
    (proc / "stat").write_text(STAT2)
    assert (await s.sample())["cpu"] == 40.0
    (proc / "stat").write_text(STAT2)                       # no time passed: the last value stays
    assert (await s.sample())["cpu"] == 40.0


@pytest.mark.asyncio
async def test_storage_lists_data_dir_when_on_another_filesystem(tmp_path, monkeypatch):
    s = sysstats.SysStats(tmp_path, root=str(tmp_path / "a"))
    (tmp_path / "a").mkdir()
    real = os.stat

    def fake(p, *a, **k):
        r = real(p, *a, **k)
        if str(p) == str(tmp_path):
            class R:
                st_dev = r.st_dev + 1
            return R()
        return r
    monkeypatch.setattr(sysstats.os, "stat", fake)
    assert [x["name"] for x in s.storage()] == ["root", "data"]


@pytest.mark.asyncio
async def test_missing_proc_files_degrade_to_none(tmp_path):
    s = sysstats.SysStats(tmp_path, root=str(tmp_path), proc=tmp_path / "none", thermal=tmp_path / "none")
    r = await s.sample()
    assert r["cpu"] is None and r["mem"] is None and r["uptime"] is None and r["temp"] is None


@pytest.mark.asyncio
async def test_command_system_stats():
    c = Controller(MockCamilla(), MockMpd(), state_delay_s=0.01)
    r = await c.handle_cmd(None, "system.stats", {})
    assert set(r) == {"cpu", "temp", "mem", "storage", "uptime", "version"} and r["version"] == c.version
    assert r["storage"] and r["storage"][0]["name"] == "root"
