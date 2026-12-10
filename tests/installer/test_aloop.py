"""Bridges in the installer: the snd-aloop options (timer follows the primary card), the multi asound file, the bridge unit
template and polkit rule, and the guarded convergent reload of the module."""
from __future__ import annotations

from amber.installer import aloop, finish
from amber.installer import __main__ as main_mod

from installer_helpers import snapshot


def run(ctx, capsys):
    rc = main_mod.run_steps(ctx, no_reboot_prompt=True)
    return rc, capsys.readouterr().out


def conf(env):
    return (env.root / "etc/modprobe.d/amber-aloop.conf").read_text()


def loaded(env, **params):
    """Pretend snd-aloop is loaded with these parameters (/sys/module/snd_aloop/parameters)."""
    base = env.root / "sys/module/snd_aloop/parameters"
    base.mkdir(parents=True, exist_ok=True)
    for k, v in {"index": "10,-1", "id": "Loopback,(null)", "enable": "1,0", "pcm_substreams": "1,8", "timer_source": "(null),(null)", **params}.items():
        (base / k).write_text(v + "\n")


def test_options_keep_the_players_loopback_and_add_the_legs_card(env, capsys):
    run(env.make(), capsys)
    line = [l for l in conf(env).splitlines() if l.startswith("options")]
    assert line == ["options snd-aloop index=10,11 id=Loopback,Loopback2 enable=1,1 pcm_substreams=1,5"]
    assert "timer_source" not in conf(env).replace("No timer_source", "")


def test_asound_file_for_the_multi_device(env, capsys):
    run(env.make(), capsys)
    text = (env.root / "etc/alsa/conf.d/60-amber-multi.conf").read_text()
    assert "pcm.amber_multi_8_2 {" in text and 'card "Loopback2"' in text and "pcm.amber_multi_2_1 {" in text
    assert "pcm.amber_multi_leg_8_2_2_44100_S32LE {" in text and "type dsnoop" in text and "type multi" not in text


def test_bridge_template_unit_polkit_rule_and_nothing_enabled(env, capsys):
    run(env.make(), capsys)
    unit = (env.root / "etc/systemd/system/amber-bridge@.service").read_text()
    assert "User=pi" in unit and f"{env.repo}/data/generated/bridge-%i.yml" in unit and "LimitRTPRIO=95" in unit and "{{" not in unit
    assert "Restart=on-failure" in unit and "EnvironmentFile=" in unit and "[Install]" not in unit
    rule = (env.root / "etc/polkit-1/rules.d/51-amber-bridges.rules").read_text()
    assert 'subject.user == "pi"' in rule and "amber-bridge@" in rule
    assert not [u for u in env.runner.enabled if "bridge" in u]
    assert not [c for c in env.runner.log if c[:2] == ["systemctl", "enable"] and any("bridge" in x for x in c)]


def test_second_run_changes_nothing_and_does_not_touch_the_module(env, capsys):
    loaded(env, index="10,11", id="Loopback,Loopback2", enable="1,1", pcm_substreams="1,5")
    run(env.make(), capsys)
    mark = len(env.runner.log)
    before = snapshot(env.root, env.data)
    rc, out = run(env.make(), capsys)
    assert rc == 0 and "nothing to do" in out and snapshot(env.root, env.data) == before
    assert [c for c in env.runner.log[mark:] if "modprobe" in c] == []


def test_matching_loaded_options_need_no_reload(env, capsys):
    run(env.make(), capsys)
    loaded(env, index="10,11", id="Loopback,Loopback2", enable="1,1", pcm_substreams="1,5")
    mark = len(env.runner.log)
    run(env.make(), capsys)
    assert [c for c in env.runner.log[mark:] if "modprobe" in c] == []


def test_differing_options_reload_the_module_when_idle_in_the_installers_order(env, capsys, monkeypatch):
    run(env.make(), capsys)
    loaded(env)                                                                 # the old module: one card, no timer
    monkeypatch.setattr(aloop, "backend_playing_now", lambda: False)
    mark = len(env.runner.log)
    rc, out = run(env.make(), capsys)
    log = [" ".join(c) for c in env.runner.log[mark:]]
    steps = [l for l in log if any(w in l for w in ("stop", "modprobe", "restart"))]
    assert steps[0] == "systemctl stop amber-backend.service"
    assert steps.index("systemctl stop camilladsp.service") < steps.index("modprobe -r snd-aloop") < steps.index("modprobe snd-aloop")
    assert any(l.startswith("systemctl --user stop") and "pipewire.service" in l for l in steps)
    after = steps[steps.index("modprobe snd-aloop"):]
    assert after.index("systemctl restart camilladsp.service") < after.index("systemctl restart amber-backend.service")   # backend last
    assert any(l == "systemctl --user restart pipewire.service" for l in after) and "reloaded snd-aloop" in out


def env_reboot_needed(env):
    import json
    return json.loads((env.data / "install-state.json").read_text()).get("reboot_needed")


def test_differing_options_while_playing_are_not_reloaded(env, capsys, monkeypatch):
    run(env.make(), capsys)
    loaded(env)
    monkeypatch.setattr(aloop, "backend_playing_now", lambda: True)
    mark = len(env.runner.log)
    rc, out = run(env.make(), capsys)
    assert [c for c in env.runner.log[mark:] if "modprobe" in c] == []
    assert "audio is playing" in out and env_reboot_needed(env) is True


def test_unload_failure_falls_back_to_a_reboot(env, capsys, monkeypatch):
    run(env.make(), capsys)
    loaded(env)
    monkeypatch.setattr(aloop, "backend_playing_now", lambda: False)
    orig = env.runner.run

    def run_(cmd, **kw):
        if list(cmd)[:2] == ["modprobe", "-r"]:
            env.runner.log.append(list(cmd))
            from amber.installer.runner import Result
            return Result(1, "", "Module snd_aloop is in use")
        return orig(cmd, **kw)
    env.runner.run = run_
    rc, out = run(env.make(), capsys)
    assert "could not unload snd-aloop" in out and env_reboot_needed(env) is True
    assert any(c == ["systemctl", "restart", "camilladsp.service"] for c in env.runner.log)      # everything is started again


def test_check_mode_reports_the_pending_reload_and_changes_nothing(env, capsys):
    run(env.make(), capsys)
    loaded(env)
    mark = len(env.runner.log)
    rc, out = run(env.make(check=True), capsys)
    assert "snd-aloop options differ" in out and env.runner.mutating(mark) == []


def test_parse_and_compare_options():
    w = aloop.parse_options("# c\noptions snd-aloop index=10,11 id=Loopback,Loopback2 enable=1,1 pcm_substreams=1,5\n")
    assert w["index"] == ["10", "11"] and w["pcm_substreams"] == ["1", "5"] and "timer_source" not in w
    same = {"index": ["10", "11", "-1"], "id": ["Loopback", "Loopback2", "(null)"], "enable": ["1", "1", "0"],
            "pcm_substreams": ["1", "5", "8"], "timer_source": ["(null)", "(null)", "(null)"]}
    assert not aloop.differs(w, same)
    assert aloop.differs(w, {**same, "pcm_substreams": ["1", "4", "8"]})
    assert aloop.differs(w, {**same, "timer_source": ["(null)", "hw:vc4hdmi0.0.0"]})        # a timer left over from a test: the module is reloaded
    assert aloop.differs({"index": ["10", "11"]}, {"index": ["10", "-1"]})


def test_sysfs_bool_arrays_read_back_as_y_n_and_do_not_force_a_reload():
    w = aloop.parse_options("options snd-aloop index=10,11 id=Loopback,Loopback2 enable=1,1 pcm_substreams=1,5\n")
    same = {"index": ["10", "11", "-1"], "id": ["Loopback", "Loopback2", "(null)"], "enable": ["Y", "Y", "N"],
            "pcm_substreams": ["1", "5", "8"], "timer_source": ["(null)"]}
    assert not aloop.differs(w, same)
    assert aloop.differs(w, {**same, "enable": ["Y", "N", "N"]})
