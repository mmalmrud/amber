"""Shared state of one installer run, plus the file-writing helper every step uses."""
from __future__ import annotations

import os
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .runner import Runner

REPO = Path(__file__).resolve().parents[3]


class StepError(Exception):
    """A step cannot continue; the message is shown and the run stops."""


@dataclass
class Context:
    repo: Path = REPO
    sysroot: Path = Path("/")          # prefix for every system path (--root)
    live: bool = True                  # False under --root: no sudo/systemctl/apt
    check: bool = False
    yes: bool = False
    interactive: bool = False
    answers: dict = field(default_factory=dict)
    user: str = ""
    uid: int = 0
    home: Path = Path("/")             # logical home of the login user
    runner: Runner = field(default_factory=Runner)
    core: object | None = None         # object with .settings / .camilla_gen (tests inject)
    data: Path | None = None
    machine: str | None = None         # override platform.machine() (tests)
    fetch: object | None = None        # fetch(url, dest_path) (tests)
    # filled while running
    restart: set = field(default_factory=set)         # system units to restart
    user_restart: set = field(default_factory=set)    # user units to restart
    reboot_needed: bool = False
    requirements_changed: bool = False                # install.sh reinstalled the Python requirements
    settings_migrated: bool = False
    units_changed: bool = False
    user_units_changed: bool = False                  # ~/.config/systemd/user changed: --user daemon-reload
    dconf_update: bool = False                        # /etc/dconf/db changed: run `dconf update`
    aloop_check: bool = False                         # /etc/modprobe.d changed: compare the loaded snd-aloop options (installer/aloop.py)
    codename: str = ""
    warnings: list = field(default_factory=list)
    note: str = ""                     # suffix for this step's "ok" line, e.g. "(pending reboot)"
    eeprom_pending: dict | None = None  # {"boot_id", "values"}: EEPROM change awaiting a reboot

    def __post_init__(self):
        if self.data is None:
            self.data = self.repo / "data"
        self.sysroot = Path(self.sysroot)

    # ---- paths -------------------------------------------------------------
    def target(self, logical: str | Path) -> Path:
        """Real path of a logical system path ('/etc/x') under the sysroot."""
        return self.sysroot / str(logical).lstrip("/")

    # ---- templates ---------------------------------------------------------
    def variables(self, extra: dict | None = None) -> dict:
        v = {"AMBER_ROOT": str(self.repo), "AMBER_USER": self.user,
             "AMBER_UID": str(self.uid), "AMBER_HOME": str(self.home)}
        v.update(extra or {})
        return v

    def render(self, text: str, extra: dict | None = None) -> str:
        for k, val in self.variables(extra).items():
            text = text.replace("{{" + k + "}}", val)
        return text

    # ---- files -------------------------------------------------------------
    def write_file(self, logical: str | Path, content: str | bytes, *,
                   mode: int | None = None, root: bool = True, atomic: bool = False) -> bool:
        """Write only when content differs. Returns True if it differs (and, unless
        checking, has now been written). root=True files go through sudo when live;
        atomic=True installs them as <name>.new and then moves that over the file, so a
        crash never leaves a half-written file (for config.txt)."""
        data = content.encode() if isinstance(content, str) else content
        path = self.target(logical)
        try:
            same = path.read_bytes() == data
        except FileNotFoundError:
            same = False
        except PermissionError:
            # e.g. /etc/polkit-1/rules.d is root:polkitd 750: compare as root instead of rewriting
            same = root and self.live and self._same_as_root(path, data)
        if same:
            return False
        if self.check:
            return True
        if mode is None:
            try:
                mode = path.stat().st_mode & 0o777
            except OSError:
                mode = 0o644
        if root and self.live:
            with tempfile.NamedTemporaryFile(delete=False) as tf:
                tf.write(data)
            dest = path.with_name(path.name + ".new") if atomic else path
            try:
                r = self.runner.run(["install", "-D", "-m", f"{mode:o}", "-o", "root",
                                     "-g", "root", tf.name, str(dest)], sudo=True)
            finally:
                os.unlink(tf.name)
            if r.rc == 0 and atomic:
                r = self.runner.run(["mv", "-f", str(dest), str(path)], sudo=True)
            if r.rc != 0:
                raise StepError(f"cannot write {logical}: {r.err.strip()}")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".amber-tmp")
            tmp.write_bytes(data)
            os.chmod(tmp, mode)
            os.replace(tmp, path)
        return True

    def _same_as_root(self, path: Path, data: bytes) -> bool:
        with tempfile.NamedTemporaryFile(delete=False) as tf:
            tf.write(data)
        try:
            return self.runner.run(["cmp", "-s", tf.name, str(path)], sudo=True).rc == 0
        finally:
            os.unlink(tf.name)

    def ensure_dir(self, logical: str | Path) -> bool:
        path = self.target(logical)
        if path.is_dir():
            return False
        if not self.check:
            path.mkdir(parents=True, exist_ok=True)
        return True

    # ---- misc --------------------------------------------------------------
    def warn(self, msg: str):
        self.warnings.append(msg)

    def ask(self, ident: str, prompt: str, choices=None, default=None):
        """Answer for a question: --answers file, then the terminal, then the default."""
        if ident in self.answers:
            return self.answers[ident]
        if self.interactive and not self.yes:
            hint = f" [{default}]" if default is not None else ""
            if choices:
                hint = f" ({'/'.join(str(c) for c in choices)}){hint}"
            while True:
                reply = input(f"{prompt}{hint}: ").strip()
                if not reply and default is not None:
                    return default
                if reply and (not choices or reply in [str(c) for c in choices]):
                    return reply
        if default is not None:
            return default
        raise StepError(f"no answer for required question '{ident}' ({prompt}); "
                        f"use --answers file.json")


def out(msg: str):
    print(msg, file=sys.stdout, flush=True)
