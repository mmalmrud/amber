"""Fixtures: a fake root filesystem, fake commands (never apt/sudo), a fake core."""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import tarfile
from pathlib import Path
from types import SimpleNamespace

import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from amber.installer import preflight
from amber.installer.context import Context
from amber.installer.runner import Result

from installer_helpers import REAL_REPO, TRIXIE_CONFIG  # noqa: E402


class FakeRunner:
    """Pretends to be dpkg/apt/systemctl/sudo/dtc/rpi-eeprom-config/git."""

    def __init__(self):
        self.log: list[list[str]] = []
        self.installed: set[str] = set()
        self.unavailable: set[str] = set()      # packages with no candidate
        self.groups = {"pi"}
        self.enabled: set[str] = set()
        self.eeprom = {"BOOT_ORDER": "0xf461", "POWER_OFF_ON_HALT": "0"}
        self.eeprom_applied: list[dict] = []
        self.eeprom_next: dict | None = None
        self.fail: set[str] = set()
        self.root: Path | None = None           # fake / (set by the env fixture)

    def reboot(self, root: Path, boot_id: str):
        if self.eeprom_next:
            self.eeprom, self.eeprom_next = self.eeprom_next, None
        (root / "proc/sys/kernel/random/boot_id").write_text(boot_id + "\n")

    MUTATING = ("apt-get", "install", "usermod", "daemon-reload", "enable", "disable",
                "restart", "--apply", "modprobe", "reboot")

    def mutating(self, since: int = 0) -> list[list[str]]:
        return [c for c in self.log[since:]
                if c[0] in ("apt-get", "usermod", "modprobe", "mv") or c[0] == "install"
                or (c[0] == "systemctl" and any(m in c for m in self.MUTATING))
                or (c[0] == "rpi-eeprom-config" and "--apply" in c)]

    def run(self, cmd, *, sudo=False, input=None, env=None, cwd=None) -> Result:
        cmd = list(cmd)
        if cmd[0] == "env":                       # env VAR=x cmd ...
            cmd = [c for c in cmd[1:] if "=" not in c.split("/")[0] or c.startswith("-")]
        self.log.append(cmd)
        name = cmd[0]
        if name in self.fail:
            return Result(1, "", "forced failure")
        if name == "dpkg-query":
            pkg = cmd[-1]
            return Result(0 if pkg in self.installed else 1,
                          "install ok installed" if pkg in self.installed else "")
        if name == "apt-cache":
            pkg = cmd[-1]
            return Result(0, "Candidate: (none)" if pkg in self.unavailable else "Candidate: 1.0")
        if name == "apt-get" and cmd[1] == "install":
            self.installed.update(c for c in cmd[2:] if not c.startswith("-"))
        if name == "id":
            return Result(0, " ".join(sorted(self.groups)))
        if name == "getent":
            return Result(0 if cmd[2] != "gpio-missing" else 2)
        if name == "usermod":
            self.groups.update(cmd[2].split(","))
        if name == "systemctl":
            units = [c for c in cmd[1:] if c.endswith((".service", ".socket", ".timer"))]
            if "--global" in cmd:
                units = ["global:" + u for u in units]
            if "is-enabled" in cmd:
                u = units[0]
                return Result(0 if u in self.enabled else 1, "enabled\n" if u in self.enabled else "disabled\n")
            if "enable" in cmd:
                self.enabled.update(units)
            if "disable" in cmd:
                self.enabled.difference_update(units)

        if name == "install":                     # install -D -m MODE -o root -g root SRC DST
            src, dst = Path(cmd[-2]), Path(cmd[-1])
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            dst.chmod(int(cmd[cmd.index("-m") + 1], 8))
        if name == "mv":                          # mv -f SRC DST
            Path(cmd[-2]).replace(cmd[-1])
        if name == "cmp":                         # cmp -s A B
            a, b = Path(cmd[-2]), Path(cmd[-1])
            return Result(0 if b.exists() and open(a, 'rb').read() == open(b, 'rb').read() else 1)
        if name == "dconf" and cmd[1:] == ["update"]:   # compiles /etc/dconf/db/local.d into /etc/dconf/db/local
            if self.root is not None:
                (self.root / "etc/dconf/db/local").write_bytes(b"GVDB")
            return Result(0)
        if name == "dtc":
            out = Path(cmd[cmd.index("-o") + 1])
            out.write_bytes(b"DTB:" + Path(cmd[-1]).read_bytes())
        if name == "rpi-eeprom-config":
            if "--apply" in cmd:
                conf = Path(cmd[-1]).read_text()
                self.eeprom_applied.append(dict(l.split("=", 1) for l in conf.split() if "=" in l))
                self.eeprom_next = self.eeprom_applied[-1]   # like the real tool: visible after a reboot
                return Result(0)
            return Result(0, "".join(f"{k}={v}\n" for k, v in self.eeprom.items()))
        if cmd[-1] == "setup-api-key" and self.root is not None:   # soloist setup-api-key: key on stdin -> its store
            if not (input or "").strip():
                return Result(1, "", "no key")
            store = self.root / "home/pi/.local/share/soloist/credentials/api_key"
            store.parent.mkdir(parents=True, exist_ok=True)
            store.write_text("obfuscated:" + str(len(input.strip())))
            self.stored_key = input.strip()
            return Result(0, "API key saved.\n")
        if name == "git":
            return Result(0, "abc123\n")
        return Result(0)

    def run_live(self, cmd, *, sudo=False) -> int:
        return self.run(cmd, sudo=sudo).rc


class FakeSettings:
    def __init__(self, data: Path, dac_present=False, test_output=False):
        self.dac_present = dac_present
        self.backlight_present = False
        self.gpio: dict = {}
        self.test_output = test_output
        self.migrated = False
        self.required: list[dict] = []
        self.set_calls: list = []
        self.data = data
        self.last_seen = None                      # runtime-only: the backend stamps it

    def effective(self):
        return {"audio": {"sample_rate": 48000},
                "hardware": {"dac_present": self.dac_present, "dac_overlay": "hifiberry-dac8x",
                             "vu_backlight_present": self.backlight_present, "gpio": dict(self.gpio),
                             "test_output": {"enabled": self.test_output, "device": "hdmi:CARD=vc4hdmi0,DEV=0"}},
                "outputs": {"multi_device": "amber_multi"}, "services": {"loopback_extra": "Loopback2"},
                "devices": {"alsa:sndrpihifiberry": {"role": "primary", "card_id": "sndrpihifiberry", "last_seen": self.last_seen}}}

    def needs_migration(self):
        return not self.migrated

    def migrate(self, ask=None, answers=None):
        self.migrated = True

    def missing_required(self):
        return [r for r in self.required if r["key"] not in dict(self.set_calls)]

    def set_value(self, key, value, *, origin="ui"):
        self.set_calls.append((key, value))
        return "live"


class FakeGen:
    def __init__(self, data: Path):
        self.data = data
        self.calls = 0

    def multi_asound(self, base, loopback_card):
        from amber import camilla_gen
        return camilla_gen.multi_asound(base, loopback_card)

    def write_all(self):
        self.calls += 1
        p = self.data / "generated" / "active.yml"
        p.parent.mkdir(parents=True, exist_ok=True)
        text = "# GENERATED by amber - do not edit\n"
        if p.exists() and p.read_text() == text:       # like the real write_all: only when the bytes differ
            return []
        p.write_text(text)
        return [p]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(preflight.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(preflight.socket, "create_connection",
                        lambda *a, **k: SimpleNamespace(close=lambda: None))

    repo = tmp_path / "repo"
    (repo / "deps").mkdir(parents=True)
    shutil.copytree(REAL_REPO / "system", repo / "system")
    shutil.copy(REAL_REPO / "deps" / "apt.txt", repo / "deps" / "apt.txt")

    # a fake release archive with a pinned hash
    payload = b"\x7fELF fake camilladsp"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("camilladsp")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    archive = buf.getvalue()
    (repo / "deps" / "binaries.json").write_text(json.dumps([{
        "name": "camilladsp", "version": "9.9.9", "url": "https://example.invalid/c.tar.gz",
        "sha256": hashlib.sha256(archive).hexdigest(), "member": "camilladsp",
        "member_sha256": hashlib.sha256(payload).hexdigest(),
        "install_path": "/usr/local/bin/camilladsp"}]))

    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    (root / "etc/os-release").write_text(
        'PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nID=debian\nVERSION_CODENAME=trixie\n')
    (root / "proc/device-tree").mkdir(parents=True)
    (root / "proc/device-tree/model").write_bytes(b"Raspberry Pi 5 Model B Rev 1.0\0")
    (root / "boot/firmware/overlays").mkdir(parents=True)
    (root / "boot/firmware/kernel8.img").write_bytes(b"k")
    (root / "boot/firmware/initramfs8").write_bytes(b"i")
    (root / "boot/firmware/config.txt").write_text(TRIXIE_CONFIG)
    (root / "home/pi").mkdir(parents=True)
    (root / "proc/sys/kernel/random").mkdir(parents=True)
    (root / "proc/sys/kernel/random/boot_id").write_text("boot-1\n")

    data = tmp_path / "data"
    runner = FakeRunner()
    runner.root = root
    settings = FakeSettings(data)
    gen = FakeGen(data)
    fetches = []

    def fetch(url, dest):
        fetches.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(archive)

    def make(**kw) -> Context:
        args = dict(repo=repo, sysroot=root, live=True, user="pi", uid=1000,
                    home=Path("/home/pi"), runner=runner, data=data, machine="aarch64",
                    core=SimpleNamespace(settings=settings, camilla_gen=gen),
                    fetch=fetch)
        args.update(kw)
        return Context(**args)

    return SimpleNamespace(make=make, runner=runner, settings=settings, gen=gen, root=root, repo=repo,
                           data=data, fetches=fetches, tmp=tmp_path)


@pytest.fixture(autouse=True)
def _no_live_backend(monkeypatch):
    """The installer asks the running backend for its version: tests never talk to a real one."""
    from amber.installer import finish
    monkeypatch.setattr(finish, "running_backend_version", lambda *a, **k: None)
