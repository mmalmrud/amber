"""Settings: migrate, ask for required values, regenerate the CamillaDSP configs.
Talks to the core only through amber.settings / amber.camilla_gen (see ARCHITECTURE.md)."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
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


def _inputs_key(core) -> str:
    """Hash of everything the installer's render depends on: the effective settings and the generator's own source."""
    import hashlib
    import inspect
    eff = json.loads(json.dumps(core.settings.effective(), default=str))
    for d in (eff.get("devices") or {}).values():      # runtime-only: the backend's DeviceWatcher stamps it at every start and device event;
        if isinstance(d, dict):                        # camilla_gen never reads it, so it must not make the configs look changed
            d.pop("last_seen", None)
    h = hashlib.sha256(json.dumps(eff, sort_keys=True).encode())
    try:
        h.update(Path(inspect.getsourcefile(core.camilla_gen)).read_bytes())
    except (TypeError, OSError):
        pass                                           # a stand-in generator (tests) has no source file
    return h.hexdigest()


def _render_digest(core):
    """Hash of the configs the installer would write (its own render, without the backend's runtime blocks), or None when
    the generator cannot render here (a stand-in). Settings that do not reach CamillaDSP (language, standby timers, ...)
    and generator edits that leave the output alone give the same digest."""
    import hashlib
    gen = core.camilla_gen
    if not all(hasattr(gen, n) for n in ("render", "to_yaml", "MODES")):
        return None
    cfg = core.settings.effective()
    h = hashlib.sha256()
    for mode in gen.MODES:
        h.update(gen.to_yaml(gen.render(cfg, mode), mode).encode())
    mode_active = cfg["output"]["mode"]
    h.update(gen.to_yaml(gen.render(cfg, mode_active), mode_active, active=True).encode())
    return h.hexdigest()


def _read_marker(marker: Path) -> dict:
    try:
        d = json.loads(marker.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}                                      # missing, or the old plain-hash format


def _write_marker(marker: Path, key: str, digest) -> None:
    from amber.jsonio import atomic_write_bytes
    atomic_write_bytes(marker, json.dumps({"inputs": key, "render": digest}).encode())


def _generate(ctx: Context, core) -> list:
    """camilla_gen.write_all(), but only when what it would render changed since the last install (marker data/generated/.install-inputs:
    {"inputs": hash of settings + generator source, "render": hash of the installer's own render}).
    The running backend rewrites the same files with the extra-output / room-correction blocks it knows about; the installer
    renders without them, so comparing bytes with the files on disk would flip them on every install and restart camilladsp
    (an audible blip). So a render is compared with the previous render, never with the disk. Prints why it did not write."""
    gen = ctx.data / "generated"
    marker = gen / ".install-inputs"
    try:
        key = _inputs_key(core)
        digest = _render_digest(core)
    except Exception:
        return core.camilla_gen.write_all()
    wanted = [gen / "active.yml"] + [gen / f"{m}.yml" for m in getattr(core.camilla_gen, "MODES", ())]
    old = _read_marker(marker)
    if all(p.exists() for p in wanted):
        if old.get("inputs") == key:
            return []
        if digest is not None and old.get("render") == digest:
            gen.mkdir(parents=True, exist_ok=True)
            _write_marker(marker, key, digest)
            print("camilladsp     configs up to date (settings/generator edited, rendered output the same), not restarted")
            return []
    written = core.camilla_gen.write_all()
    gen.mkdir(parents=True, exist_ok=True)
    _write_marker(marker, key, digest)
    return written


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


def fix_statefile_text(text: str, config_path: str) -> str:
    """Point config_path at config_path, keeping every other line (saved volume/mute). CamillaDSP
    itself rewrites this file, so it may hold `config_path: ~` (null) or another path."""
    line = f"config_path: {config_path}"
    lines = text.splitlines()
    for i, l in enumerate(lines):
        if re.match(r"config_path\s*:", l):
            if l.split(":", 1)[1].strip().strip("'\"") != config_path:
                lines[i] = line
            break
    else:
        lines = [l for l in lines if l.strip() != "---"]
        lines.insert(0, line)
    return "\n".join(lines) + "\n"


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
        ctx.settings_migrated = True
        changes.append("migrated settings")

    for item in s.missing_required():
        value = ctx.ask(item["key"], item.get("prompt", item["key"]),
                        item.get("choices"), item.get("default"))
        s.set_value(item["key"], value, origin="cli")
        changes.append(f"set {item['key']}")

    written = _generate(ctx, core)
    if written:
        ctx.restart.add("camilladsp.service")
        changes.append(f"generated {len(written)} CamillaDSP config(s); camilladsp restarts because its config changed")

    state = ctx.data / "camilladsp-statefile.yml"
    # this step is the single owner of the statefile (camilla_gen only writes data/generated/*)
    wanted = str(ctx.data / "generated" / "active.yml")
    if not state.exists():
        state.write_text(statefile_text(ctx))
        ctx.restart.add("camilladsp.service")
        changes.append("created camilladsp statefile")
    else:
        old = state.read_text()
        new = fix_statefile_text(old, wanted)
        if new != old:
            state.write_text(new)
            ctx.restart.add("camilladsp.service")
            changes.append("fixed camilladsp statefile config_path")
    return changes
