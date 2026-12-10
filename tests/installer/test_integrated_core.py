"""The installer against the real core (amber.settings / amber.camilla_gen), on a fake trixie Pi 5."""
from __future__ import annotations

import pytest

from amber import paths
from amber.installer import __main__ as main_mod

from installer_helpers import TRIXIE_CONFIG, snapshot


@pytest.fixture
def real_core_env(env, monkeypatch):
    """env with the real core; its data dir (settings, generated configs) lives in the test's tmp dir."""
    for name, value in {"DATA": env.data, "SETTINGS": env.data / "settings.json", "STATE": env.data / "state.json",
                        "GENERATED": env.data / "generated", "ROOM_CORRECTION": env.data / "room-correction",
                        "BACKUPS": env.data / "backups", "INSTALL_STATE": env.data / "install-state.json"}.items():
        monkeypatch.setattr(paths, name, value)
    return env


def run(ctx, capsys):
    rc = main_mod.run_steps(ctx, no_reboot_prompt=True)
    return rc, capsys.readouterr().out


def test_two_runs_with_real_core(real_core_env, capsys):
    env = real_core_env
    rc, first = run(env.make(core=None), capsys)
    assert rc == 0 and "error" not in first
    assert "settings" in first and "generated" in first

    mark = len(env.runner.log)
    before = snapshot(env.root, env.data)
    rc, second = run(env.make(core=None), capsys)
    assert rc == 0 and "nothing to do" in second
    assert "changed" not in second and "would change" not in second
    assert env.runner.mutating(mark) == []
    assert snapshot(env.root, env.data) == before

    # CamillaDSP: statefile -> generated active config; no DAC yet, so it plays to a file
    gen = env.data / "generated"
    assert (env.data / "camilladsp-statefile.yml").read_text() == f"config_path: {gen / 'active.yml'}\n"
    assert "type: File" in (gen / "active.yml").read_text()

    # boot config: the amber block is unconditional ([all]), keeps the stock KMS line, no DAC overlay
    text = (env.root / "boot/firmware/config.txt").read_text()
    assert text.startswith(TRIXIE_CONFIG)
    block = text[len(TRIXIE_CONFIG):]
    settings_lines = [l for l in block.splitlines() if l and not l.startswith("#")]
    assert settings_lines[0] == "[all]" and "kernel=kernel8.img" in settings_lines
    assert "dtparam=audio=off" in block and "hifiberry" not in block
    assert text.count("dtoverlay=vc4-kms-v3d") == 1 and "noaudio" not in text
    assert "dtoverlay=rotary-encoder,pin_a=5,pin_b=6,relative_axis=1" in block
    assert "dtoverlay=amber-hp-switch,gpio=16,gpio_pull=up" in block
    assert "dtoverlay=pwm" not in block                                  # the VU backlight is not wired yet

    # session files for the login user
    home = env.root / "home/pi/.config"
    assert "output HDMI-A-1 mode 960x544" in (home / "sway/config").read_text()
    shell = (home / "amber/shell.sh").read_text()
    assert "--app=http://127.0.0.1:8080/" in shell and "--ozone-platform=wayland" in (home / "amber/chromium.sh").read_text()
    assert 'device.name = "~alsa_card.*"' in (home / "wireplumber/wireplumber.conf.d/51-amber.conf").read_text()
    assert "default.clock.rate          = 44100" in (home / "pipewire/pipewire.conf.d/50-amber-loopback.conf").read_text()
    for unit in ("amber-backend", "camilladsp"):
        assert (env.root / f"etc/systemd/system/{unit}.service").exists()
    assert 'subject.user == "pi"' in (env.root / "etc/polkit-1/rules.d/50-amber-power.rules").read_text()
