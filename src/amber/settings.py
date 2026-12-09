"""Settings: defaults + user overrides, validated against config/schema.json.

data/settings.json = {"schema_version": N, "values": {<nested overrides only>}}
Schema keys are flat dotted names ("display.glow"); values are nested.
Stdlib only.
"""
from __future__ import annotations

import copy
import importlib.util
import logging
import math
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from amber import paths
from amber.jsonio import atomic_write_bytes, atomic_write_json, read_json


log = logging.getLogger("amber.settings")


class SettingsError(Exception):
    pass


@dataclass
class MigrationReport:
    from_version: int
    to_version: int
    applied: list[str] = field(default_factory=list)
    backup: Path | None = None
    answers: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------- loading

def load_defaults() -> dict:
    return read_json(paths.DEFAULTS, {})


def load_schema() -> dict:
    return read_json(paths.SCHEMA, {"schema_version": 1, "keys": {}})


def backup_path() -> Path:
    return paths.SETTINGS.with_name(paths.SETTINGS.name + ".bak")


def _user_doc() -> dict:
    """settings.json; if it is corrupt, the .bak copy written by the last successful write."""
    try:
        return read_json(paths.SETTINGS, None) or {}
    except ValueError as e:
        try:
            doc = read_json(backup_path(), None)
        except ValueError:
            doc = None
        if doc is None:                          # no usable backup either
            raise
        log.warning("%s is corrupt (%s); using %s", paths.SETTINGS.name, e, backup_path().name)
        return doc


def load_user() -> dict:
    return copy.deepcopy(_user_doc().get("values", {}))


def user_version() -> int:
    return int(_user_doc().get("schema_version", load_schema()["schema_version"]))


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def effective() -> dict:
    return deep_merge(load_defaults(), load_user())


def _dig(tree: dict, key: str) -> Any:
    cur: Any = tree
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise KeyError(key)
        cur = cur[part]
    return cur


def get(key: str) -> Any:
    try:
        return _dig(effective(), key)
    except KeyError:
        raise SettingsError(f"unknown setting: {key}") from None


# ---------------------------------------------------------------- validation

def _check_eq_bands(v: Any) -> str | None:
    if not isinstance(v, list) or len(v) != 5:
        return "must be a list of exactly 5 bands"
    for b in v:
        if not isinstance(b, dict) or not {"freq", "gain_db", "q"} <= set(b):
            return "each band needs freq, gain_db, q"
        for name, lo, hi in (("freq", 20, 20000), ("gain_db", -12, 12), ("q", 0.3, 10)):
            x = b[name]
            if isinstance(x, bool) or not isinstance(x, (int, float)) or not lo <= x <= hi:
                return f"band {name} must be a number in {lo}..{hi}"
    return None


PRESET_NAME_MAX = 16
PRESET_NAME_RE = re.compile(r"^[A-Z0-9][A-Z0-9 .+_-]*$")      # glyphs the panel font draws; uppercase only


def normalize_preset_name(raw: Any) -> str:
    """Trim, collapse spaces, uppercase. Raises SettingsError when the result is not a usable preset name."""
    if not isinstance(raw, str):
        raise SettingsError("preset name must be text")
    name = re.sub(r" +", " ", raw.strip()).upper()
    if not name:
        raise SettingsError("preset name is empty")
    if len(name) > PRESET_NAME_MAX:
        raise SettingsError(f"preset name is longer than {PRESET_NAME_MAX} characters")
    if not PRESET_NAME_RE.match(name):
        raise SettingsError("preset name may only use A-Z 0-9 space . + - _ and must start with a letter or digit")
    return name


def _check_presets(v: Any) -> str | None:
    """dsp.presets = {name: {bands, bass_db, treble_db}}. Balance and the sub block are deliberately not part of a preset."""
    if not isinstance(v, dict):
        return "must be an object"
    for name, p in v.items():
        if not isinstance(p, dict) or set(p) != {"bands", "bass_db", "treble_db"}:
            return f"preset {name!r} needs exactly bands, bass_db, treble_db"
        err = _check_eq_bands(p["bands"])
        if err:
            return f"preset {name!r}: {err}"
        for k in ("bass_db", "treble_db"):
            x = p[k]
            if isinstance(x, bool) or not isinstance(x, (int, float)) or not -10 <= x <= 10:
                return f"preset {name!r}: {k} must be a number in -10..10"
    return None


CHECKS: dict[str, Callable[[Any], str | None]] = {"eq_bands": _check_eq_bands, "presets": _check_presets}


def _check_value(key: str, spec: dict, value: Any) -> str | None:
    """Return an error message or None."""
    t = spec["type"]
    isnum = isinstance(value, (int, float)) and not isinstance(value, bool)
    if t == "bool":
        if not isinstance(value, bool):
            return "must be true or false"
    elif t in ("int", "number"):
        if not isnum or (isinstance(value, float) and not math.isfinite(value)):
            return "must be a number"
        if t == "int" and value != int(value):
            return "must be a whole number"
        if "min" in spec and value < spec["min"]:
            return f"must be >= {spec['min']}"
        if "max" in spec and value > spec["max"]:
            return f"must be <= {spec['max']}"
    elif t == "string":
        if not isinstance(value, str):
            return "must be a string"
    elif t == "enum":
        if isinstance(value, bool) or value not in spec["values"]:
            return f"must be one of {spec['values']}"
    elif t == "object":
        if not isinstance(value, dict):
            return "must be an object"
    elif t == "list":
        if not isinstance(value, list):
            return "must be a list"
    else:
        return f"schema has unknown type {t!r}"
    check = spec.get("check")
    if check:
        return CHECKS[check](value)
    return None


def _flatten(tree: dict, keys: dict, prefix: str = "") -> list[tuple[str, Any]]:
    """Nested values -> [(dotted_key, value)]. A dict that is itself a schema key is a leaf."""
    out = []
    for k, v in tree.items():
        if k.startswith("_"):
            continue
        dotted = prefix + k
        if dotted in keys or not isinstance(v, dict):
            out.append((dotted, v))
        else:
            out.extend(_flatten(v, keys, dotted + "."))
    return out


def validate(user: dict) -> list[str]:
    keys = load_schema()["keys"]
    errors = []
    if not isinstance(user, dict):
        return ["settings values must be an object"]
    for key, value in _flatten(user, keys):
        spec = keys.get(key)
        if spec is None:
            errors.append(f"{key}: unknown setting")
            continue
        err = _check_value(key, spec, value)
        if err:
            errors.append(f"{key}: {err}")
    return errors


# ---------------------------------------------------------------- writing

def _store(user: dict, key: str, value: Any) -> None:
    parts = key.split(".")
    cur = user
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = value


def _remove(user: dict, key: str) -> None:
    parts = key.split(".")
    chain = [user]
    for p in parts[:-1]:
        nxt = chain[-1].get(p)
        if not isinstance(nxt, dict):
            return
        chain.append(nxt)
    chain[-1].pop(parts[-1], None)
    for i in range(len(parts) - 1, 0, -1):  # prune empty parents
        if not chain[i]:
            chain[i - 1].pop(parts[i - 1], None)


def _write_user(values: dict, version: int | None = None) -> None:
    ver = version if version is not None else load_schema()["schema_version"]
    doc = {"schema_version": ver, "values": values}
    atomic_write_json(paths.SETTINGS, doc)
    atomic_write_json(backup_path(), doc)       # last known good copy, see _user_doc


def clear_value(user: dict, key: str) -> None:
    """Drop an override from the in-memory overrides tree (back to the default); nothing is written."""
    _remove(user, key)


def write_user(values: dict) -> None:
    """Persist a whole overrides tree (for callers that stage changes with `stage_value`)."""
    _write_user(values, user_version())


def stage_value(user: dict, key: str, value: Any, *, origin: str = "ui") -> str:
    """Validate and apply an override to the in-memory overrides tree `user` (nothing is written).
    Returns the apply level (live|restart|reboot)."""
    spec = load_schema()["keys"].get(key)
    if spec is None:
        raise SettingsError(f"unknown setting: {key}")
    if origin == "ui" and not spec.get("ui", False):
        raise SettingsError(f"{key} cannot be changed from the UI")
    err = _check_value(key, spec, value)
    if err:
        raise SettingsError(f"{key}: {err}")
    try:
        default = _dig(load_defaults(), key)
    except KeyError:
        default = object()
    if value == default and type(value) is type(default):
        _remove(user, key)
    else:
        _store(user, key, value)
    return spec.get("apply", "live")


def set_value(key: str, value: Any, *, origin: str = "ui") -> str:
    """Validate, store and write one override. Returns the apply level (live|restart|reboot)."""
    user = load_user()
    level = stage_value(user, key, value, origin=origin)
    write_user(user)
    return level


def missing_required() -> list[dict]:
    eff = effective()
    out = []
    for key, spec in load_schema()["keys"].items():
        if not spec.get("required"):
            continue
        try:
            value = _dig(eff, key)
        except KeyError:
            value = None
        if value is None:
            item = {"key": key, "prompt": spec.get("prompt") or spec.get("label") or key, "type": spec["type"]}
            if "values" in spec:
                item["choices"] = spec["values"]
            if "default" in spec:
                item["default"] = spec["default"]
            out.append(item)
    return out


# ---------------------------------------------------------------- migrations

def needs_migration() -> bool:
    if not paths.SETTINGS.exists():
        return False
    current = load_schema()["schema_version"]
    ver = user_version()
    if ver > current:
        raise SettingsError(f"settings.json is schema v{ver}, newer than this software (v{current})")
    return ver < current


class MigrationContext:
    def __init__(self, ask: Callable | None, answers: dict | None):
        self._ask = ask
        self.answers: dict[str, Any] = dict(answers or {})

    def ask(self, id: str, prompt: str, choices: list | None = None, default: Any = None) -> Any:
        if id in self.answers:
            return self.answers[id]
        if self._ask is not None:
            result = self._ask(id, prompt, choices, default)
            if result is None:
                result = default
        else:
            result = default
        if result is None:
            raise SettingsError(f"migration needs an answer for {id!r} ({prompt}) and has no default")
        self.answers[id] = result
        return result


_MIGRATION_RE = re.compile(r"^m(\d{4})_.+\.py$")


def _discover_migrations() -> dict[int, Path]:
    found: dict[int, Path] = {}
    d = paths.MIGRATIONS_DIR
    if d.is_dir():
        for p in sorted(d.iterdir()):
            m = _MIGRATION_RE.match(p.name)
            if m:
                found[int(m.group(1))] = p
    return found


def _load_migration(path: Path) -> Callable:
    spec = importlib.util.spec_from_file_location(f"amber_migration_{path.stem}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.migrate


def migrate(ask: Callable | None = None, answers: dict | None = None) -> MigrationReport:
    target = load_schema()["schema_version"]
    if not needs_migration():
        return MigrationReport(user_version() if paths.SETTINGS.exists() else target, target)
    start = user_version()
    report = MigrationReport(start, target)
    available = _discover_migrations()
    wanted = range(start + 1, target + 1)
    missing = [n for n in wanted if n not in available]
    if missing:
        raise SettingsError(f"missing migration file(s) for version(s) {missing}")
    ctx = MigrationContext(ask, answers)
    data = load_user()
    for n in wanted:
        data = _load_migration(available[n])(copy.deepcopy(data), ctx)
        if not isinstance(data, dict):
            raise SettingsError(f"{available[n].name} did not return a dict")
        report.applied.append(available[n].name)
    errors = validate(data)
    if errors:
        raise SettingsError("migrated settings are invalid: " + "; ".join(errors))
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup = paths.BACKUPS / f"settings.json.bak-v{start}-{stamp}"
    atomic_write_bytes(backup, paths.SETTINGS.read_bytes())
    report.backup = backup
    _write_user(data, target)
    report.answers = dict(ctx.answers)
    return report


def _regenerate() -> None:
    from amber import camilla_gen
    camilla_gen.write_all()


def _cli(argv: list[str]) -> int:
    """python -m amber.settings get <key> | set <key> <value> | unset <key>   (value is JSON, else a string)"""
    import json
    import sys
    usage = "usage: python -m amber.settings get <key> | set <key> <json-or-string> | unset <key>"
    try:
        if len(argv) == 2 and argv[0] == "get":
            print(json.dumps(get(argv[1])))
        elif len(argv) == 3 and argv[0] == "set":
            try:
                value = json.loads(argv[2])
            except ValueError:
                value = argv[2]
            level = set_value(argv[1], value, origin="cli")
            _regenerate()
            print(f"{argv[1]} = {json.dumps(get(argv[1]))} (apply: {level}; generated configs rewritten)")
        elif len(argv) == 2 and argv[0] == "unset":
            user = load_user()
            _remove(user, argv[1])
            write_user(user)
            _regenerate()
            print(f"{argv[1]} reset to default")
        else:
            print(usage, file=sys.stderr)
            return 2
    except (SettingsError, KeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_cli(sys.argv[1:]))
