import json
import re

import pytest

from amber import paths, settings

M2 = '''
def migrate(data, ctx):
    data.setdefault("display", {})["glow"] = "high"
    return data
'''
M3_ASK = '''
def migrate(data, ctx):
    unit = ctx.ask("unit", "Which unit?", ["a", "b"], default=None)
    data["unit"] = {"name": unit}
    return data
'''
M3_DEFAULT = M3_ASK.replace("default=None", 'default="a"')


@pytest.fixture
def mini(env, monkeypatch):
    """A tiny schema at version 3 with its own defaults, settings file at version 1."""
    schema = {"schema_version": 3, "keys": {
        "display.glow": {"type": "enum", "values": ["off", "high"], "ui": True, "apply": "live", "label": "g"},
        "unit.name": {"type": "enum", "values": ["a", "b"], "ui": False, "apply": "live"}}}
    (env / "schema.json").write_text(json.dumps(schema))
    (env / "defaults.json").write_text(json.dumps({"display": {"glow": "off"}, "unit": {"name": "a"}}))
    monkeypatch.setattr(paths, "SCHEMA", env / "schema.json")
    monkeypatch.setattr(paths, "DEFAULTS", env / "defaults.json")
    paths.SETTINGS.parent.mkdir(parents=True)
    paths.SETTINGS.write_text(json.dumps({"schema_version": 1, "values": {}}))
    return env


def put(env, name, body):
    (env / "migrations" / name).write_text(body)


def test_real_repo_migrations_are_current(env, monkeypatch):
    real = paths.ROOT / "config" / "migrations"
    assert [f.name for f in sorted(real.glob("m[0-9][0-9][0-9][0-9]_*.py"))] == ["m0002_drop_webplayer_settings.py", "m0003_output_routing.py"]
    assert settings.load_schema()["schema_version"] == 3
    settings.set_value("display.glow", "low")
    assert settings.needs_migration() is False
    report = settings.migrate()
    assert report.applied == [] and report.backup is None


def test_m0002_drops_the_web_player_settings(env, monkeypatch):
    """Existing settings.json files from schema 1 lose the removed apps.* keys (and only those)."""
    monkeypatch.setattr(paths, "MIGRATIONS_DIR", paths.ROOT / "config" / "migrations")
    old = {"display": {"glow": "low"}, "apps": {"user_agent": "desktop", "extension_id": "x" * 32, "launcher": "~/my.sh",
           "spotify": {"mode": "webplayer", "zoom": 1.5, "filter": "none"}, "youtube": {"url": "https://example.org/"},
           "spotify_login": {"url": "http://127.0.0.1:9999/spotify/login"}}}
    paths.SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    paths.SETTINGS.write_text(json.dumps({"schema_version": 1, "values": old}))
    assert settings.needs_migration()
    report = settings.migrate()
    assert report.applied == ["m0002_drop_webplayer_settings.py", "m0003_output_routing.py"] and report.backup is not None
    doc = json.loads(paths.SETTINGS.read_text())
    assert doc == {"schema_version": 3, "values": {"display": {"glow": "low"}, "apps": {
        "launcher": "~/my.sh", "spotify_login": {"url": "http://127.0.0.1:9999/spotify/login"}}}}
    assert settings.validate(doc["values"]) == [] and settings.needs_migration() is False
    paths.SETTINGS.write_text(json.dumps({"schema_version": 1, "values": {"apps": {"spotify": {"zoom": 2}}}}))
    settings.migrate()
    assert json.loads(paths.SETTINGS.read_text()) == {"schema_version": 3, "values": {}}      # an emptied apps section is removed


def test_no_file_means_nothing_to_do(env):
    assert settings.needs_migration() is False


def test_runs_in_order_backs_up_and_writes_atomically(mini):
    put(mini, "m0002_glow.py", M2)
    put(mini, "m0003_unit.py", M3_DEFAULT)
    assert settings.needs_migration()
    before = paths.SETTINGS.read_bytes()
    report = settings.migrate()
    assert report.applied == ["m0002_glow.py", "m0003_unit.py"]
    assert (report.from_version, report.to_version) == (1, 3)
    assert re.fullmatch(r"settings\.json\.bak-v1-\d{8}T\d{6}Z", report.backup.name)
    assert report.backup.parent == paths.BACKUPS and report.backup.read_bytes() == before
    doc = json.loads(paths.SETTINGS.read_text())
    assert doc == {"schema_version": 3, "values": {"display": {"glow": "high"}, "unit": {"name": "a"}}}
    assert not list(paths.SETTINGS.parent.glob(".*.tmp")), "temp files must be cleaned up"
    assert settings.needs_migration() is False


def test_only_pending_migrations_run(mini):
    paths.SETTINGS.write_text(json.dumps({"schema_version": 2, "values": {}}))
    put(mini, "m0002_glow.py", M2.replace("high", "off") + "\nraise RuntimeError('must not run')")
    put(mini, "m0003_unit.py", M3_DEFAULT)
    report = settings.migrate()
    assert report.applied == ["m0003_unit.py"]
    assert report.backup.name.startswith("settings.json.bak-v2-")


def test_answers_dict_wins(mini):
    put(mini, "m0002_glow.py", M2)
    put(mini, "m0003_unit.py", M3_ASK)
    asked = []
    report = settings.migrate(ask=lambda *a: asked.append(a) or "a", answers={"unit": "b"})
    assert asked == [] and report.answers == {"unit": "b"}
    assert settings.load_user()["unit"] == {"name": "b"}


def test_ask_callable_receives_question(mini):
    put(mini, "m0002_glow.py", M2)
    put(mini, "m0003_unit.py", M3_ASK)
    asked = []

    def ask(id, prompt, choices, default):
        asked.append((id, prompt, choices, default))
        return "b"

    report = settings.migrate(ask=ask)
    assert asked == [("unit", "Which unit?", ["a", "b"], None)]
    assert report.answers == {"unit": "b"}


def test_default_used_without_ask(mini):
    put(mini, "m0002_glow.py", M2)
    put(mini, "m0003_unit.py", M3_DEFAULT)
    assert settings.migrate().answers == {"unit": "a"}


def test_required_answer_without_default_or_ask_fails_cleanly(mini):
    put(mini, "m0002_glow.py", M2)
    put(mini, "m0003_unit.py", M3_ASK)
    before = paths.SETTINGS.read_bytes()
    with pytest.raises(settings.SettingsError, match="unit"):
        settings.migrate()
    assert paths.SETTINGS.read_bytes() == before
    assert not paths.BACKUPS.exists() or not list(paths.BACKUPS.iterdir())
    assert settings.needs_migration()


def test_ask_returning_nothing_falls_back_to_default(mini):
    put(mini, "m0002_glow.py", M2)
    put(mini, "m0003_unit.py", M3_DEFAULT)
    assert settings.migrate(ask=lambda *a: None).answers == {"unit": "a"}


def test_missing_migration_file(mini):
    put(mini, "m0003_unit.py", M3_DEFAULT)
    with pytest.raises(settings.SettingsError, match=r"\[2\]"):
        settings.migrate()


def test_invalid_result_is_rejected_and_nothing_written(mini):
    put(mini, "m0002_glow.py", M2.replace('"high"', '"purple"'))
    put(mini, "m0003_unit.py", M3_DEFAULT)
    before = paths.SETTINGS.read_bytes()
    with pytest.raises(settings.SettingsError, match="invalid"):
        settings.migrate()
    assert paths.SETTINGS.read_bytes() == before


def test_settings_newer_than_software(mini):
    paths.SETTINGS.write_text(json.dumps({"schema_version": 9, "values": {}}))
    with pytest.raises(settings.SettingsError, match="newer"):
        settings.needs_migration()
