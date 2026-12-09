"""Install missing Debian packages from deps/apt.txt. Never removes anything."""
from __future__ import annotations

from .context import Context, StepError


def parse(text: str) -> list[list[str]]:
    """One entry per line; 'a|b' gives alternatives."""
    entries = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            entries.append([c.strip() for c in line.split("|")])
    return entries


def is_installed(ctx: Context, pkg: str) -> bool:
    r = ctx.runner.run(["dpkg-query", "-W", "-f=${Status}", pkg])
    return r.rc == 0 and "install ok installed" in r.out


def has_candidate(ctx: Context, pkg: str) -> bool:
    r = ctx.runner.run(["apt-cache", "policy", pkg])
    return r.rc == 0 and "Candidate:" in r.out and "Candidate: (none)" not in r.out


def run(ctx: Context) -> list[str]:
    if not ctx.live:
        return []
    entries = parse((ctx.repo / "deps" / "apt.txt").read_text())
    missing = [alts for alts in entries if not any(is_installed(ctx, a) for a in alts)]
    if not missing:
        return []
    names = [alts[0] for alts in missing]
    if ctx.check:
        return [f"install {' '.join(names)}"]

    if ctx.runner.run(["apt-get", "update"], sudo=True).rc != 0:
        ctx.warn("apt-get update failed, continuing with the existing package lists")
    chosen = []
    for alts in missing:
        pick = next((a for a in alts if has_candidate(ctx, a)), None)
        if pick is None:
            raise StepError(f"no installable package for: {' | '.join(alts)}")
        chosen.append(pick)
    cmd = ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y",
           "--no-install-recommends", *chosen]
    if ctx.runner.run_live(cmd, sudo=True) != 0:
        raise StepError("apt-get install failed")
    return [f"installed {' '.join(chosen)}"]
