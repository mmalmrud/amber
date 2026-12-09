"""Command runner. Steps never call subprocess directly, so tests can inject a fake."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass


@dataclass
class Result:
    rc: int
    out: str = ""
    err: str = ""


class Runner:
    def run(self, cmd: list[str], *, sudo: bool = False, input: str | None = None,
            env: dict[str, str] | None = None, cwd: str | None = None) -> Result:
        import os
        if sudo:
            cmd = ["sudo", *cmd]
        full_env = {**os.environ, **env} if env else None
        try:
            p = subprocess.run(cmd, input=input, capture_output=True, text=True,
                               env=full_env, cwd=cwd)
        except FileNotFoundError as e:
            return Result(127, "", str(e))
        return Result(p.returncode, p.stdout, p.stderr)

    def run_live(self, cmd: list[str], *, sudo: bool = False) -> int:
        """Run with output shown (apt-get install)."""
        if sudo:
            cmd = ["sudo", *cmd]
        return subprocess.call(cmd)
