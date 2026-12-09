import json
import os

from amber import jsonio, paths


def test_paths_are_consistent():
    assert paths.DEFAULTS.parent == paths.CONFIG_DIR == paths.ROOT / "config"
    assert paths.DEFAULTS.exists() and paths.SCHEMA.exists() and paths.MIGRATIONS_DIR.is_dir()
    for p in (paths.SETTINGS, paths.STATE, paths.GENERATED, paths.ROOM_CORRECTION, paths.BACKUPS, paths.INSTALL_STATE):
        assert paths.DATA in p.parents
    assert paths.SHELL_DIR == paths.ROOT / "shell"


def test_read_missing_returns_default(tmp_path):
    assert jsonio.read_json(tmp_path / "nope.json") is None
    assert jsonio.read_json(tmp_path / "nope.json", {"a": 1}) == {"a": 1}


def test_atomic_write_roundtrip_and_overwrite(tmp_path):
    p = tmp_path / "sub" / "x.json"
    jsonio.atomic_write_json(p, {"a": [1, 2], "é": "ü"})
    assert jsonio.read_json(p) == {"a": [1, 2], "é": "ü"}
    assert p.read_text().endswith("\n")
    jsonio.atomic_write_json(p, {"b": 1})
    assert json.loads(p.read_text()) == {"b": 1}
    assert os.listdir(p.parent) == ["x.json"]


def test_failed_write_keeps_old_file(tmp_path):
    p = tmp_path / "x.json"
    jsonio.atomic_write_json(p, {"ok": True})
    try:
        jsonio.atomic_write_json(p, {"bad": object()})
    except TypeError:
        pass
    assert jsonio.read_json(p) == {"ok": True}
    assert os.listdir(tmp_path) == ["x.json"]
