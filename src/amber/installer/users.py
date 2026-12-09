"""The login user needs access to audio, input and GPIO devices."""
from __future__ import annotations

from .context import Context

GROUPS = ["audio", "video", "input", "render", "gpio", "bluetooth"]


def run(ctx: Context) -> list[str]:
    if not ctx.live:
        return []
    have = set(ctx.runner.run(["id", "-nG", ctx.user]).out.split())
    todo = [g for g in GROUPS if g not in have]
    exist = [g for g in todo if ctx.runner.run(["getent", "group", g]).rc == 0]
    for g in set(todo) - set(exist):
        ctx.warn(f"group '{g}' does not exist on this system, skipped")
    if not exist:
        return []
    if ctx.check:
        return [f"add {ctx.user} to {','.join(exist)}"]
    r = ctx.runner.run(["usermod", "-aG", ",".join(exist), ctx.user], sudo=True)
    if r.rc != 0:
        from .context import StepError
        raise StepError(f"usermod failed: {r.err.strip()}")
    ctx.reboot_needed = True
    return [f"added {ctx.user} to {','.join(exist)}"]
