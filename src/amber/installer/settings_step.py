"""Settings: migrate, ask for required values, regenerate the CamillaDSP configs.
Talks to the core only through amber.settings / amber.camilla_gen (see ARCHITECTURE.md)."""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

from .context import Context, StepError


def load_core(ctx: Context):
    """The core API, or None when the core is not there (yet)."""
    if ctx.core is not None:
        return ctx.core
    os.environ.setdefault("AMBER_ROOT", str(ctx.repo))
    src = str(ctx.repo / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    try:
        from amber import camilla_gen, settings  # type: ignore
    except ImportError:
        return None
    return SimpleNamespace(settings=settings, camilla_gen=camilla_gen)


def effective(ctx: Context) -> dict:
    """Effective settings, or {} if the core is unavailable or cannot answer yet."""
    core = load_core(ctx)
    if core is None:
        return {}
    try:
        return core.settings.effective()
    except Exception:
        return {}


def statefile_text(ctx: Context) -> str:
    return f"config_path: {ctx.data / 'generated' / 'active.yml'}\n"


def run(ctx: Context) -> list[str]:
    core = load_core(ctx)
    if core is None:
        ctx.warn("core (amber.settings) not found: settings step skipped")
        return []
    s = core.settings
    changes = []

    if ctx.check:
        if s.needs_migration():
            changes.append("migrate settings")
        missing = s.missing_required()
        if missing:
            changes.append("ask for " + ", ".join(m["key"] for m in missing))
        return changes

    for sub in ("generated", "backups", "cache"):
        (ctx.data / sub).mkdir(parents=True, exist_ok=True)

    if s.needs_migration():
        if ctx.interactive and not ctx.yes:
            s.migrate(ask=ctx.ask, answers=ctx.answers or None)
        else:
            s.migrate(answers=ctx.answers or None)
        changes.append("migrated settings")

    for item in s.missing_required():
        value = ctx.ask(item["key"], item.get("prompt", item["key"]),
                        item.get("choices"), item.get("default"))
        s.set_value(item["key"], value, origin="cli")
        changes.append(f"set {item['key']}")

    written = core.camilla_gen.write_all()
    if written:
        ctx.restart.add("camilladsp.service")
        changes.append(f"generated {len(written)} CamillaDSP config(s)")

    state = ctx.data / "camilladsp-statefile.yml"
    if not state.exists():
        state.write_text(statefile_text(ctx))
        ctx.restart.add("camilladsp.service")
        changes.append("created camilladsp statefile")
    return changes
