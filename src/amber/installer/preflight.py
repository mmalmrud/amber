"""Is this the machine we expect? Fail only when the install cannot work."""
from __future__ import annotations

import os
import platform
import socket

from .context import Context, StepError


def parse_os_release(text: str) -> dict:
    d = {}
    for line in text.splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip().strip('"')
    return d


def run(ctx: Context) -> list[str]:
    machine = ctx.machine or platform.machine()
    if machine != "aarch64":
        raise StepError(f"needs a 64-bit ARM OS (aarch64), found {machine}")

    try:
        osr = parse_os_release(ctx.target("/etc/os-release").read_text())
    except OSError:
        raise StepError("cannot read /etc/os-release")
    ids = f"{osr.get('ID', '')} {osr.get('ID_LIKE', '')}".split()
    if not {"debian", "raspbian"} & set(ids):
        raise StepError(f"needs a Debian-based OS, found {osr.get('PRETTY_NAME', 'unknown')}")
    ctx.codename = osr.get("VERSION_CODENAME", "")
    if ctx.codename not in ("bookworm", "trixie"):
        ctx.warn(f"untested OS release '{ctx.codename or 'unknown'}' (expected bookworm or trixie)")

    try:
        model = ctx.target("/proc/device-tree/model").read_bytes().rstrip(b"\0").decode()
    except OSError:
        model = ""
    if "Raspberry Pi 5" not in model:
        ctx.warn(f"not a Raspberry Pi 5 ({model or 'model unknown'})")

    if ctx.live:
        if os.geteuid() == 0:
            raise StepError("run as your normal user, not root")
        try:
            socket.create_connection(("github.com", 443), timeout=4).close()
        except OSError:
            ctx.warn("no network: downloads and apt will fail")
    return []
