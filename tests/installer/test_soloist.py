"""Soloist installer step, updater policy, units."""
import io
import json
import os
import stat
import tarfile
import time
from pathlib import Path

import pytest

from amber import soloist_update as su
from amber.installer import soloist as step
from amber.installer import system_files, finish
from amber.installer.context import Context

NOW = 1796817672 + 5 * 86400


def vline(build=1796817672, date="20261209", ver="2.0.0.15"):
    return f"soloist {ver} build {build} ({date}) (g9ed23c064a) (linux/aarch64)\n"


def archive(text: str, name="soloist") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for n, data in ((name, text.encode()), ("CHANGELOG.md", b"x")):
            i = tarfile.TarInfo(n)
            i.size = len(data)
            i.mode = 0o755
            tf.addfile(i, io.BytesIO(data))
    return buf.getvalue()


def fake_version(path: Path):
    try:
        return su.parse_version(Path(path).read_text())
    except (OSError, UnicodeDecodeError):
        return None


@pytest.fixture
def served(monkeypatch):
    """What the 'server' hands out; tests change served.text."""
    class S:
        text = vline()
        urls = []
    s = S()

    def fetch(url, dest):
        s.urls.append(url)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(archive(s.text))
    s.fetch = fetch
    monkeypatch.setattr(su, "default_fetch", fetch)
    monkeypatch.setattr(su, "run_version", fake_version)
    return s


def test_parse_version_and_expiry():
    v = su.parse_version("soloist 2.0.0.15 build 1796817672 (20261209) (g9ed23c064a) (linux/aarch64)")
    assert (v.version, v.build, v.date) == ("2.0.0.15", 1796817672, "20261209")
    assert v.days_left(1796817672) == 90
    assert v.days_left(1796817672 + 100 * 86400) < 0
    assert su.parse_version("garbage") is None
    assert su.arch_name("aarch64") == "arm64" and su.arch_name("armv7l") == "arm32" and su.arch_name("x86_64") == "x86_64"
    assert su.arch_name("riscv64") is None
    assert su.download_url("arm64") == "https://soloist-builds.spotifycdn.com/soloist_release_arm64.tar.gz"


def test_extract_rejects_bad_archives(tmp_path):
    bad = tmp_path / "a.tar.gz"
    bad.write_bytes(archive("x", name="evil/../soloist"))
    with pytest.raises(su.SoloistError):
        su.extract_binary(bad, tmp_path / "out")
    bad.write_bytes(b"not a tar")
    with pytest.raises(su.SoloistError):
        su.extract_binary(bad, tmp_path / "out")


def test_fetch_and_install_only_when_different(tmp_path, served):
    binary, cache = tmp_path / "bin" / "soloist", tmp_path / "cache"
    r = su.fetch_and_install(binary, cache, arch="arm64")
    assert r.changed and binary.read_text() == vline() and os.access(binary, os.X_OK)
    assert not list(cache.iterdir())                     # candidate and archive cleaned up
    before = binary.stat().st_ino
    r = su.fetch_and_install(binary, cache, arch="arm64")
    assert not r.changed and binary.stat().st_ino == before
    served.text = vline(build=1796817672 + 86400 * 10, date="20261219", ver="2.0.0.16")
    r = su.fetch_and_install(binary, cache, arch="arm64")
    assert r.changed and r.previous.version == "2.0.0.15" and "2.0.0.16" in binary.read_text()
    served.text = vline()                                # older build offered: never downgrade
    r = su.fetch_and_install(binary, cache, arch="arm64")
    assert not r.changed and "2.0.0.16" in binary.read_text()


def test_candidate_that_does_not_run_is_refused(tmp_path, served):
    served.text = "not a soloist\n"
    binary = tmp_path / "soloist"
    binary.write_text(vline())
    with pytest.raises(su.SoloistError):
        su.fetch_and_install(binary, tmp_path / "c", arch="arm64")
    assert binary.read_text() == vline()


def update(tmp_path, served, *, playing, restarts, ver_days=10):
    state = tmp_path / "data" / "install-state.json"
    return su.run_update(binary=tmp_path / "soloist", cache_dir=tmp_path / "c", state_path=state, arch="arm64",
                         playing=lambda: playing, restart=lambda: restarts.append(1) or True, now=lambda: NOW), state


def test_timer_restarts_when_idle_and_defers_while_playing(tmp_path, served):
    (tmp_path / "soloist").write_text(vline(build=NOW - 20 * 86400, date="20261120", ver="2.0.0.10"))
    restarts = []
    rc, state = update(tmp_path, served, playing=True, restarts=restarts)
    assert rc == 0 and restarts == []                    # installed, restart deferred
    sec = json.loads(state.read_text())["soloist"]
    assert sec["restart_pending"] and sec["version"] == "2.0.0.15"
    rc, _ = update(tmp_path, served, playing=True, restarts=restarts)
    assert restarts == []                                # still playing
    rc, _ = update(tmp_path, served, playing=False, restarts=restarts)
    assert restarts == [1]
    assert json.loads(state.read_text())["soloist"]["restart_pending"] is False
    update(tmp_path, served, playing=False, restarts=restarts)
    assert restarts == [1]                               # nothing changed, no restart


def test_restart_forced_when_running_build_is_about_to_expire(tmp_path, served):
    (tmp_path / "soloist").write_text(vline(build=NOW - 85 * 86400, date="20260901", ver="2.0.0.1"))
    restarts = []
    update(tmp_path, served, playing=True, restarts=restarts)
    assert restarts == [1]


def test_failed_download_keeps_binary_and_returns_1(tmp_path, monkeypatch):
    (tmp_path / "soloist").write_text(vline())
    monkeypatch.setattr(su, "run_version", fake_version)

    def boom(url, dest):
        raise OSError("offline")
    rc = su.run_update(binary=tmp_path / "soloist", cache_dir=tmp_path / "c", state_path=tmp_path / "s.json",
                       arch="arm64", fetch=boom, playing=lambda: False, restart=lambda: True, now=lambda: NOW)
    assert rc == 1 and (tmp_path / "soloist").read_text() == vline()


# ---- installer step
def test_step_installs_with_key_and_never_echoes_it(env, served, capsys):
    ctx = env.make(answers={"soloist_api_key": "sk-secret-123456"}, fetch=served.fetch)
    changes = step.run(ctx)
    keyfile = env.data / "secrets" / "soloist.env"
    assert keyfile.read_text() == "SOLOIST_API_KEY=sk-secret-123456\n"
    assert stat.S_IMODE(keyfile.stat().st_mode) == 0o600
    binary = env.root / "home/pi/.local/bin/soloist"
    assert binary.read_text() == vline()
    assert any("installed soloist 2.0.0.15" in c for c in changes)
    assert "sk-secret" not in "\n".join(changes) + capsys.readouterr().out + "\n".join(ctx.warnings)
    assert "amber-soloist.service" in ctx.user_restart
    rec = json.loads((env.data / "install-state.json").read_text())["soloist"]
    assert rec["version"] == "2.0.0.15" and rec["build_date"] == "20261209"
    # second run: nothing changes, no new download
    n = len(served.urls)
    ctx2 = env.make(fetch=served.fetch)
    assert step.run(ctx2) == [] and len(served.urls) == n


def test_step_stores_the_key_in_soloists_store_via_stdin(env, served, capsys):
    ctx = env.make(answers={"soloist_api_key": "sk-secret-123456"}, fetch=served.fetch)
    changes = step.run(ctx)
    calls = [c for c in env.runner.log if c[-1] == "setup-api-key"]
    assert calls == [[str(env.root / "home/pi/.local/bin/soloist"), "setup-api-key"]]   # the key is not an argument
    i = env.runner.log.index(calls[0])
    assert env.runner.log[i - 1] == ["systemctl", "--user", "stop", "amber-soloist.service"]   # it holds the data-dir lock
    assert env.runner.stored_key == "sk-secret-123456"
    assert any("key store" in c for c in changes) and "amber-soloist.service" in ctx.user_restart
    state = (env.data / "install-state.json").read_text()
    assert "sk-secret" not in state and json.loads(state)["soloist"]["key_fp"] == step.key_fingerprint("sk-secret-123456")
    assert "sk-secret" not in "\n".join(changes) + capsys.readouterr().out + "\n".join(ctx.warnings)
    # unchanged key and store present: nothing to do
    assert step.run(env.make(fetch=served.fetch)) == []
    assert len([c for c in env.runner.log if c[-1] == "setup-api-key"]) == 1
    # a new key in soloist.env is stored again
    step.write_key(env.data / "secrets" / "soloist.env", "sk-other-654321")
    ctx = env.make(fetch=served.fetch)
    assert any("key store" in c for c in step.run(ctx)) and env.runner.stored_key == "sk-other-654321"
    # the store vanished (data dir wiped): stored again
    (env.root / "home/pi/.local/share/soloist/credentials/api_key").unlink()
    assert any("key store" in c for c in step.run(env.make(fetch=served.fetch)))


def test_step_key_store_check_mode_and_failure(env, served):
    step.run(env.make(answers={"soloist_api_key": "sk-secret-123456"}, fetch=served.fetch))
    (env.root / "home/pi/.local/share/soloist/credentials/api_key").unlink()
    n = len(env.runner.log)
    assert any("key store" in c for c in step.run(env.make(check=True, fetch=served.fetch)))
    assert not any(c[-1] == "setup-api-key" for c in env.runner.log[n:])            # --check changes nothing
    env.runner.fail.add(str(env.root / "home/pi/.local/bin/soloist"))
    ctx = env.make(fetch=served.fetch)
    assert not any("key store" in c for c in step.run(ctx))
    assert any("setup-api-key failed" in w for w in ctx.warnings)


def test_step_without_key_warns_and_skips(env, served):
    ctx = env.make(yes=True, fetch=served.fetch)
    assert step.run(ctx) == []
    assert any("Spotify (Soloist) skipped" in w and "soloist.env" in w for w in ctx.warnings)
    assert not (env.root / "home/pi/.local/bin/soloist").exists() and served.urls == []


def test_step_rejects_odd_key(env, served):
    ctx = env.make(answers={"soloist_api_key": 'bad key"'}, fetch=served.fetch)
    step.run(ctx)
    assert not (env.data / "secrets" / "soloist.env").exists()


def test_step_check_mode_changes_nothing(env, served):
    ctx = env.make(check=True, fetch=served.fetch)
    changes = step.run(ctx)
    assert "ask for the Soloist API key" in changes and served.urls == []
    assert not (env.data / "secrets").exists()


def test_step_unsupported_machine(env, served):
    ctx = env.make(machine="riscv64", fetch=served.fetch, answers={"soloist_api_key": "abcdefgh1234"})
    step.run(ctx)
    assert any("no Soloist build" in w for w in ctx.warnings) and served.urls == []


def test_step_download_failure_is_a_warning(env, monkeypatch):
    def boom(url, dest):
        raise OSError("offline")
    ctx = env.make(answers={"soloist_api_key": "abcdefgh1234"}, fetch=boom)
    assert not any("installed" in c for c in step.run(ctx))
    assert any("download failed" in w for w in ctx.warnings)


# ---- units
def test_units_rendered_and_enabled(env):
    ctx = env.make()
    ctx.core.settings.effective = lambda: {"audio": {"sample_rate": 44100},
                                           "spotify": {"device_name": 'My "Amp" 50%', "ws_port": 9191}}
    system_files.run(ctx)
    udir = env.root / "home/pi/.config/systemd/user"
    unit = (udir / "amber-soloist.service").read_text()
    assert "EnvironmentFile" not in unit and "SOLOIST_API_KEY" not in unit and " -k " not in unit   # key not on the command line
    assert "ConditionPathExists=/home/pi/.local/share/soloist/credentials/api_key" in unit
    assert '-n "My \\"Amp\\" 50%%"' in unit and "--ws 127.0.0.1:9191" in unit
    assert "--audio-device amber_loopback" in unit
    assert "{{" not in unit and "After=pipewire.service wireplumber.service" in unit
    assert "Restart=always" in unit and "RestartSec=5" in unit and "$$EXIT_STATUS" in unit
    assert (udir / "default.target.wants/amber-soloist.service").is_symlink()
    assert (udir / "timers.target.wants/amber-soloist-update.timer").is_symlink()
    timer = (udir / "amber-soloist-update.timer").read_text()
    assert "OnBootSec=5min" in timer and "OnCalendar=weekly" in timer and "Persistent=true" in timer
    assert "amber.soloist_update" in (udir / "amber-soloist-update.service").read_text()
    assert "amber-soloist-update.service" not in ctx.user_restart      # restarting it would run an update
    assert "amber-soloist.service" in ctx.user_restart
    assert system_files.run(env.make()) == []                          # idempotent


def test_retired_wireplumber_lua_config_is_removed(env):
    old = env.root / "home/pi/.config/wireplumber/main.lua.d/51-amber.lua"
    other = env.root / "home/pi/.config/wireplumber/main.lua.d/50-mine.lua"
    old.parent.mkdir(parents=True)
    old.write_text("-- old\n")
    other.write_text("-- not ours\n")
    ctx = env.make(check=True, codename="trixie")
    assert any("51-amber.lua" in c for c in system_files.run(ctx)) and old.exists()    # --check changes nothing
    ctx = env.make(codename="trixie")
    system_files.run(ctx)
    assert not old.exists() and other.exists()                                         # exactly that file
    assert "wireplumber.service" in ctx.user_restart
    assert not any("51-amber" in c for c in system_files.run(env.make(codename="trixie")))   # convergent, and not written again
    assert not old.exists()


def test_wireplumber_lua_config_is_installed_on_bookworm(env):
    system_files.run(env.make(codename="bookworm"))
    assert (env.root / "home/pi/.config/wireplumber/main.lua.d/51-amber.lua").is_file()


def test_write_state_keeps_soloist_section(env):
    ctx = env.make()
    su.record_state(env.data / "install-state.json", su.parse_version(vline()), now=1)
    finish.write_state(ctx, True)
    assert json.loads((env.data / "install-state.json").read_text())["soloist"]["version"] == "2.0.0.15"
