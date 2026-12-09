"""python -m amber.installer [--check] [--yes] [--answers F] [--root DIR] [--no-reboot-prompt]"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import pwd
import sys
from pathlib import Path

from . import apt, binaries, boot_config, finish, preflight, settings_step, soloist, system_files, users
from .context import Context, StepError, out

STEPS = [
    ("preflight", preflight),
    ("apt", apt),
    ("binaries", binaries),
    ("users", users),
    ("settings", settings_step),
    ("system files", system_files),
    ("soloist", soloist),
    ("boot config", boot_config),
]


def parse_args(argv):
    p = argparse.ArgumentParser(prog="amber.installer", description=__doc__)
    p.add_argument("--check", action="store_true", help="show what would change, change nothing")
    p.add_argument("--yes", action="store_true", help="non-interactive: use defaults, fail if a required answer is missing")
    p.add_argument("--answers", metavar="FILE", help="JSON file with answers to questions")
    p.add_argument("--root", metavar="DIR", help="prefix for all system paths (tests); no sudo, systemctl or apt")
    p.add_argument("--no-reboot-prompt", action="store_true")
    return p.parse_args(argv)


def make_context(args) -> Context:
    answers = json.loads(Path(args.answers).read_text()) if args.answers else {}
    try:
        pw = pwd.getpwuid(os.getuid())
        user, uid, home = pw.pw_name, pw.pw_uid, pw.pw_dir
    except KeyError:
        user, uid, home = getpass.getuser(), os.getuid(), str(Path.home())
    return Context(
        sysroot=Path(args.root) if args.root else Path("/"),
        live=not args.root, check=args.check, yes=args.yes,
        interactive=sys.stdin.isatty() and sys.stdout.isatty() and not args.yes,
        answers=answers, user=user, uid=uid, home=Path(home),
        requirements_changed=os.environ.get("AMBER_REQUIREMENTS_CHANGED") == "1",   # set by install.sh
    )


def run_steps(ctx: Context, no_reboot_prompt: bool = False) -> int:
    finish.load_pending_reboot(ctx)
    changed = False
    verb = "would change" if ctx.check else "changed"
    try:
        for name, mod in STEPS:
            ctx.note = ""
            changes = mod.run(ctx)
            for w in ctx.warnings:
                out(f"  warning: {w}")
            ctx.warnings.clear()
            if changes:
                changed = True
                out(f"{name:<13} {verb}: {'; '.join(changes)}")
            else:
                out(f"{name:<13} ok{' ' + ctx.note if ctx.note else ''}")
        restarted = finish.restart(ctx)
        for w in ctx.warnings:
            out(f"  warning: {w}")
        if restarted:
            out(f"{'services':<13} " + "; ".join(restarted))
        if not ctx.check:
            finish.write_state(ctx, changed)
    except StepError as e:
        out(f"error: {e}")
        return 1
    if ctx.check:
        out("check only, nothing was changed" if changed else "nothing to do")
    else:
        out("done" if changed else "nothing to do, already up to date")
    finish.offer_reboot(ctx, no_reboot_prompt)
    return 0


def main(argv=None) -> int:
    args = parse_args(argv)
    return run_steps(make_context(args), args.no_reboot_prompt)


if __name__ == "__main__":
    sys.exit(main())
