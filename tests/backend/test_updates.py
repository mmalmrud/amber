"""Updates (backend/updates.py): check against the tracked upstream, apply through amber-update.service, failure reporting,
automatic updates, and the system.reboot / system.restart commands. No git, no systemd: every external call is a fake."""
import asyncio

import pytest

from amber.backend import updates
from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd
from amber.backend.updates import UpdateError, UpdateService

pytestmark = pytest.mark.asyncio


class Fake:
    """Answers git and systemctl calls from a table; records them."""

    def __init__(self):
        self.calls = []
        self.git = {"log": (0, "a44826f 2026-12-09\n"), "upstream": (0, "origin/main\n"), "fetch": (0, ""),
                    "count": (0, "0\n"), "short": (0, "b123456\n"), "changelog": (0, "")}
        self.start = (0, "")
        self.unit = ["inactive", "success", "0"]        # ActiveState, Result, ExecMainStatus
        self.inv = 0                                    # InvocationID: changes with every start

    async def __call__(self, *args, timeout=0, **kw):
        self.calls.append(args)
        if args[0] == "systemctl":
            if args[1] == "start":
                self.inv += 1
                return self.start
            return 0, f"ActiveState={self.unit[0]}\nSubState=dead\nResult={self.unit[1]}\nExecMainStatus={self.unit[2]}\nInvocationID=inv{self.inv}\n"
        a = args[3:]                                    # after git -C root
        if a[0] == "log" and "--format=%s" in a:
            return self.git["changelog"]
        if a[0] == "log":
            return self.git["log"]
        if a[0] == "rev-parse" and "--abbrev-ref" in a:
            return self.git["upstream"]
        if a[0] == "rev-parse":
            return self.git["short"]
        if a[0] == "fetch":
            return self.git["fetch"]
        if a[0] == "rev-list":
            return self.git["count"]
        raise AssertionError(args)


def make(fake=None, **kw):
    fake = fake or Fake()
    clock = kw.pop("clock", None) or [1000.0]
    changes = []

    async def nosleep(_):
        await asyncio.sleep(0)
    svc = UpdateService(run=fake, wall=lambda: clock[0], on_change=lambda: changes.append(1), sleep=nosleep, **kw)
    return svc, fake, clock, changes


async def test_check_up_to_date():
    svc, fake, clock, changes = make()
    r = await svc.check()
    assert r == {"current": "a44826f", "available": None, "behind": 0, "checked_at": 1000.0}
    assert svc.state()["status"] == "up_to_date" and svc.state()["current_date"] == "2026-12-09" and changes
    assert any(c[3] == "fetch" for c in fake.calls if c[0] == "git")


async def test_check_finds_an_update():
    svc, fake, _, _ = make()
    fake.git["count"] = (0, "3\n")
    r = await svc.check()
    assert r["available"] == "b123456" and r["behind"] == 3
    assert svc.state()["status"] == "available"


async def test_check_offline_and_no_upstream_are_reported_not_raised():
    svc, fake, _, _ = make()
    fake.git["fetch"] = (128, "fatal: unable to access 'https://github.com/x/y/': Could not resolve host: github.com\n")
    r = await svc.check()
    st = svc.state()
    assert st["status"] == "failed" and "offline" in st["error"] and "Could not resolve host" in st["error"]
    assert st["current"] == "a44826f" and st["last_checked"] is None and r["available"] is None
    fake.git["upstream"] = (128, "fatal: no upstream configured\n")
    await svc.check()
    assert svc.state()["status"] == "failed" and "no upstream" in svc.state()["error"]
    fake.git["upstream"], fake.git["fetch"] = (0, "origin/main\n"), (0, "")        # back online: the error goes away
    await svc.check()
    assert svc.state()["status"] == "up_to_date" and svc.state()["error"] is None


async def test_check_not_a_git_checkout():
    svc, fake, _, _ = make()
    fake.git["log"] = (128, "fatal: not a git repository\n")
    await svc.check()
    assert svc.state()["status"] == "failed" and "not a git checkout" in svc.state()["error"]


async def test_a_failed_check_keeps_a_known_available_update_out_of_the_way_only_until_rechecked():
    svc, fake, _, _ = make()
    fake.git["count"] = (0, "1\n")
    await svc.check()
    fake.git["fetch"] = (1, "boom")
    await svc.check()
    with pytest.raises(UpdateError):                                  # failed: no apply until a check succeeds
        await svc.apply()


async def test_apply_needs_an_available_update_and_starts_exactly_the_unit():
    svc, fake, _, _ = make()
    with pytest.raises(UpdateError):
        await svc.apply()
    fake.git["count"] = (0, "2\n")
    await svc.check()
    fake.unit[:] = ["activating", "success", "0"]
    await svc.apply()
    assert ("systemctl", "start", "--no-block", "amber-update.service") in fake.calls
    assert svc.state()["status"] == "applying"
    with pytest.raises(UpdateError):
        await svc.apply()                                             # not twice
    with pytest.raises(UpdateError):
        await svc.check()                                             # no check while installing
    await svc.stop()


async def test_apply_cannot_start_unit_is_reported():
    svc, fake, _, _ = make()
    fake.git["count"] = (0, "1\n")
    await svc.check()
    fake.start = (1, "Access denied\n")
    with pytest.raises(UpdateError, match="Access denied"):
        await svc.apply()
    assert svc.state()["status"] == "failed" and "Access denied" in svc.state()["error"]


async def test_unit_failure_becomes_status_failed_with_journal_hint():
    svc, fake, _, _ = make(watch_s=0)
    fake.git["count"] = (0, "1\n")
    await svc.check()
    fake.unit[:] = ["failed", "exit-code", "128"]
    await svc.apply()
    for _ in range(20):
        await asyncio.sleep(0)
    st = svc.state()
    assert st["status"] == "failed" and "exit 128" in st["error"] and "journalctl -u amber-update.service" in st["error"]
    await svc.stop()


async def test_unit_finishing_fine_without_a_restart_shows_up_to_date():
    svc, fake, _, _ = make()
    fake.git["count"] = (0, "1\n")
    await svc.check()
    await svc.apply()
    fake.git["count"] = (0, "0\n")                                    # the pull happened
    for _ in range(20):
        await asyncio.sleep(0)
    assert svc.state()["status"] == "up_to_date" and svc.state()["behind"] == 0
    await svc.stop()


async def test_stale_finished_state_of_an_earlier_run_is_not_success():
    """The first poll still shows the previous run (inactive, success, old InvocationID): keep waiting, do not report success."""
    svc, fake, clock, _ = make(watch_s=0)
    fake.git["count"] = (0, "1\n")
    await svc.check()
    real = fake.__call__
    polls = []

    async def run(*args, **kw):
        if args[:2] == ("systemctl", "show") and fake.inv == 1:       # started; the unit has not caught up yet
            polls.append(1)
            if len(polls) <= 3:
                return 0, "ActiveState=inactive\nResult=success\nExecMainStatus=0\nInvocationID=inv0\n"
            fake.unit[:] = ["inactive", "success", "0"]
            fake.git["count"] = (0, "0\n")
            return 0, "ActiveState=inactive\nResult=success\nExecMainStatus=0\nInvocationID=inv1\n"
        return await real(*args, **kw)
    svc._run = run
    await svc.apply()
    for _ in range(3):
        await asyncio.sleep(0)
    assert svc.state()["status"] == "applying"
    for _ in range(30):
        await asyncio.sleep(0)
    assert svc.state()["status"] == "up_to_date" and len(polls) > 3
    await svc.stop()


async def test_unit_that_never_starts_fails_with_the_journal_hint():
    svc, fake, clock, _ = make(watch_s=0)
    fake.git["count"] = (0, "1\n")
    await svc.check()
    real = fake.__call__

    async def run(*args, **kw):
        if args[:2] == ("systemctl", "show"):
            clock[0] += 30
            return 0, "ActiveState=inactive\nResult=success\nExecMainStatus=0\nInvocationID=inv0\n"
        return await real(*args, **kw)
    svc._run = run
    await svc.apply()
    for _ in range(30):
        await asyncio.sleep(0)
    assert svc.state()["status"] == "failed" and "did not start" in svc.state()["error"] and "journalctl" in svc.state()["error"]
    await svc.stop()


async def test_resume_after_the_update_restarted_the_backend():
    svc, fake, _, _ = make()
    fake.unit[:] = ["activating", "success", "0"]
    await svc.resume()
    assert svc.state()["status"] == "applying"
    await svc.stop()
    svc2, fake2, _, _ = make()
    fake2.unit[:] = ["failed", "exit-code", "1"]
    await svc2.resume()
    assert svc2.state()["status"] == "failed" and "journalctl" in svc2.state()["error"]
    svc3, _, _, _ = make()
    await svc3.resume()                                               # inactive + success: nothing to report
    assert svc3.state()["status"] == "idle"


# ---------------------------------------------------------------- automatic updates
async def test_auto_off_never_checks():
    svc, fake, clock, _ = make(auto=lambda: False)
    for t in (1000, 10**6):
        clock[0] = t
        await svc.auto_step()
    assert fake.calls == []


async def test_auto_checks_after_the_delay_then_daily_and_applies_when_idle():
    playing = [True]
    svc, fake, clock, _ = make(auto=lambda: True, playing=lambda: playing[0], first_check_s=300, check_every_s=86400)
    fake.git["count"] = (0, "1\n")
    await svc.auto_step()                                              # arms the timer only
    assert fake.calls == []
    clock[0] += 299
    await svc.auto_step()
    assert fake.calls == []
    clock[0] += 2
    await svc.auto_step()                                              # first check; something plays: only marked available
    assert svc.state()["status"] == "available"
    assert not any(c[:2] == ("systemctl", "start") for c in fake.calls)
    n = len(fake.calls)
    clock[0] += 3600
    await svc.auto_step()                                              # still playing, not yet daily: nothing
    assert len(fake.calls) == n
    playing[0] = False
    fake.unit[:] = ["activating", "success", "0"]
    await svc.auto_step()                                              # quiet: apply
    assert ("systemctl", "start", "--no-block", "amber-update.service") in fake.calls
    assert svc.state()["status"] == "applying"
    await svc.stop()


async def test_auto_never_applies_when_playback_starts_between_check_and_apply():
    playing = [False]
    svc, fake, clock, _ = make(auto=lambda: True, playing=lambda: playing[0], first_check_s=0)
    fake.git["count"] = (0, "1\n")
    orig = svc.check

    async def check_then_play():
        r = await orig()
        playing[0] = True                                              # music starts right after the check
        return r
    svc.check = check_then_play
    await svc.auto_step()
    await svc.auto_step()
    assert svc.state()["status"] == "available"
    assert not any(c[:2] == ("systemctl", "start") for c in fake.calls)


async def test_auto_check_repeats_daily():
    svc, fake, clock, _ = make(auto=lambda: True, first_check_s=10, check_every_s=1000)
    await svc.auto_step()
    clock[0] += 11
    await svc.auto_step()
    fetches = lambda: sum(1 for c in fake.calls if c[0] == "git" and c[3] == "fetch")
    assert fetches() == 1
    clock[0] += 500
    await svc.auto_step()
    assert fetches() == 1
    clock[0] += 501
    await svc.auto_step()
    assert fetches() == 2


async def test_auto_does_not_retry_a_failed_update_until_the_next_check():
    svc, fake, clock, _ = make(auto=lambda: True, first_check_s=0, check_every_s=1000, watch_s=0)
    fake.git["count"] = (0, "1\n")
    fake.unit[:] = ["failed", "exit-code", "1"]
    await svc.auto_step()                                              # arm
    await svc.auto_step()                                              # check + apply
    for _ in range(20):
        await asyncio.sleep(0)
    assert svc.state()["status"] == "failed"
    starts = lambda: sum(1 for c in fake.calls if c[:2] == ("systemctl", "start"))
    assert starts() == 1
    clock[0] += 10
    await svc.auto_step()
    assert starts() == 1
    await svc.stop()


# ---------------------------------------------------------------- the controller
@pytest.fixture
def ctrl(env):
    return Controller(MockCamilla(), MockMpd(), state_delay_s=0.01)


async def test_snapshot_has_an_update_key_even_without_a_service(ctrl):
    assert ctrl.snapshot()["update"]["status"] == "idle"
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "update.check", {})


async def test_update_commands_through_the_controller(ctrl):
    svc, fake, _, _ = make()
    fake.git["count"] = (0, "2\n")
    ctrl.updates = svc
    svc.on_change = ctrl.changed
    r = await ctrl.handle_cmd(None, "update.check", {})
    assert r["behind"] == 2 and ctrl.snapshot()["update"]["status"] == "available"
    fake.unit[:] = ["activating", "success", "0"]
    assert await ctrl.handle_cmd(None, "update.apply", {}) is None
    assert ctrl.snapshot()["update"]["status"] == "applying"
    with pytest.raises(CommandError, match="already"):
        await ctrl.handle_cmd(None, "update.apply", {})
    await svc.stop()


async def test_auto_update_setting_defaults_off_and_is_read_live(ctrl):
    assert ctrl.cfg["system"]["auto_update"] is False
    svc, fake, clock, _ = make(auto=lambda: bool(ctrl.cfg["system"]["auto_update"]), first_check_s=0)
    await svc.auto_step()
    await svc.auto_step()
    assert fake.calls == []
    await ctrl.handle_cmd(None, "settings.set", {"key": "system.auto_update", "value": True})
    await svc.auto_step()
    await svc.auto_step()
    assert fake.calls


# ---------------------------------------------------------------- system.reboot / system.restart
async def test_reboot_mutes_saves_then_reboots_not_poweroff(env):
    calls = []

    async def reboot():
        calls.append("reboot")

    async def poweroff():
        calls.append("poweroff")
    c = Controller(MockCamilla(), MockMpd(), poweroff=poweroff, reboot=reboot, state_delay_s=0.01)
    await c.handle_cmd(None, "system.reboot", {})
    assert calls == ["reboot"] and c.camilla.main_mute


async def test_reboot_still_reboots_when_a_step_fails(env):
    calls = []

    async def reboot():
        calls.append("reboot")

    class Broken(MockCamilla):
        async def set_main_mute(self, on):
            raise RuntimeError("camilla down")
    c = Controller(Broken(), MockMpd(), reboot=reboot, state_delay_s=0.01)
    await c.handle_cmd(None, "system.reboot", {})
    assert calls == ["reboot"]


async def test_restart_replies_first_then_restarts(env):
    calls = []
    done = asyncio.Event()

    async def restart():
        calls.append("restart")
        done.set()
    c = Controller(MockCamilla(), MockMpd(), restart=restart, state_delay_s=0.01)
    c.restart_delay_s = 0.05
    assert await c.handle_cmd(None, "system.restart", {}) is None
    assert calls == []                                                 # the reply is out before the process stops
    await asyncio.wait_for(done.wait(), 2)
    assert calls == ["restart"]


async def test_default_restart_sends_sigterm_to_itself(env, monkeypatch):
    import os
    import signal
    sent = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append((pid, sig)))
    c = Controller(MockCamilla(), MockMpd(), state_delay_s=0.01)
    await c._restart()
    assert sent == [(os.getpid(), signal.SIGTERM)]


async def test_unit_files_match_what_the_code_starts():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2] / "system/etc"
    assert (root / "systemd/system" / updates.UNIT).is_file()
    assert updates.UNIT in (root / "polkit-1/rules.d/53-amber-update.rules").read_text()
    assert "Restart=always" in (root / "systemd/system/amber-backend.service").read_text()


async def test_unit_failure_is_sticky_across_restarts_and_a_good_check_clears_it():
    svc, fake, _, _ = make()
    fake.unit[:] = ["failed", "exit-code", "77"]
    await svc.resume()                                                 # new backend after a failed update
    assert svc.state()["status"] == "failed" and "exit 77" in svc.state()["error"]
    await svc.check()                                                  # CHECK works from FAILED and retries
    assert svc.state()["status"] == "up_to_date" and svc.state()["error"] is None
    assert ("systemctl", "reset-failed", "amber-update.service") in fake.calls


# ---- the watcher must always leave "applying"
class Pi(Fake):
    """The real unit: a oneshot without RemainAfterExit is unloaded once done (no InvocationID); HEAD moves when it has run."""

    def __init__(self):
        super().__init__()
        self.loaded = False

    async def __call__(self, *args, timeout=0, **kw):
        if args[0] == "systemctl" and args[1] == "show":
            self.calls.append(args)
            inv = f"inv{self.inv}" if self.loaded else ""
            return 0, f"ActiveState={self.unit[0]}\nResult={self.unit[1]}\nExecMainStatus={self.unit[2]}\nInvocationID={inv}\n"
        return await super().__call__(*args, timeout=timeout, **kw)


async def _spin(n=60):
    for _ in range(n):
        await asyncio.sleep(0)


async def test_unit_that_ran_and_was_unloaded_between_polls_finishes_and_shows_the_new_version():
    fake = Pi()
    svc, _, clock, _ = make(fake, watch_s=0)
    fake.git["count"] = (0, "5\n")
    await svc.check()
    await svc.apply()
    fake.git["log"] = (0, "35b9f0c 2026-12-12\n")                  # the pull happened
    fake.git["count"] = (0, "0\n")
    await _spin(5)
    assert svc.state()["status"] == "applying"                     # too early to tell from silence alone
    clock[0] += 10
    await _spin()
    st = svc.state()
    assert st["status"] == "up_to_date" and st["current"] == "35b9f0c" and st["behind"] == 0 and st["available"] is None
    await svc.stop()


async def test_no_op_installer_that_was_seen_running_finishes_too():
    fake = Pi()
    svc, _, _, _ = make(fake, watch_s=0)
    fake.git["count"] = (0, "1\n")
    await svc.check()
    await svc.apply()
    fake.unit[:] = ["activating", "success", "0"]
    fake.loaded = True
    await _spin(5)
    assert svc.state()["status"] == "applying"
    fake.unit[:] = ["inactive", "success", "0"]
    fake.git["count"] = (0, "0\n")
    await _spin()
    assert svc.state()["status"] == "up_to_date"
    await svc.stop()


async def test_silent_unit_with_unmoved_head_fails_after_the_start_timeout():
    fake = Pi()
    svc, _, clock, _ = make(fake, watch_s=0)
    fake.git["count"] = (0, "1\n")
    await svc.check()
    await svc.apply()
    clock[0] += 30
    await _spin()
    assert svc.state()["status"] == "applying"
    clock[0] += 60
    await _spin()
    assert svc.state()["status"] == "failed" and "did not start" in svc.state()["error"]
    await svc.stop()


async def test_failure_after_running_is_reported():
    fake = Pi()
    svc, _, _, _ = make(fake, watch_s=0)
    fake.git["count"] = (0, "1\n")
    await svc.check()
    await svc.apply()
    fake.loaded = True
    fake.unit[:] = ["failed", "exit-code", "1"]
    await _spin()
    st = svc.state()
    assert st["status"] == "failed" and "exit 1" in st["error"] and "journalctl" in st["error"]
    await svc.stop()


async def test_backend_restart_mid_update_resumes_and_ends_with_the_new_version():
    fake = Pi()
    svc, _, _, _ = make(fake, watch_s=0)
    fake.unit[:] = ["activating", "success", "0"]
    fake.loaded = True
    await svc.resume()
    assert svc.state()["status"] == "applying"
    fake.unit[:] = ["inactive", "success", "0"]
    fake.git["log"] = (0, "35b9f0c 2026-12-12\n")
    await _spin()
    st = svc.state()
    assert st["status"] == "up_to_date" and st["current"] == "35b9f0c"
    await svc.stop()


async def test_finished_but_offline_follow_up_check_says_it_could_not_check():
    fake = Pi()
    svc, _, _, _ = make(fake, watch_s=0)
    fake.git["count"] = (0, "1\n")
    await svc.check()
    await svc.apply()
    fake.unit[:] = ["activating", "success", "0"]
    fake.loaded = True
    await _spin(5)
    fake.unit[:] = ["inactive", "success", "0"]
    fake.git["fetch"] = (1, "no route")
    fake.git["log"] = (0, "35b9f0c 2026-12-12\n")
    await _spin()
    st = svc.state()
    assert st["status"] == "failed" and "could not check" in st["error"] and st["current"] == "35b9f0c"
    await svc.stop()


async def test_unknown_head_baseline_never_counts_silence_as_success():
    fake = Pi()
    svc, _, clock, _ = make(fake, watch_s=0)
    fake.git["count"] = (0, "1\n")
    await svc.check()
    fake.git["log"] = (1, "boom")                                    # HEAD unreadable at apply
    await svc.apply()
    fake.git["log"] = (0, "35b9f0c 2026-12-12\n")
    clock[0] += 30
    await _spin()
    assert svc.state()["status"] == "applying"
    await svc.stop()



async def test_changelog_lists_the_commit_subjects_between_current_and_available():
    svc, fake, _, _ = make()
    fake.git["count"] = (0, "2\n")
    fake.git["changelog"] = (0, "Fix the thing\nAdd the other thing\n\n")
    await svc.check()
    assert svc.state()["changelog"] == ["Fix the thing", "Add the other thing"]
    assert any("--max-count=5" in c for c in fake.calls)
    fake.git["count"] = (0, "0\n")
    await svc.check()
    assert svc.state()["changelog"] == []                     # up to date: nothing to list


async def test_startup_fills_the_version_and_checks_quietly():
    svc, fake, clock, _ = make()
    fake.git["count"] = (0, "1\n")
    fake.git["changelog"] = (0, "One commit\n")
    await svc.startup()
    st = svc.state()
    assert st["current"] == "a44826f" and st["current_date"] == "2026-12-09"
    assert st["status"] == "available" and st["available"] == "b123456" and st["last_checked"] == 1000.0
    assert st["changelog"] == ["One commit"]


async def test_startup_offline_keeps_the_version_and_stays_idle_then_retries():
    svc, fake, clock, _ = make()
    fake.git["fetch"] = (1, "Could not resolve host\n")
    await svc.startup()
    st = svc.state()
    assert st["current"] == "a44826f" and st["status"] == "idle" and st["error"] is None and st["last_checked"] is None
    fetches = lambda: sum(1 for c in fake.calls if c[3:4] == ("fetch",))
    n = fetches()
    await svc.auto_step()                                      # too early: no retry
    assert fetches() == n
    fake.git["fetch"] = (0, "")
    clock[0] += updates.PROBE_RETRY_S + 1
    await svc.auto_step()
    assert svc.state()["status"] == "up_to_date" and svc._probe_at is None


async def test_startup_skips_the_check_when_the_last_one_is_recent_and_never_overrides_a_running_update():
    svc, fake, clock, _ = make()
    svc.st["last_checked"] = clock[0] - 60
    await svc.startup()
    assert svc.state()["current"] == "a44826f" and not any(c[3:4] == ("fetch",) for c in fake.calls)
    svc2, fake2, _, _ = make()
    svc2.st["status"] = "applying"
    await svc2.startup()
    assert fake2.calls == [] and svc2.state()["current"] is None


async def test_run_loop_calls_startup_after_resume():
    svc, fake, clock, _ = make()
    task = asyncio.create_task(svc.run())
    for _ in range(20):
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert svc.state()["current"] == "a44826f" and svc.state()["status"] == "up_to_date"


# ---- install the current checkout only (APPLY for a setting at apply level install)
@pytest.fixture
def datadir(tmp_path, monkeypatch):
    from amber import paths
    monkeypatch.setattr(paths, "DATA", tmp_path / "elsewhere")      # AMBER_DATA must not matter: the unit looks in <checkout>/data
    return tmp_path / "data"


def git_calls(fake):
    return [c[3:] for c in fake.calls if c[0] == "git"]


async def test_install_current_starts_the_unit_with_no_pull_or_fetch(datadir):
    svc, fake, clock, _ = make(root=datadir.parent)
    fake.unit[:] = ["activating", "success", "0"]
    await svc.install_current()
    assert svc.state()["status"] == "applying"
    assert ("systemctl", "start", "--no-block", "amber-update.service") in [c[:4] for c in fake.calls]
    assert (datadir / "install-only").exists()                       # the unit consumes it and skips `git pull`
    assert not [a for a in git_calls(fake) if a[0] in ("pull", "fetch", "rev-list", "rev-parse")]
    fake.unit[:] = ["inactive", "success", "0"]                      # seen running, now done
    for _ in range(40):
        await asyncio.sleep(0)
    assert svc.state()["status"] == "up_to_date"
    assert not [a for a in git_calls(fake) if a[0] in ("pull", "fetch", "rev-list", "rev-parse")]
    await svc.stop()


async def test_install_current_refuses_a_duplicate_and_a_running_update(datadir):
    svc, fake, _, _ = make(root=datadir.parent)
    fake.unit[:] = ["activating", "success", "0"]
    await svc.install_current()
    starts = lambda: len([c for c in fake.calls if c[:2] == ("systemctl", "start")])
    with pytest.raises(UpdateError, match="already"):
        await svc.install_current()
    with pytest.raises(UpdateError, match="already"):
        await svc.apply()
    assert starts() == 1
    await svc.stop()


async def test_install_current_failure_is_reported_logged_and_clears_the_marker(datadir, caplog):
    svc, fake, _, _ = make(root=datadir.parent)
    fake.start = (1, "Access denied\n")
    with pytest.raises(UpdateError, match="could not start"):
        await svc.install_current()
    assert svc.state()["status"] == "failed" and "could not start" in svc.state()["error"]
    assert not (datadir / "install-only").exists()
    assert "could not start" in caplog.text
    fake.start = (0, "")
    fake.unit[:] = ["failed", "exit-code", "1"]                      # the installer itself fails
    await svc.install_current()
    for _ in range(40):
        await asyncio.sleep(0)
    assert svc.state()["status"] == "failed" and "exit 1" in svc.state()["error"] and "journalctl" in svc.state()["error"]
    assert not (datadir / "install-only").exists()
    await svc.stop()


async def test_a_normal_update_never_leaves_or_inherits_the_marker(datadir):
    svc, fake, _, _ = make(root=datadir.parent)
    datadir.mkdir(exist_ok=True)
    (datadir / "install-only").write_text("stale")
    fake.git["count"] = (0, "1\n")
    await svc.check()
    await svc.apply()
    assert not (datadir / "install-only").exists()
    await svc.stop()


async def test_install_command_through_the_controller(ctrl, datadir):
    svc, fake, _, _ = make(root=datadir.parent)
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "update.install", {})
    ctrl.updates = svc
    fake.unit[:] = ["activating", "success", "0"]
    assert await ctrl.handle_cmd(None, "update.install", {}) is None
    with pytest.raises(CommandError, match="already"):
        await ctrl.handle_cmd(None, "update.install", {})
    await svc.stop()


async def test_two_presses_in_the_same_tick_start_one_job(datadir):
    svc, fake, _, _ = make(root=datadir.parent)
    fake.unit[:] = ["activating", "success", "0"]
    res = await asyncio.gather(svc.install_current(), svc.install_current(), return_exceptions=True)
    assert sum(isinstance(r, UpdateError) for r in res) == 1 and res.count(None) == 1
    assert len([c for c in fake.calls if c[:2] == ("systemctl", "start")]) == 1
    await svc.stop()
