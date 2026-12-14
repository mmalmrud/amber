from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from amber.installer import __main__ as main_mod
from amber.installer import apt, boot_config, finish, preflight, system_files
from amber.installer.context import StepError

from installer_helpers import REAL_REPO, TRIXIE_CONFIG, snapshot


def run(ctx, capsys):
    rc = main_mod.run_steps(ctx, no_reboot_prompt=True)
    return rc, capsys.readouterr().out


def test_first_run_installs_then_second_run_changes_nothing(env, capsys):
    rc, first = run(env.make(), capsys)
    assert rc == 0 and "changed:" in first
    assert (env.root / "usr/local/bin/camilladsp").read_bytes().startswith(b"\x7fELF")
    assert (env.root / "etc/systemd/system/camilladsp.service").exists()

    mark = len(env.runner.log)
    before = snapshot(env.root, env.data)
    rc, second = run(env.make(), capsys)
    assert rc == 0
    assert "changed" not in second and "would change" not in second
    assert "nothing to do" in second
    assert env.runner.mutating(mark) == []
    assert snapshot(env.root, env.data) == before


def test_check_changes_nothing(env, capsys):
    mark = len(env.runner.log)
    before = snapshot(env.root, env.data, env.tmp / "repo")
    rc, out = run(env.make(check=True), capsys)
    assert rc == 0 and "would change" in out and "changed:" not in out
    assert env.runner.mutating(mark) == []
    assert snapshot(env.root, env.data, env.tmp / "repo") == before


def test_template_substitution(env, capsys):
    run(env.make(), capsys)
    unit = (env.root / "etc/systemd/system/amber-backend.service").read_text()
    assert f"User=pi" in unit and f"{env.repo}/.venv/bin/python -m amber.backend" in unit
    assert "/run/user/1000" in unit
    for p in (env.root / "etc").rglob("*"):
        if p.is_file():
            assert "{{" not in p.read_text(), p
    sway = (env.root / "home/pi/.config/sway/config").read_text()
    assert "/home/pi/.config/amber/shell.sh" in sway and "{{" not in sway
    shell = env.root / "home/pi/.config/amber/shell.sh"
    assert f"--user-data-dir={env.repo}/data/chromium-profile" in (shell.parent / "chromium.sh").read_text()
    assert shell.stat().st_mode & 0o111
    assert "48000" in (env.root / "home/pi/.config/pipewire/pipewire.conf.d/50-amber-loopback.conf").read_text()
    assert "music_directory    \"/home/pi/music\"" in (env.root / "home/pi/.config/mpd/mpd.conf").read_text()
    assert (env.root / "home/pi/music").is_dir()


def test_mpd_unit_is_restarted_on_failure(env, capsys):
    run(env.make(), capsys)
    conf = (env.root / "home/pi/.config/systemd/user/mpd.service.d/amber.conf").read_text()
    assert "Restart=on-failure" in conf and "RestartSec=2" in conf and "[Service]" in conf


def test_mpd_dirs_that_can_hold_nas_logins_are_private(env, capsys):
    run(env.make(), capsys)
    d = env.root / "home/pi/.config/mpd"
    d.chmod(0o755)
    run(env.make(), capsys)
    assert (d.stat().st_mode & 0o777) == 0o700 and ((d / "cache").stat().st_mode & 0o777) == 0o700


def test_changed_unit_marks_only_its_service(env, capsys):
    run(env.make(), capsys)
    (env.root / "etc/systemd/system/camilladsp.service").write_text("stale")
    mark = len(env.runner.log)
    run(env.make(), capsys)
    restarts = [c[-1] for c in env.runner.log[mark:] if c[:2] == ["systemctl", "restart"]]
    assert restarts == ["camilladsp.service"]
    assert ["systemctl", "daemon-reload"] in env.runner.log[mark:]


def test_boot_block_replaced_wholesale_and_surroundings_kept(env, capsys):
    cfg = env.root / "boot/firmware/config.txt"
    original = "# top\ndtparam=i2c_arm=on\n# BEGIN amber\nstale=1\n# END amber\n[all]\nenable_uart=1\n"
    cfg.write_text(original)
    run(env.make(), capsys)
    text = cfg.read_text()
    assert text.startswith("# top\ndtparam=i2c_arm=on\n# BEGIN amber\n")
    assert text.endswith("# END amber\n[all]\nenable_uart=1\n")
    assert "stale=1" not in text
    assert text.count("# BEGIN amber") == 1
    assert "kernel=kernel8.img" in text
    assert "dtoverlay=rotary-encoder,pin_a=5,pin_b=6,relative_axis=1" in text
    assert "dtoverlay=gpio-key,gpio=17,keycode=164,gpio_pull=up" in text
    assert "dtoverlay=amber-hp-switch,gpio=16" in text
    assert (env.data / "backups/config.txt.pre-amber").read_text() == original

    # backup is made once only
    cfg.write_text("changed again\n")
    run(env.make(), capsys)
    assert (env.data / "backups/config.txt.pre-amber").read_text() == original
    assert (env.root / "boot/firmware/overlays/amber-hp-switch.dtbo").exists()


def test_boot_block_on_trixie_config(env, capsys):
    cfg = env.root / "boot/firmware/config.txt"
    run(env.make(), capsys)
    text = cfg.read_text()
    assert text.startswith(TRIXIE_CONFIG)
    block = text[len(TRIXIE_CONFIG):].split("# BEGIN amber\n")[1]
    assert block.startswith("# Managed by amber") and "\n[all]\n" in block.split("kernel=")[0]
    assert "kernel=kernel8.img" in block and "dtparam=audio=off" in block
    assert not any(l.startswith("dtoverlay=vc4") for l in block.splitlines())      # no second KMS overlay line


def test_missing_kernel8_is_not_selected(env, capsys):
    (env.root / "boot/firmware/kernel8.img").unlink()
    rc, out = run(env.make(), capsys)
    assert rc == 0 and "kernel8.img not found" in out
    assert "kernel=" not in (env.root / "boot/firmware/config.txt").read_text()


def test_wireplumber_disables_hdmi_audio_cards(env, capsys):
    run(env.make(), capsys)
    wp = (env.root / "home/pi/.config/wireplumber/wireplumber.conf.d/51-amber.conf").read_text()
    assert 'device.name = "~alsa_card.*"' in wp and "device.disabled = true" in wp


def test_dac_overlay_only_when_present(env, capsys):
    cfg = env.root / "boot/firmware/config.txt"
    run(env.make(), capsys)
    assert "hifiberry" not in cfg.read_text()
    env.settings.dac_present = True
    run(env.make(), capsys)
    assert "dtoverlay=hifiberry-dac8x\n" in cfg.read_text()
    env.settings.dac_present = False
    run(env.make(), capsys)
    assert "hifiberry" not in cfg.read_text()


def test_render_block_pins_from_settings():
    tpl = (REAL_REPO / "system/boot-config.block").read_text()
    out = boot_config.render_block(tpl, {"hardware": {"gpio": {"encoder_a": 7, "encoder_push": 8}}})
    assert "pin_a=7,pin_b=6" in out and "gpio=8," in out


def test_backlight_pwm_overlay_only_when_present(env, capsys):
    cfg = env.root / "boot/firmware/config.txt"
    run(env.make(), capsys)
    assert "dtoverlay=pwm" not in cfg.read_text()                      # default: backlight not wired
    env.settings.backlight_present = True
    run(env.make(), capsys)
    assert "dtoverlay=pwm,pin=12,func=4\n" in cfg.read_text()
    env.settings.backlight_present = False
    run(env.make(), capsys)
    assert "dtoverlay=pwm" not in cfg.read_text()                      # convergent: switching it off removes the line


def test_backlight_pin_from_settings():
    tpl = (REAL_REPO / "system/boot-config.block").read_text()
    on = {"hardware": {"vu_backlight_present": True, "gpio": {"vu_backlight": 13}}}
    assert "dtoverlay=pwm,pin=13,func=4\n" in boot_config.render_block(tpl, on)
    assert "dtoverlay=pwm" not in boot_config.render_block(tpl, {"hardware": {"gpio": {"vu_backlight": 13}}})


def test_default_pins_match_defaults_json():
    gpio = json.loads((REAL_REPO / "config/defaults.json").read_text())["hardware"]["gpio"]
    assert boot_config.DEFAULT_PINS == {"encoder_a": gpio["encoder_a"], "encoder_b": gpio["encoder_b"],
                                        "push": gpio["encoder_push"], "headphone": gpio["headphone_detect"],
                                        "backlight": gpio["vu_backlight"]}
    assert not any(isinstance(p, int) and (p <= 3 or 18 <= p <= 27) for p in gpio.values())


def test_reserved_pin_override_warns(env, capsys):
    env.settings.gpio = {"encoder_a": 22}
    rc, out = run(env.make(), capsys)
    assert rc == 0 and "GPIO 22 is reserved" in out


def test_replace_block_appends_when_missing():
    assert system_files.replace_block("a\n", "x") == "a\n\n# BEGIN amber\nx\n# END amber\n"
    assert system_files.replace_block("", "x") == "# BEGIN amber\nx\n# END amber\n"


def test_profile_hook_idempotent_and_prefers_existing_file(env, capsys):
    prof = env.root / "home/pi/.profile"
    prof.write_text("# mine\n")
    run(env.make(), capsys)
    run(env.make(), capsys)
    text = prof.read_text()
    assert text.startswith("# mine\n") and text.count("exec sway") == 1
    assert not (env.root / "home/pi/.bash_profile").exists()


def test_eeprom_applied_only_when_different_and_never_power_off_on_halt(env, capsys):
    run(env.make(), capsys)
    assert len(env.runner.eeprom_applied) == 1
    applied = env.runner.eeprom_applied[0]
    assert applied["PSU_MAX_CURRENT"] == "5000"
    assert applied["POWER_OFF_ON_HALT"] == "0"           # untouched
    assert applied["BOOT_ORDER"] == "0xf461"
    rc, out = run(env.make(), capsys)
    assert len(env.runner.eeprom_applied) == 1
    assert "ok (pending reboot)" in out                   # old values still shown before the reboot
    run(env.make(), capsys)
    assert len(env.runner.eeprom_applied) == 1            # stays pending, not re-applied
    env.runner.reboot(env.root, "boot-2")
    rc, out = run(env.make(), capsys)
    assert len(env.runner.eeprom_applied) == 1 and "EEPROM" not in out
    # a failed flash (old values back after a reboot) is applied again
    env.runner.eeprom = {"BOOT_ORDER": "0xf461"}
    run(env.make(), capsys)
    assert len(env.runner.eeprom_applied) == 2


def test_root_only_dir_file_compared_with_sudo_not_rewritten(env, capsys, monkeypatch):
    from pathlib import Path
    run(env.make(), capsys)
    rules = env.root / "etc/polkit-1/rules.d/50-amber-power.rules"
    real = Path.read_bytes

    def denied(self):
        if self == rules:
            raise PermissionError(13, "denied")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", denied)
    mark = len(env.runner.log)
    rc, out = run(env.make(), capsys)
    assert "50-amber-power.rules" not in out and env.runner.mutating(mark) == []
    assert any(c[0] == "cmp" for c in env.runner.log[mark:])
    rules.write_text("stale")                             # really different: rewritten, 0644
    rc, out = run(env.make(), capsys)
    assert "50-amber-power.rules" in out and (rules.stat().st_mode & 0o777) == 0o644


def test_apt_installs_only_missing_with_one_update_and_alias(env):
    entries = apt.parse((REAL_REPO / "deps/apt.txt").read_text())
    names = {a for alts in entries for a in alts}
    env.runner.installed = names - {"sway", "chromium", "chromium-browser"}
    env.runner.unavailable = {"chromium"}
    ctx = env.make()
    assert apt.run(ctx)
    installs = [c for c in env.runner.log if c[:2] == ["apt-get", "install"]]
    assert len(installs) == 1 and installs[0][-2:] == ["sway", "chromium-browser"] or \
        set(installs[0][-2:]) == {"sway", "chromium-browser"}
    assert sum(1 for c in env.runner.log if c == ["apt-get", "update"]) == 1
    mark = len(env.runner.log)
    env.runner.installed |= {"chromium-browser"}
    assert apt.run(env.make()) == []
    assert env.runner.mutating(mark) == []


def test_binary_checksum_mismatch_fails(env, capsys):
    ctx = env.make()
    def bad(url, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"not the archive")
    ctx.fetch = bad
    rc, out = run(ctx, capsys)
    assert rc == 1 and "sha256" in out
    assert not (env.root / "usr/local/bin/camilladsp").exists()


def test_binary_not_downloaded_again(env, capsys):
    run(env.make(), capsys)
    run(env.make(), capsys)
    assert len(env.fetches) == 1


def test_users_added_to_groups(env, capsys):
    run(env.make(), capsys)
    assert {"audio", "video", "input", "render", "gpio", "bluetooth"} <= env.runner.groups


def test_preflight_fails_on_wrong_arch_and_warns_on_other_pi(env):
    with pytest.raises(StepError):
        preflight.run(env.make(machine="x86_64"))
    (env.root / "proc/device-tree/model").write_bytes(b"Raspberry Pi 4 Model B\0")
    ctx = env.make()
    preflight.run(ctx)
    assert any("not a Raspberry Pi 5" in w for w in ctx.warnings)
    (env.root / "etc/os-release").write_text("ID=fedora\n")
    with pytest.raises(StepError):
        preflight.run(env.make())


def test_yes_fails_on_required_answer_without_default(env, capsys):
    env.settings.required = [{"key": "audio.speaker_model", "prompt": "Speakers?"}]
    rc, out = run(env.make(yes=True), capsys)
    assert rc == 1 and "audio.speaker_model" in out
    rc, out = run(env.make(yes=True, answers={"audio.speaker_model": "pensil"}), capsys)
    assert rc == 0 and ("audio.speaker_model", "pensil") in env.settings.set_calls


def test_generated_config_change_marks_camilladsp(env, capsys):
    run(env.make(), capsys)
    (env.data / "generated/active.yml").unlink()
    mark = len(env.runner.log)
    run(env.make(), capsys)
    restarts = [c[-1] for c in env.runner.log[mark:] if c[:2] == ["systemctl", "restart"]]
    assert restarts == ["camilladsp.service"]


def test_second_install_does_not_regenerate_or_restart_camilladsp(env, capsys):
    run(env.make(), capsys)
    active = env.data / "generated/active.yml"
    active.write_text("# the running backend rewrote this with its extra-output blocks\n")   # differs from the installer's own render
    mark = len(env.runner.log)
    rc, out = run(env.make(), capsys)
    assert rc == 0 and "generated" not in out
    assert active.read_text().startswith("# the running backend")
    assert not [c for c in env.runner.log[mark:] if c[:2] == ["systemctl", "restart"] and c[-1] == "camilladsp.service"]


def test_runtime_only_setting_change_does_not_regenerate(env, capsys):
    env.settings.last_seen = "2026-12-12T04:41:07Z"
    run(env.make(), capsys)
    env.settings.last_seen = "2026-12-12T09:00:00Z"    # the backend stamped the device again between installs
    mark, calls = len(env.runner.log), env.gen.calls
    rc, out = run(env.make(), capsys)
    assert rc == 0 and "generated" not in out and env.gen.calls == calls     # the generator is not even run
    assert not [c for c in env.runner.log[mark:] if c[:2] == ["systemctl", "restart"] and c[-1] == "camilladsp.service"]


def test_changed_settings_regenerate_camilladsp_configs(env, capsys):
    run(env.make(), capsys)
    env.settings.test_output = True                    # changes settings.effective()
    (env.data / "generated/active.yml").unlink()       # FakeGen only writes a missing file
    mark = len(env.runner.log)
    rc, out = run(env.make(), capsys)
    assert "generated 1 CamillaDSP config" in out
    assert [c[-1] for c in env.runner.log[mark:] if c[:2] == ["systemctl", "restart"]] == ["camilladsp.service"]


def test_state_file_and_pending_reboot_survive_rerun(env, capsys, tmp_path):
    run(env.make(), capsys)
    state = json.loads((env.data / "install-state.json").read_text())
    assert state["rev"] == "abc123" and state["reboot_needed"] is True
    _, out = run(env.make(), capsys)
    assert "reboot is needed" in out
    env.runner.reboot(env.root, "boot-2")
    _, out = run(env.make(), capsys)
    assert "reboot is needed" not in out


def test_root_mode_runs_no_commands(env, capsys):
    rc, out = run(env.make(live=False), capsys)
    assert rc == 0
    assert env.runner.mutating() == []
    assert (env.root / "etc/systemd/system/camilladsp.service").exists()


def test_core_missing_is_skipped(env, capsys, monkeypatch):
    import amber.installer.settings_step as ss
    monkeypatch.setattr(ss, "load_core", lambda ctx: None)
    rc, out = run(env.make(), capsys)
    assert rc == 0 and "core (amber.settings) not found" in out


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")
def test_install_sh_shellcheck():
    assert subprocess.run(["shellcheck", str(REAL_REPO / "install.sh")]).returncode == 0


def test_statefile_fixed_keeping_volume_and_mute(env, capsys):
    run(env.make(), capsys)
    st = env.data / "camilladsp-statefile.yml"
    active = str(env.data / "generated" / "active.yml")
    assert st.read_text() == f"config_path: {active}\n"
    for bad in ("~", "null", "/somewhere/else.yml"):
        st.write_text(f"---\nconfig_path: {bad}\nmute:\n  - false\nvolume:\n  - -32.5\n")
        mark = len(env.runner.log)
        rc, out = run(env.make(), capsys)
        assert "fixed camilladsp statefile" in out
        text = st.read_text()
        assert f"config_path: {active}" in text and "- -32.5" in text and "mute:" in text
        assert [c[-1] for c in env.runner.log[mark:] if c[:2] == ["systemctl", "restart"]] == ["camilladsp.service"]
        rc, out = run(env.make(), capsys)
        assert "nothing to do" in out                      # and it stays fixed


def test_camilladsp_unit_waits_for_config_and_restarts():
    text = (REAL_REPO / "system/etc/systemd/system/camilladsp.service").read_text()
    exec_line = next(l for l in text.splitlines() if l.startswith("ExecStart="))
    assert " -w " in exec_line and "Restart=always" in text and "RestartSec=2" in text


def test_main_and_bridge_units_run_realtime_fifo():
    """Real-time FIFO 40 on both (systemd's CPUSchedulingPolicy; LimitRTPRIO alone sets nothing), within LimitRTPRIO."""
    for unit in ("camilladsp.service", "amber-bridge@.service"):
        lines = (REAL_REPO / "system/etc/systemd/system" / unit).read_text().splitlines()
        assert "CPUSchedulingPolicy=fifo" in lines, unit
        assert "CPUSchedulingPriority=40" in lines, unit
        limit = int(next(l for l in lines if l.startswith("LimitRTPRIO=")).split("=")[1])
        assert 40 <= limit <= 99, unit


# ---- audio safety at start (camilladsp.service)
def test_camilladsp_unit_starts_muted_at_startup_gain(env, capsys):
    text = (REAL_REPO / "system/etc/systemd/system/camilladsp.service").read_text()
    exec_line = next(l for l in text.splitlines() if l.startswith("ExecStart="))
    for flag in (" --mute ", " --mute1 ", " --mute2 ", " -g={{AMBER_STARTUP_GAIN_DB}} "):
        assert flag in exec_line
    run(env.make(), capsys)
    unit = env.root / "etc/systemd/system/camilladsp.service"
    assert " -g=-40.0 " in unit.read_text() and "{{" not in unit.read_text()


def test_startup_gain_follows_settings_and_restarts_camilladsp(env, capsys, monkeypatch):
    run(env.make(), capsys)
    audio = {"sample_rate": 48000, "startup_volume_db": -32.5}
    monkeypatch.setattr(env.settings, "effective", lambda: {"audio": audio, "hardware": {}})
    mark = len(env.runner.log)
    run(env.make(), capsys)
    assert " -g=-32.5 " in (env.root / "etc/systemd/system/camilladsp.service").read_text()
    assert [c[-1] for c in env.runner.log[mark:] if c[:2] == ["systemctl", "restart"]] == ["camilladsp.service"]
    assert system_files.startup_gain_db({"startup_volume_db": -5}) == "-20.0"     # never above the schema maximum


# ---- backend restarts
def restarts_since(env, mark):
    return [c[-1] for c in env.runner.log[mark:] if c[:2] == ["systemctl", "restart"]]


def test_backend_restarted_when_rev_requirements_or_settings_change(env, capsys):
    run(env.make(), capsys)
    state = env.data / "install-state.json"
    mark = len(env.runner.log)
    run(env.make(), capsys)
    assert restarts_since(env, mark) == []                                   # nothing changed: no restart

    old = json.loads(state.read_text())
    state.write_text(json.dumps({**old, "rev": "older"}))                    # git pull moved the rev
    mark = len(env.runner.log)
    run(env.make(), capsys)
    assert restarts_since(env, mark) == ["amber-backend.service"]

    mark = len(env.runner.log)
    run(env.make(requirements_changed=True), capsys)
    assert restarts_since(env, mark) == ["amber-backend.service"]

    env.settings.migrated = False                                            # migration pending -> runs now
    mark = len(env.runner.log)
    run(env.make(), capsys)
    assert restarts_since(env, mark) == ["amber-backend.service"]


def test_backend_restarted_when_it_runs_older_code_than_head(env, capsys, monkeypatch):
    """The recorded rev matches HEAD (e.g. an earlier run recorded it but the restart never happened), yet the running backend
    loaded an older version: restart. A matching or unreachable backend: nothing."""
    from amber.installer import finish
    run(env.make(), capsys)
    head = json.loads((env.data / "install-state.json").read_text())["rev"]
    for version, expected in ((head[:7], []), (None, []), ("dev", []), ("0ld0ld0", ["amber-backend.service"])):
        monkeypatch.setattr(finish, "running_backend_version", lambda *a, v=version, **k: v)
        mark = len(env.runner.log)
        run(env.make(), capsys)
        assert restarts_since(env, mark) == expected, version


# ---- config.txt safety
def test_begin_without_end_fails_and_leaves_config_alone(env, capsys):
    cfg = env.root / "boot/firmware/config.txt"
    broken = TRIXIE_CONFIG + "# BEGIN amber\nkernel=kernel8.img\n"
    cfg.write_text(broken)
    rc, out = run(env.make(), capsys)
    assert rc == 1 and "without '# END amber'" in out
    assert cfg.read_text() == broken and broken.count("# BEGIN amber") == 1
    with pytest.raises(StepError):
        system_files.replace_block(broken, "x")


def test_config_txt_written_via_new_file_and_mv(env, capsys):
    mark = len(env.runner.log)
    run(env.make(), capsys)
    cfg = "/boot/firmware/config.txt"
    cmds = [c for c in env.runner.log[mark:] if c[0] in ("install", "mv") and cfg in c[-1] + c[-2]]
    assert [c[0] for c in cmds] == ["install", "mv"]
    assert cmds[0][-1].endswith("config.txt.new") and cmds[1][-2].endswith("config.txt.new")
    assert cmds[1][-1].endswith("config.txt") and not (env.root / "boot/firmware/config.txt.new").exists()


def test_kernel8_needs_initramfs8_when_auto_initramfs_is_on(env, capsys):
    (env.root / "boot/firmware/initramfs8").unlink()
    rc, out = run(env.make(), capsys)
    assert rc == 0 and "initramfs8 not found" in out
    assert "kernel=" not in (env.root / "boot/firmware/config.txt").read_text()


def test_kernel8_without_initramfs8_ok_when_auto_initramfs_is_off(env, capsys):
    (env.root / "boot/firmware/initramfs8").unlink()
    cfg = env.root / "boot/firmware/config.txt"
    cfg.write_text(TRIXIE_CONFIG.replace("auto_initramfs=1", "#auto_initramfs=1"))
    run(env.make(), capsys)
    assert "kernel=kernel8.img" in cfg.read_text()


def test_dconf_defaults_written_compiled_once_and_osk_deps(env, capsys):
    rc, _ = run(env.make(), capsys)
    assert rc == 0
    key = (env.root / "etc/dconf/db/local.d/00-amber-osk").read_text()
    assert "sources=[('xkb', 'se')]" in key and "screen-keyboard-enabled=true" in key
    assert "system-db:local" in (env.root / "etc/dconf/profile/user").read_text()
    assert env.runner.log.count(["dconf", "update"]) == 1
    run(env.make(), capsys)
    assert env.runner.log.count(["dconf", "update"]) == 1          # unchanged: not compiled again
    (env.root / "etc/dconf/db/local.d/00-amber-osk").write_text("# edited\n")
    run(env.make(), capsys)
    assert env.runner.log.count(["dconf", "update"]) == 2          # changed: recompiled
    deps = (REAL_REPO / "deps/apt.txt").read_text().split()
    assert "squeekboard" in deps and "wvkbd" not in deps and "dconf-gsettings-backend" in deps


def test_dconf_update_failure_warns(env, capsys):
    env.runner.fail.add("dconf")
    rc, out = run(env.make(), capsys)
    assert rc == 0


# ---- Bluetooth audio input
def test_bluetooth_packages_files_and_group(env, capsys):
    entries = apt.parse((REAL_REPO / "deps/apt.txt").read_text())
    assert ["libspa-0.2-bluetooth"] in entries
    run(env.make(), capsys)
    wp = (env.root / "home/pi/.config/wireplumber/wireplumber.conf.d/52-amber-bluez.conf").read_text()
    for needle in ("a2dp_sink", "sbc_xq", "ldac", "aptx_hd", "bluez5.enable-sbc-xq = true",
                   "bluez5.enable-msbc = false", "bluez5.enable-hw-volume = false",
                   'bluez5.hfphsp-backend = "none"', "~bluez_input.*", "resample.quality", "monitor.bluez-midi = disabled"):
        assert needle in wp
    assert "Class = 0x240414" in (env.root / "etc/bluetooth/main.conf").read_text()
    unit = (env.root / "etc/systemd/system/amber-backend.service").read_text()
    assert "SupplementaryGroups=audio input bluetooth" in unit


def test_bluetooth_service_restarted_only_when_its_config_changed(env, capsys):
    run(env.make(), capsys)
    mark = len(env.runner.log)
    run(env.make(), capsys)
    assert [c for c in env.runner.log[mark:] if "bluetooth.service" in c] == []
    (env.root / "etc/bluetooth/main.conf").write_text("stale")
    mark = len(env.runner.log)
    run(env.make(), capsys)
    restarts = [c[-1] for c in env.runner.log[mark:] if c[:2] == ["systemctl", "restart"]]
    assert restarts == ["bluetooth.service"]


def test_installer_never_touches_bluetooth_pairings(env, capsys):
    pairings = env.root / "var/lib/bluetooth/98:FE:54:88:40:70/AA:BB:CC:DD:EE:FF"
    pairings.mkdir(parents=True)
    (pairings / "info").write_text("[LinkKey]\nKey=secret\n")
    run(env.make(), capsys)
    assert (pairings / "info").read_text() == "[LinkKey]\nKey=secret\n"
    assert [p.name for p in (env.root / "var/lib/bluetooth").rglob("*") if p.is_file()] == ["info"]
    assert not any("/var/lib/bluetooth" in " ".join(c) for c in env.runner.log)
    assert not (REAL_REPO / "system/var").exists()          # nothing in the repo maps onto /var/lib/bluetooth


# ---- Wi-Fi / Ethernet (SYS > NETWORK)
def test_network_package_and_polkit_rule(env, capsys):
    entries = apt.parse((REAL_REPO / "deps/apt.txt").read_text())
    assert ["network-manager"] in entries
    run(env.make(), capsys)
    rule = (env.root / "etc/polkit-1/rules.d/52-amber-network.rules").read_text()
    assert 'subject.user == "pi"' in rule and "{{" not in rule
    for action in ("network-control", "enable-disable-wifi", "wifi.scan", "settings.modify.system", "settings.modify.own"):
        assert f"org.freedesktop.NetworkManager.{action}" in rule


def test_quiet_boot_cmdline_and_no_splash(env, capsys):
    cmd = env.root / "boot/firmware/cmdline.txt"
    cmd.write_text("console=tty1 root=/dev/sda2 quiet rootwait\n")
    run(env.make(), capsys)
    toks = cmd.read_text().split()
    assert cmd.read_text().count("\n") == 1 and toks.count("quiet") == 1
    assert {"loglevel=0", "logo.nologo", "vt.global_cursor_default=0", "consoleblank=0"} <= set(toks)
    first = cmd.read_text()
    run(env.make(), capsys)
    assert cmd.read_text() == first
    assert "disable_splash=1\n" in (env.root / "boot/firmware/config.txt").read_text()


def test_chromium_launch_has_black_background_flag():
    sh = (REAL_REPO / "system/home/.config/amber/chromium.sh").read_text()
    assert "--default-background-color=ff000000" in sh


def test_bootrec_is_an_opt_in_one_shot(env, capsys, tmp_path):
    """The boot recorder started from the sway config does nothing without the flag file, and consumes the flag when present."""
    import subprocess
    run(env.make(), capsys)
    sway = (env.root / "home/pi/.config/sway/config").read_text()
    assert "/home/pi/.config/amber/bootrec.sh" in sway
    script = env.root / "home/pi/.config/amber/bootrec.sh"
    assert script.stat().st_mode & 0o111 and "{{" not in script.read_text()
    data = env.repo / "data"
    data.mkdir(exist_ok=True)
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "grim").write_text("#!/bin/sh\nexit 1\n")          # no compositor here: a grim that always fails
    (shim / "grim").chmod(0o755)
    penv = {"PATH": f"{shim}:/usr/bin:/bin"}
    subprocess.run(["sh", str(script)], env=penv, timeout=10, check=True)
    assert not (data / "bootrec").exists()                       # no flag: no recording
    flag = data / "bootrec.flag"
    flag.write_text("")
    short = tmp_path / "bootrec.sh"
    short.write_text(script.read_text().replace("+ 45", "+ 1"))  # one second instead of 45
    subprocess.run(["sh", str(short)], env=penv, timeout=20, check=True)
    assert not flag.exists() and len(list((data / "bootrec").iterdir())) == 1


CHROMIUM_FLAGS = ["--overscroll-history-navigation=0", "--disable-pinch", "--disable-background-timer-throttling",
                  "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", "--disable-field-trial-config"]


def test_chromium_launch_has_kiosk_flags():
    sh = (REAL_REPO / "system/home/.config/amber/chromium.sh").read_text()
    for flag in CHROMIUM_FLAGS:
        assert flag in sh
    import re
    found = re.findall(r"^\s+--disable-features=(\S+)", sh, re.M)
    assert len(found) == 1                                          # a second one would override the first
    feats = found[0].split(",")
    assert {"TouchDragAndContextMenu", "HardwareMediaKeyHandling"} <= set(feats)


def test_chromium_policy_file_is_valid_and_installed(env):
    import json
    src = json.loads((REAL_REPO / "system/etc/chromium/policies/managed/amber.json").read_text())
    assert src["PasswordManagerEnabled"] is False and src["BrowserSignin"] == 0
    assert src["DefaultNotificationsSetting"] == 2 and src["DefaultGeolocationSetting"] == 2
    assert "HardwareAccelerationModeEnabled" not in src
    system_files.run(env.make())
    dest = env.root / "etc/chromium/policies/managed/amber.json"
    assert json.loads(dest.read_text()) == src and (dest.stat().st_mode & 0o777) == 0o644
    assert not any("chromium/policies" in c for c in system_files.run(env.make()))     # idempotent


def test_chromium_policy_file_is_reinstalled_when_changed(env):
    system_files.run(env.make())
    dest = env.root / "etc/chromium/policies/managed/amber.json"
    good = dest.read_text()
    dest.write_text('{"PasswordManagerEnabled": true}\n')
    ctx = env.make()
    assert any("chromium/policies/managed/amber.json" in c for c in system_files.run(ctx))
    assert dest.read_text() == good


# ---- touch watchdog (touchwd pair)
def test_touchwatch_unit_installed_enabled_started_and_rerun_is_a_noop(env, capsys):
    rc, first = run(env.make(), capsys)
    assert rc == 0
    unit = (env.root / "etc/systemd/system/amber-touchwatch.service").read_text()
    assert "{{" not in unit and f"{env.repo}/.venv/bin/python -m amber.touchwatch" in unit and "WantedBy=multi-user.target" in unit
    assert "User=" not in unit                      # root: uhubctl switches port power
    assert "amber-touchwatch.service" in env.runner.enabled
    assert ["systemctl", "restart", "amber-touchwatch.service"] in [c[-3:] if c[0] == "sudo" else c for c in env.runner.log] \
        or any(c[-2:] == ["restart", "amber-touchwatch.service"] for c in env.runner.log)
    assert "uhubctl" in (REAL_REPO / "deps/apt.txt").read_text().split()
    mark = len(env.runner.log)
    before = snapshot(env.root, env.data)
    rc, second = run(env.make(), capsys)
    assert "changed" not in second and "would change" not in second
    assert env.runner.mutating(mark) == [] and snapshot(env.root, env.data) == before
