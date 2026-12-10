"""Pi firmware config: the amber block in config.txt, the headphone-switch overlay, EEPROM."""
from __future__ import annotations

import re
import tempfile
from pathlib import Path

from .context import Context, StepError
from .system_files import replace_block
from . import finish, settings_step

CONFIG = "/boot/firmware/config.txt"
CMDLINE = "/boot/firmware/cmdline.txt"
# No kernel text, logo, cursor or console blanking between power-on and the UI.
CMDLINE_WANTED = ("quiet", "loglevel=0", "logo.nologo", "vt.global_cursor_default=0", "consoleblank=0")
OVERLAYS = "/boot/firmware/overlays"
# keep in step with hardware.gpio in config/defaults.json (the GPIO map is in docs/ARCHITECTURE.md)
DEFAULT_PINS = {"encoder_a": 5, "encoder_b": 6, "push": 17, "headphone": 16, "backlight": 12}
# hardware.gpio.* in config/defaults.json; a few other spellings are tolerated
PIN_KEYS = {
    "encoder_a": ("encoder_a", "encoder_pin_a", "enc_a"),
    "encoder_b": ("encoder_b", "encoder_pin_b", "enc_b"),
    "push": ("push", "push_pin", "encoder_push", "encoder_push_pin"),
    "headphone": ("headphone", "headphone_pin", "headphone_detect", "headphone_detect_pin"),
    "backlight": ("backlight", "vu_backlight", "backlight_pin"),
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
    vals["backlight_present"] = bool(hw.get("vu_backlight_present", False))
    return vals


def render_block(template: str, settings: dict, kernel8: bool = True) -> str:
    """Lines starting with '@dac ' are kept (prefix removed) only if the DAC is present,
    '@backlight ' only if the VU backlight is wired (hardware.vu_backlight_present),
    lines starting with '@kernel8 ' only if the 4K-page kernel image exists."""
    hw = hardware(settings)
    keep = {"@dac": hw["dac_present"], "@backlight": hw["backlight_present"], "@kernel8": kernel8}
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


def warn_pins(ctx: Context, settings: dict) -> None:
    """Pins from an old override may sit on a range the DAC8x/ADC8x or the EEPROM/I2C use: say so (nothing is changed)."""
    from amber import settings as core
    vals = hardware(settings)
    for name in ("encoder_a", "encoder_b", "push", "headphone") + (("backlight",) if vals["backlight_present"] else ()):
        why = core.reserved_gpio(vals[name])
        if why:
            ctx.warn(f"boot config: {name}: {why}; fix hardware.gpio in settings")
    used = [vals[n] for n in ("encoder_a", "encoder_b", "push", "headphone")]
    if len(set(used)) != len(used):
        ctx.warn(f"boot config: two functions share a GPIO pin ({used}); fix hardware.gpio in settings")


def auto_initramfs_on(config_text: str) -> bool:
    return any(l.split("#", 1)[0].replace(" ", "") == "auto_initramfs=1" for l in config_text.splitlines())


def kernel8_usable(ctx: Context, config_text: str) -> bool:
    """kernel=kernel8.img is only safe if the image exists and, with auto_initramfs, so does initramfs8
    (otherwise the Pi boots the 4K kernel without its initramfs)."""
    boot = ctx.target("/boot/firmware")
    if not boot.exists():
        return True                                   # not a Pi image (dev machine / tests with no boot dir)
    if not (boot / "kernel8.img").exists():
        ctx.warn("/boot/firmware/kernel8.img not found: 4K-page kernel not selected (Widevine will not work)")
        return False
    if auto_initramfs_on(config_text) and not (boot / "initramfs8").exists():
        ctx.warn("/boot/firmware/initramfs8 not found (auto_initramfs is on): 4K-page kernel not selected")
        return False
    return True


def run(ctx: Context) -> list[str]:
    changes = []
    settings = settings_step.effective(ctx)
    template = (ctx.repo / "system" / "boot-config.block").read_text()
    cfg = ctx.target(CONFIG)
    old = cfg.read_text() if cfg.exists() else ""
    block = render_block(template, settings, kernel8_usable(ctx, old))
    warn_pins(ctx, settings)

    # overlay for the headphone-detect switch (compiled from system/boot-overlays/*.dts)
    changes += overlays(ctx)

    if not cfg.exists():
        ctx.warn(f"{CONFIG} not found, boot config skipped")
        return changes
    new = replace_block(old, block)
    if new != old:
        backup = ctx.data / "backups" / "config.txt.pre-amber"
        if not ctx.check:
            if not backup.exists():
                backup.parent.mkdir(parents=True, exist_ok=True)
                backup.write_text(old)
            ctx.write_file(CONFIG, new, atomic=True)
            ctx.reboot_needed = True
        changes.append("config.txt block")

    changes += cmdline(ctx)
    changes += eeprom(ctx)
    return changes


def cmdline(ctx: Context) -> list[str]:
    """Append the quiet-boot tokens to cmdline.txt (one line; existing tokens are kept, none are added twice)."""
    path = ctx.target(CMDLINE)
    if not path.exists():
        return []
    old = path.read_text()
    tokens = old.split()
    missing = [t for t in CMDLINE_WANTED if t not in tokens]
    if not missing or not tokens:
        return []
    if not ctx.check:
        backup = ctx.data / "backups" / "cmdline.txt.pre-amber"
        if not backup.exists():
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_text(old)
    if ctx.write_file(CMDLINE, " ".join(tokens + missing) + "\n", atomic=True):
        if not ctx.check:
            ctx.reboot_needed = True
        return ["cmdline.txt quiet boot"]
    return []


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
