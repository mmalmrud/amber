"""The on-demand update unit (amber-update.service) and its polkit rule: installed from templates, scoped to that one unit,
never enabled and never restarted by the installer (it runs the installer), and the backend unit comes back after a clean exit."""
from __future__ import annotations

from amber.installer import __main__ as main_mod


def run(ctx, capsys):
    rc = main_mod.run_steps(ctx, no_reboot_prompt=True)
    return rc, capsys.readouterr().out


def test_update_unit_and_polkit_rule_installed_from_templates(env, capsys):
    run(env.make(), capsys)
    unit = (env.root / "etc/systemd/system/amber-update.service").read_text()
    assert "{{" not in unit and "Type=oneshot" in unit and "User=pi" in unit
    assert f"WorkingDirectory={env.repo}" in unit and "git pull --ff-only" in unit and "./install.sh --yes" in unit
    assert "data/install-only" in unit and unit.index("rm data/install-only") < unit.rindex("git pull") < unit.index("exec ./install.sh")   # marker: skip the pull
    assert "[Install]" not in unit and "NoNewPrivileges" not in unit.replace("must not\n# set NoNewPrivileges", "")
    rule = (env.root / "etc/polkit-1/rules.d/53-amber-update.rules").read_text()
    assert 'subject.user == "pi"' in rule and '"amber-update.service"' in rule and "{{" not in rule
    assert '"start"' in rule and '"reset-failed"' in rule and "amber-bridge" not in rule        # exactly one unit, one verb


def test_update_unit_never_enabled_never_restarted_and_rerun_is_idempotent(env, capsys):
    run(env.make(), capsys)
    assert not [u for u in env.runner.enabled if "update" in u and "osupdate" not in u]
    assert not [c for c in env.runner.log if c[0] == "systemctl" and any("amber-update" in x for x in c) and "restart" in c]
    mark = len(env.runner.log)
    rc, out = run(env.make(), capsys)
    assert env.runner.mutating(mark) == [] and "amber-update" not in out
    # a changed unit file (new release) is written, daemon-reloaded, but still not restarted (that would kill the running update)
    (env.root / "etc/systemd/system/amber-update.service").write_text("old")
    mark = len(env.runner.log)
    rc, out = run(env.make(), capsys)
    assert "amber-update.service" in out
    new = env.runner.log[mark:]
    assert ["systemctl", "daemon-reload"] in new
    assert not [c for c in new if "restart" in c and any("amber-update" in x for x in c)]


def test_backend_unit_restarts_after_a_clean_exit(env, capsys):
    run(env.make(), capsys)
    unit = (env.root / "etc/systemd/system/amber-backend.service").read_text()
    assert "Restart=always" in unit            # system.restart stops the backend with SIGTERM (exit 0)
