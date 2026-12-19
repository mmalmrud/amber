"""OS update jobs: template unit, nightly timer (enabled), polkit rule scoped to two instances; the template is never restarted."""
from __future__ import annotations

from amber.installer import __main__ as main_mod


def run(ctx, capsys):
    rc = main_mod.run_steps(ctx, no_reboot_prompt=True)
    return rc, capsys.readouterr().out


def test_osupdate_files_installed_timer_enabled_template_not(env, capsys):
    run(env.make(), capsys)
    unit = (env.root / "etc/systemd/system/amber-osupdate@.service").read_text()
    assert "{{" not in unit and "Type=oneshot" in unit and "-m amber.backend.osupdates %i" in unit and "User=" not in unit
    assert "[Install]" not in unit and "reboot" not in unit.split("ExecStart")[1]
    timer = (env.root / "etc/systemd/system/amber-osupdate-security.timer").read_text()
    assert "Unit=amber-osupdate@security.service" in timer and "OnCalendar=*-*-* 01..04:30:00" in timer
    assert "amber-osupdate-security.timer" in env.runner.enabled
    assert not [u for u in env.runner.enabled if "osupdate@" in u]
    rule = (env.root / "etc/polkit-1/rules.d/54-amber-osupdate.rules").read_text()
    assert 'subject.user == "pi"' in rule and "{{" not in rule and '"start"' in rule
    assert "amber-osupdate@check.service" in rule and "amber-osupdate@install.service" in rule and "security.service" not in rule.split("//")[0] + "".join(l for l in rule.splitlines() if not l.startswith("//"))


def test_osupdate_template_is_not_restarted_and_rerun_is_idempotent(env, capsys):
    run(env.make(), capsys)
    mark = len(env.runner.log)
    rc, out = run(env.make(), capsys)
    assert env.runner.mutating(mark) == [] and "amber-osupdate" not in out
    (env.root / "etc/systemd/system/amber-osupdate@.service").write_text("old")
    mark = len(env.runner.log)
    run(env.make(), capsys)
    assert not [c for c in env.runner.log[mark:] if "restart" in c and any("osupdate@" in x for x in c)]
