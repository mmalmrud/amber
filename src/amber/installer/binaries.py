"""Pinned release binaries from deps/binaries.json (download, verify sha256, install)."""
from __future__ import annotations

import hashlib
import io
import json
import tarfile
import urllib.request
from pathlib import Path

from .context import Context, StepError


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str | None:
    try:
        return sha256_bytes(path.read_bytes())
    except OSError:
        return None


def default_fetch(url: str, dest: Path):
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    with urllib.request.urlopen(url, timeout=60) as resp, open(tmp, "wb") as f:
        while chunk := resp.read(1 << 16):
            f.write(chunk)
    tmp.replace(dest)


def run(ctx: Context) -> list[str]:
    changes = []
    for b in json.loads((ctx.repo / "deps" / "binaries.json").read_text()):
        installed = ctx.target(b["install_path"])
        if sha256_file(installed) == b["member_sha256"]:
            continue
        label = f"{b['name']} {b['version']}"
        if ctx.check:
            changes.append(f"install {label}")
            continue
        archive = ctx.data / "cache" / Path(b["url"]).name
        if sha256_file(archive) != b["sha256"]:
            (ctx.fetch or default_fetch)(b["url"], archive)
            if sha256_file(archive) != b["sha256"]:
                archive.unlink(missing_ok=True)
                raise StepError(f"{b['name']}: downloaded file does not match the pinned sha256")
        with tarfile.open(fileobj=io.BytesIO(archive.read_bytes())) as tf:
            member = tf.extractfile(b["member"])
            if member is None:
                raise StepError(f"{b['name']}: '{b['member']}' not found in archive")
            data = member.read()
        if sha256_bytes(data) != b["member_sha256"]:
            raise StepError(f"{b['name']}: unpacked file does not match the pinned sha256")
        ctx.write_file(b["install_path"], data, mode=0o755)
        ctx.restart.add(f"{b['name']}.service")
        changes.append(f"installed {label}")
    return changes
