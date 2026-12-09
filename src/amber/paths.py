"""Filesystem locations. Everything derives from the repo root.

Override the root with env AMBER_ROOT and the data dir with AMBER_DATA (tests).
Other modules read these as ``paths.NAME`` at call time so tests can patch them.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(os.environ.get("AMBER_ROOT") or Path(__file__).resolve().parents[2]).resolve()
CONFIG_DIR = ROOT / "config"
DEFAULTS = CONFIG_DIR / "defaults.json"
SCHEMA = CONFIG_DIR / "schema.json"
MIGRATIONS_DIR = CONFIG_DIR / "migrations"
SHELL_DIR = ROOT / "shell"

DATA = Path(os.environ.get("AMBER_DATA") or ROOT / "data")
SETTINGS = DATA / "settings.json"
STATE = DATA / "state.json"
GENERATED = DATA / "generated"
ROOM_CORRECTION = DATA / "room-correction"  # <mode>.json per output mode
BACKUPS = DATA / "backups"
INSTALL_STATE = DATA / "install-state.json"
