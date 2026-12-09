"""Pi firmware config: the amber block in config.txt, the headphone-switch overlay, EEPROM."""
from __future__ import annotations

import re
import tempfile
from pathlib import Path

from .context import Context, StepError
from .system_files import replace_block
from . import finish, settings_step

CONFIG = "/boot/firmware/config.txt"
OVERLAYS = "/boot/firmware/overlays"
DEFAULT_PINS = {"encoder_a": 17, "encoder_b": 27, "push": 22, "headphone": 23}
# hardware.gpio.* in config/defaults.json; a few other spellings are tolerated
PIN_KEYS = {
    "encoder_a": ("encoder_a", "encoder_pin_a", "enc_a"),
    "encoder_b": ("encoder_b", "encoder_pin_b", "enc_b"),
    "push": ("push", "push_pin", "encoder_push", "encoder_push_pin"),
    "headphone": ("headphone", "headphone_pin", "headphone_detect", "headphone_detect_pin"),
}
EEPROM_WANTED = {"PSU_MAX_CURRENT": "5000"}
# POWER_OFF_ON_HALT is deliberately left alone: the J2 power button must wake the Pi.


def hardware(settings: dict) -> dict:
    hw = settings.get("hardware", {}) or {}
    sections = [hw] + [hw[n] for n in ("gpio", "pins") if isinstance(hw.get(n), dict)]
    vals = {}
    for name, keys in PIN_KEYS.items():
        vals[name] = next((src[k] for src in sections for k in keys if k in src),
                          DEFAULT_PINS[name])
    vals["dac_overlay"] = hw.get("dac_overlay", "hifiberry-dac8x")
    vals["dac_present"] = bool(hw.get("dac_present", False))
    return vals


def render_block(template: str, settings: dict, kernel8: bool = True) -> str:
    """Lines starting with '@dac ' are kept (prefix removed) only if the DAC is present,
    lines starting with '@kernel8 ' only if the 4K-page kernel image exists."""
    hw = hardware(settings)
    keep = {"@dac": hw["dac_present"], "@kernel8": kernel8}
    out = []
    for line in template.splitlines():
        tag = line.split(" ", 1)[0]
        if tag in keep:
            if not keep[tag]:
                continue
            line = line[len(tag) + 1:]
        for k, v in hw.items():
            line = line.replace("{{" + k + "}}", str(v))
        out.append(line)
    return "\n".join(out) + "\n"


def run(ctx: Context) -> list[str]:
    changes = []
    settings = settings_step.effective(ctx)
    template = (ctx.repo / "system" / "boot-config.block").read_text()
    kernel8 = ctx.target("/boot/firmware/kernel8.img").exists() or not ctx.target("/boot/firmware").exists()
    if not kernel8:
        ctx.warn("/boot/firmware/kernel8.img not found: 4K-page kernel not selected (Widevine will not work)")
    block = render_block(template, settings, kernel8)

    # overlay for the headphone-detect switch (compiled from system/boot-overlays/*.dts)
    changes += overlays(ctx)

    cfg = ctx.target(CONFIG)
    if not cfg.exists():
        ctx.warn(f"{CONFIG} not found, boot config skipped")
        return changes
    old = cfg.read_text()
    new = replace_block(old, block)
    if new != old:
        backup = ctx.data / "backups" / "config.txt.pre-amber"
        if not ctx.check:
            if not backup.exists():
                backup.parent.mkdir(parents=True, exist_ok=True)
                backup.write_text(old)
            ctx.write_file(CONFIG, new)
            ctx.reboot_needed = True
        changes.append("config.txt block")

    changes += eeprom(ctx)
    return changes


def overlays(ctx: Context) -> list[str]:
    changes = []
    if not ctx.target("/boot/firmware").exists():
        return changes
    for dts in sorted((ctx.repo / "system" / "boot-overlays").glob("*.dts")):
        name = dts.stem + ".dtbo"
        dest = f"{OVERLAYS}/{name}"
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / name
            r = ctx.runner.run(["dtc", "-@", "-I", "dts", "-O", "dtb", "-o", str(out), str(dts)])
            if r.rc != 0 or not out.exists():
                raise StepError(f"dtc failed for {dts.name}: {r.err.strip()[-200:]}")
            if ctx.write_file(dest, out.read_bytes(), mode=0o644):
                changes.append(f"overlay {name}")
                if not ctx.check:
                    ctx.reboot_needed = True
    return changes


def parse_eeprom(text: str) -> dict:
    d = {}
    for line in text.splitlines():
        m = re.match(r"\s*([A-Z0-9_]+)\s*=\s*(\S*)", line)
        if m:
            d[m.group(1)] = m.group(2)
    return d


def eeprom(ctx: Context) -> list[str]:
    if not ctx.live:
        return []
    r = ctx.runner.run(["rpi-eeprom-config"], sudo=True)
    if r.rc != 0:
        ctx.warn("rpi-eeprom-config unavailable: EEPROM not checked")
        return []
    current = parse_eeprom(r.out)
    diff = {k: v for k, v in EEPROM_WANTED.items() if current.get(k) != v}
    if not diff:
        return []
    # rpi-eeprom-config shows the old values until the reboot that flashes the update: remember
    # what was applied in which boot, and do not apply it again in that same boot
    bid = finish.boot_id(ctx)
    pend = finish.read_state(ctx).get("eeprom_pending") or {}
    if bid and pend.get("boot_id") == bid and all(pend.get("values", {}).get(k) == v for k, v in diff.items()):
        ctx.eeprom_pending = pend
        ctx.reboot_needed = True
        ctx.note = "(pending reboot)"
        return []
    desc = ", ".join(f"{k}={v}" for k, v in diff.items())
    if ctx.check:
        return [f"EEPROM {desc}"]
    lines = [l for l in r.out.splitlines() if parse_eeprom(l).keys().isdisjoint(diff)]
    lines += [f"{k}={v}" for k, v in diff.items()]
    with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as tf:
        tf.write("\n".join(lines) + "\n")
    try:
        a = ctx.runner.run(["rpi-eeprom-config", "--apply", tf.name], sudo=True)
    finally:
        Path(tf.name).unlink(missing_ok=True)
    if a.rc != 0:
        raise StepError(f"rpi-eeprom-config --apply failed: {a.err.strip()}")
    ctx.reboot_needed = True
    if bid:
        ctx.eeprom_pending = {"boot_id": bid, "values": diff}
    return [f"EEPROM {desc}"]
