"""Resource monitor for SYS > SYSTEM (command system.stats): CPU %, CPU temperature, RAM, storage, uptime. Read-only, no psutil.

CPU is the busy share between two reads of /proc/stat: the previous call's read is kept, so the shell's 2 s poll gets a 2 s average
(the very first call samples for a quarter of a second). Everything else is a few small files and os.statvfs, cheap enough to run inline."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

PROC = Path("/proc")
THERMAL = Path("/sys/class/thermal")


def parse_cpu(text: str) -> tuple[int, int] | None:
    """(total, idle) jiffies from the aggregate `cpu` line of /proc/stat; idle includes iowait."""
    for line in text.splitlines():
        parts = line.split()
        if parts and parts[0] == "cpu":
            try:
                v = [int(x) for x in parts[1:]]
            except ValueError:
                return None
            if len(v) < 4:
                return None
            v = v[:8] + [0] * (8 - len(v[:8]))      # user nice system idle iowait irq softirq steal
            return sum(v), v[3] + v[4]
    return None


def cpu_percent(prev: tuple[int, int], cur: tuple[int, int]) -> float | None:
    dt, di = cur[0] - prev[0], cur[1] - prev[1]
    if dt <= 0:
        return None
    return round(max(0.0, min(100.0, 100.0 * (dt - di) / dt)), 1)


def parse_meminfo(text: str) -> dict | None:
    """{total, used, available} in bytes; used = total - MemAvailable (what `free` calls used)."""
    kb: dict[str, int] = {}
    for line in text.splitlines():
        k, _, rest = line.partition(":")
        try:
            kb[k] = int(rest.split()[0]) * 1024
        except (ValueError, IndexError):
            continue
    total, avail = kb.get("MemTotal"), kb.get("MemAvailable", kb.get("MemFree"))
    if not total or avail is None:
        return None
    return {"total": total, "used": max(0, total - avail), "available": avail}


def disk_usage(path: str | os.PathLike) -> dict | None:
    try:
        s = os.statvfs(path)
    except OSError:
        return None
    total = s.f_blocks * s.f_frsize
    if total <= 0:
        return None
    return {"path": str(path), "total": total, "used": total - s.f_bfree * s.f_frsize, "free": s.f_bavail * s.f_frsize}


def read_temp(thermal: Path = THERMAL) -> float | None:
    """CPU temperature in Celsius from thermal_zone0 (millidegrees), or None."""
    try:
        return round(int((thermal / "thermal_zone0" / "temp").read_text().strip()) / 1000.0, 1)
    except (OSError, ValueError):
        return None


def read_uptime(proc: Path = PROC) -> int | None:
    try:
        return int(float((proc / "uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        return None


class SysStats:
    def __init__(self, data_dir, root: str = "/", proc: Path = PROC, thermal: Path = THERMAL):
        self.data_dir, self.root, self.proc, self.thermal = data_dir, root, proc, thermal
        self._prev: tuple[int, int] | None = None
        self._last_cpu: float | None = None

    def _read_cpu(self) -> tuple[int, int] | None:
        try:
            return parse_cpu((self.proc / "stat").read_text())
        except OSError:
            return None

    async def _cpu(self) -> float | None:
        cur = self._read_cpu()
        if cur is None:
            return None
        if self._prev is None:
            self._prev = cur
            await asyncio.sleep(0.25)
            cur = self._read_cpu() or cur
        pct = cpu_percent(self._prev, cur)
        self._prev = cur
        if pct is not None:
            self._last_cpu = pct
        return self._last_cpu

    def storage(self) -> list[dict]:
        out = []
        root = disk_usage(self.root)
        if root:
            out.append(dict(root, name="root"))
        try:
            same = os.stat(self.data_dir).st_dev == os.stat(self.root).st_dev
        except OSError:
            same = True
        if not same:
            data = disk_usage(self.data_dir)
            if data:
                out.append(dict(data, name="data"))
        return out

    async def sample(self) -> dict:
        try:
            mem = parse_meminfo((self.proc / "meminfo").read_text())
        except OSError:
            mem = None
        return {"cpu": await self._cpu(), "temp": read_temp(self.thermal), "mem": mem, "storage": self.storage(), "uptime": read_uptime(self.proc)}
