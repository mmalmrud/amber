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


def restart_keys(schema: dict) -> list[str]:
    """The settings whose apply level is restart or reboot (the running value is the one this backend started with)."""
    return [k for k, spec in schema["keys"].items() if spec.get("apply") in ("restart", "reboot")]


def restart_values(cfg: dict, keys: list[str]) -> dict:
    """{key: value} of the given settings, taken from the merged settings `cfg`."""
    out = {}
    for key in keys:
        try:
            out[key] = copy.deepcopy(_dig(cfg, key))
        except KeyError:
            pass
    return out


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


DEVICE_ID_RE = re.compile(r"^(usb:[0-9a-f]{4}:[0-9a-f]{4}(:\S+|@\S+)|alsa:\S+)$")
EXTRA_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,15}$")
FIXED_OUTPUTS = ("mains", "vu", "sub", "headphones")
MAX_EXTRA_OUTPUTS = 4
EXTRA_SOURCES = ("mains", "sub", "headphones")          # the fixed signal an extra output carries a copy of (default mains)
LOCKED_OUTPUTS = ("mains", "sub", "headphones")         # fixed outputs whose device and channels the UI cannot change (VU is ui:false)
OUTPUT_KEYS = {"device", "channels", "trim_db", "delay_ms", "mute"}
DEVICE_KEYS = {"name", "card_id", "channels", "rates", "formats", "role", "last_seen"}
DEVICE_ROLES = ("primary", "extra")


def _isnum(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _isint(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _check_output(v: Any, min_ch: int, max_ch: int) -> str | None:
    """One logical output {device, channels, trim_db, delay_ms, mute} (see docs/ARCHITECTURE.md, "Output model")."""
    if not isinstance(v, dict) or set(v) != OUTPUT_KEYS:
        return "needs exactly device, channels, trim_db, delay_ms, mute"
    if not isinstance(v["device"], str) or not DEVICE_ID_RE.match(v["device"]):
        return "device must be a registry id (usb:VID:PID:serial, usb:VID:PID@usbBUS/PORT or alsa:CARDID)"
    ch = v["channels"]
    if not isinstance(ch, list) or not all(_isint(c) and 0 <= c < 64 for c in ch) or len(set(ch)) != len(ch):
        return "channels must be a list of distinct zero-based channel numbers"
    if not min_ch <= len(ch) <= max_ch:
        return f"needs {min_ch} channel(s)" if min_ch == max_ch else f"needs {min_ch}..{max_ch} channels"
    if not _isnum(v["trim_db"]) or not -40 <= v["trim_db"] <= 12:
        return "trim_db must be a number in -40..12"
    if not _isnum(v["delay_ms"]) or not 0 <= v["delay_ms"] <= 500:
        return "delay_ms must be a number in 0..500"
    if not isinstance(v["mute"], bool):
        return "mute must be true or false"
    return None


def _check_extra_outputs(v: Any) -> str | None:
    if not isinstance(v, dict):
        return "must be an object of name -> output"
    if len(v) > MAX_EXTRA_OUTPUTS:
        return f"at most {MAX_EXTRA_OUTPUTS} extra outputs"
    for name, o in v.items():
        if not EXTRA_NAME_RE.match(name) or name in FIXED_OUTPUTS:
            return f"extra output name {name!r} must be lowercase a-z 0-9 _ (max 16) and not a fixed output"
        if isinstance(o, dict) and "source" in o:                 # optional: a missing source means mains
            src = o["source"]
            if src not in EXTRA_SOURCES:
                return f"{name}: source must be one of {list(EXTRA_SOURCES)}"
            o = {k: x for k, x in o.items() if k != "source"}
        err = _check_output(o, 1, 2)
        if err:
            return f"{name}: {err}"
    return None


def _check_devices(v: Any) -> str | None:
    """The device registry. Missing hardware is fine here: nothing checks that a registered card is plugged in."""
    if not isinstance(v, dict):
        return "must be an object of id -> device"
    for did, d in v.items():
        if not isinstance(did, str) or not DEVICE_ID_RE.match(did):
            return f"bad device id {did!r}"
        if not isinstance(d, dict) or not DEVICE_KEYS <= set(d) or not set(d) <= DEVICE_KEYS | {"kind"}:
            return f"{did}: needs name, card_id, channels, rates, formats, role, last_seen (and optionally kind)"
        if not isinstance(d["name"], str) or not isinstance(d["card_id"], str) or not d["card_id"]:
            return f"{did}: name and card_id must be text"
        if not _isint(d["channels"]) or not 1 <= d["channels"] <= 64:
            return f"{did}: channels must be a whole number in 1..64"
        if not isinstance(d["rates"], list) or not all(_isint(r) and r > 0 for r in d["rates"]):
            return f"{did}: rates must be a list of sample rates"
        if not isinstance(d["formats"], list) or not all(isinstance(f, str) for f in d["formats"]):
            return f"{did}: formats must be a list of ALSA format names"
        if d["role"] not in DEVICE_ROLES:
            return f"{did}: role must be one of {list(DEVICE_ROLES)}"
        if d["last_seen"] is not None and not isinstance(d["last_seen"], str):
            return f"{did}: last_seen must be null or an ISO timestamp"
        if "kind" in d and not isinstance(d["kind"], str):
            return f"{did}: kind must be text"
    return None


# BCM GPIOs the build keeps clear of: 0-1 HAT ID EEPROM, 2-3 I2C, 18-27 HiFiBerry DAC8x (+ a possible ADC8x:
# I2S clocks, 4 data-out and 4 data-in lanes). 14-15 (UART console) are kept free by the pin map, not enforced.
GPIO_RESERVED = ((0, 3, "the ID EEPROM and I2C"), (18, 27, "the HiFiBerry DAC8x/ADC8x sound interface"))
GPIO_PWM_PINS = (12, 13)                                # hardware PWM0 channels 0 and 1 (pwm overlay func=4)


def reserved_gpio(pin: Any) -> str | None:
    for lo, hi, why in GPIO_RESERVED:
        if isinstance(pin, (int, float)) and not isinstance(pin, bool) and lo <= pin <= hi:
            return f"GPIO {pin} is reserved for {why} (GPIO {lo}-{hi}); pick another pin"
    return None


def _check_gpio_pin(v: Any) -> str | None:
    return reserved_gpio(v)


def _check_gpio_pwm_pin(v: Any) -> str | None:
    return reserved_gpio(v) or (None if v in GPIO_PWM_PINS else
                                f"GPIO {v} has no hardware PWM; use {' or '.join(map(str, GPIO_PWM_PINS))}")


def gpio_duplicates(tree: dict) -> list[str]:
    """Errors for GPIO pins assigned to two functions in a merged settings tree."""
    gpio = (tree.get("hardware") or {}).get("gpio") or {}
    seen: dict[Any, str] = {}
    errors = []
    for name, pin in gpio.items():
        if name.startswith("_") or not isinstance(pin, int) or isinstance(pin, bool):
            continue
        if pin in seen:
            errors.append(f"hardware.gpio.{name}: GPIO {pin} is already used by hardware.gpio.{seen[pin]}")
        else:
            seen[pin] = name
    return errors


def _check_usb_inputs(v: Any) -> str | None:
    """usb.inputs: registry id -> {trim_db (-12..12), auto_switch}. Nothing checks that the card is plugged in."""
    if not isinstance(v, dict):
        return "must be an object of device id -> {trim_db, auto_switch}"
    for did, d in v.items():
        if not isinstance(did, str) or not DEVICE_ID_RE.match(did):
            return f"bad device id {did!r}"
        if not isinstance(d, dict) or not set(d) <= {"trim_db", "auto_switch"}:
            return f"{did}: only trim_db and auto_switch are allowed"
        t = d.get("trim_db", 0.0)
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) or not -12 <= t <= 12:
            return f"{did}: trim_db must be a number in -12..12"
        if not isinstance(d.get("auto_switch", False), bool):
            return f"{did}: auto_switch must be true or false"
    return None


CHECKS: dict[str, Callable[[Any], str | None]] = {
    "gpio_pin": _check_gpio_pin, "gpio_pwm_pin": _check_gpio_pwm_pin,
    "eq_bands": _check_eq_bands, "presets": _check_presets, "devices": _check_devices,
    "output2": lambda v: _check_output(v, 2, 2), "output12": lambda v: _check_output(v, 1, 2),
    "extra_outputs": _check_extra_outputs, "usb_inputs": _check_usb_inputs}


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
        if "min_len" in spec and len(value.strip()) < spec["min_len"]:
            return f"must be at least {spec['min_len']} character(s)"
        if "max_len" in spec and len(value) > spec["max_len"]:
            return f"must be at most {spec['max_len']} characters"
        if "pattern" in spec and not re.fullmatch(spec["pattern"], value):
            return "contains characters that are not allowed"
        if "values" in spec and value not in spec["values"]:
            return f"must be one of {spec['values']}"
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
    if not errors and isinstance(user.get("hardware"), dict) and isinstance(user["hardware"].get("gpio"), dict):
        errors += gpio_duplicates(deep_merge(load_defaults(), user))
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
    if origin == "ui" and key.startswith("outputs.") and key[len("outputs."):] in LOCKED_OUTPUTS:
        # the fixed outputs sit on the DAC8x's labelled channels inside the enclosure: only trim, delay and mute are editable
        try:
            cur = _dig(deep_merge(load_defaults(), user), key)
        except KeyError:
            cur = None
        if cur is not None and (value.get("device") != cur.get("device") or value.get("channels") != cur.get("channels")):
            raise SettingsError(f"{key}: device and channels are fixed (only trim, delay and mute can be changed)")
    try:
        default = _dig(load_defaults(), key)
    except KeyError:
        default = object()
    if key.startswith("hardware.gpio."):
        trial = copy.deepcopy(user)
        _store(trial, key, value)
        dups = gpio_duplicates(deep_merge(load_defaults(), trial))
        if dups:
            raise SettingsError(dups[0])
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
