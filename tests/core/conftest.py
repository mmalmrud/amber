import os
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from amber import paths  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Real defaults/schema, but every writable location lives in tmp_path."""
    data = tmp_path / "data"
    for name, value in {
        "DATA": data, "SETTINGS": data / "settings.json", "STATE": data / "state.json",
        "GENERATED": data / "generated", "ROOM_CORRECTION": data / "room-correction",
        "BACKUPS": data / "backups", "INSTALL_STATE": data / "install-state.json",
        "MIGRATIONS_DIR": tmp_path / "migrations",
    }.items():
        monkeypatch.setattr(paths, name, value)
    (tmp_path / "migrations").mkdir()
    return tmp_path
