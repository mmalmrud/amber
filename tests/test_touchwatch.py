"""Touch watchdog decision logic: missing -> cycle -> back-off -> reset, boot grace, only the configured hub/port."""
from __future__ import annotations

import json
import logging

import pytest

from amber import touchwatch as tw
from amber.touchwatch import Target, Watchdog

T = Target("0712", "0009", "3", 2)


class Fake:
    """A clock, a sysfs-less device finder and a command runner in one."""

    def __init__(self, present=True, up=1000.0, comes_back_after_cycle=True):
        self.now, self.up, self.present = 0.0, up, present
        self.back = comes_back_after_cycle
        self.cmds, self.rc = [], 0
        self.remembered = []

    def clock(self): return self.now
    def uptime(self): return self.up + self.now
    def find(self): return "3-2" if self.present else None

    def sleep(self, s): self.now += s

    def run(self, cmd):
        self.cmds.append(cmd)
        self.now += 4                       # uhubctl takes the 3 s off time
        self.present = self.back
        return self.rc, "cycled\n"

    def wd(self, **kw):
        return Watchdog(T, self.find, self.uptime, self.run, sleep=self.sleep, clock=self.clock,
                        remember=self.remembered.append, **kw)

    def advance(self, wd, seconds, step=2.0):
        out = []
        end = self.now + seconds
        while self.now < end:
            self.now += step
            out.append(wd.poll())
        return out


def test_present_device_is_left_alone_and_location_remembered():
    f = Fake()
    wd = f.wd()
    assert set(f.advance(wd, 60)) == {"present"}
    assert f.cmds == [] and f.remembered == ["3/2"]


def test_missing_less_than_10s_does_nothing_then_cycles_once():
    f = Fake()
    wd = f.wd()
    f.advance(wd, 10)
    f.present = False
    res = f.advance(wd, 8)                 # 8 s missing
    assert f.cmds == [] and "cycled" not in res
    res = f.advance(wd, 6)
    assert "cycled" in res
    assert f.cmds == [["uhubctl", "-l", "3", "-p", "2", "-a", "cycle", "-d", "3"]]
    assert f.present and wd.poll() == "present"


def test_device_that_returns_by_itself_is_not_cycled():
    f = Fake()
    wd = f.wd()
    f.advance(wd, 4)
    f.present = False
    f.advance(wd, 6)
    f.present = True
    f.advance(wd, 30)
    assert f.cmds == []


def test_boot_grace_no_action_in_first_30s_and_clock_starts_after():
    f = Fake(present=False, up=0.0)
    wd = f.wd()
    res = f.advance(wd, 28)
    assert set(res) == {"grace"} and f.cmds == []
    # after the grace period the 10 s missing timer still has to run
    res = f.advance(wd, 8)
    assert f.cmds == [] and "cycled" not in res
    res = f.advance(wd, 8)
    assert len(f.cmds) == 1


def test_backoff_30_120_600_600_and_failed_verify_is_logged(caplog):
    f = Fake(comes_back_after_cycle=False)
    wd = f.wd()
    f.present = False
    caplog.set_level(logging.INFO, logger="amber.touchwatch")
    times = []
    for _ in range(3000):
        f.now += 2
        if wd.poll() in ("cycled", "failed"):
            times.append(f.now)
        if len(times) == 5:
            break
    assert len(times) == 5
    gaps = [b - a for a, b in zip(times, times[1:])]
    # gap = verify wait (15 s + 4 s cycle) + back-off, polled every 2 s
    for gap, back in zip(gaps, (30, 120, 600, 600)):
        assert back <= gap - 19 + 4 and gap <= back + 19 + 6
    assert "did NOT come back" in caplog.text and "attempt 1" in caplog.text and "attempt 5" in caplog.text


def test_backoff_resets_after_stable_and_not_before():
    f = Fake()
    wd = f.wd()
    f.advance(wd, 4)
    f.present = False
    f.advance(wd, 14)                       # cycle 1, device back
    assert len(f.cmds) == 1 and wd.attempts == 1
    f.advance(wd, 300)                      # present but not stable yet
    assert wd.attempts == 1
    f.advance(wd, 400)
    assert wd.attempts == 0
    f.present = False
    f.advance(wd, 14)
    assert len(f.cmds) == 2 and wd.backoff() == 30.0


def test_drop_soon_after_a_cycle_waits_for_backoff():
    f = Fake()
    wd = f.wd()
    f.advance(wd, 4)
    f.present = False
    f.advance(wd, 14)
    assert len(f.cmds) == 1
    f.present = False                       # drops again right away
    f.advance(wd, 20)
    assert len(f.cmds) == 1
    f.advance(wd, 40)
    assert len(f.cmds) == 2


def test_dry_run_never_runs_the_command(caplog):
    f = Fake()
    wd = f.wd(dry_run=True)
    f.advance(wd, 4)
    f.present = False
    caplog.set_level(logging.INFO, logger="amber.touchwatch")
    f.advance(wd, 20)
    assert f.cmds == [] and "dry run" in caplog.text


def test_only_the_configured_hub_port_is_ever_cycled():
    f = Fake()
    wd = f.wd(last_seen="1/4")              # remembered elsewhere (stale)
    f.advance(wd, 4)
    f.present = False
    f.advance(wd, 20)
    assert all(c[:5] == ["uhubctl", "-l", "3", "-p", "2"] for c in f.cmds) and f.cmds


def test_target_validation_rejects_bad_config():
    assert tw.parse_target({"id": "0712:0009", "hub": "3", "port": 2}) == T
    assert tw.parse_target({"id": "0712:0009", "hub": "1-1.4", "port": 1}).hub == "1-1.4"
    for bad in ({"id": "0712", "hub": "3", "port": 2}, {"id": "0712:0009", "hub": "3; reboot", "port": 2},
                {"id": "0712:0009", "hub": "-a", "port": 2}, {"id": "0712:0009", "hub": "3", "port": 0},
                {"id": "0712:0009", "hub": "3", "port": "2"}, {"id": "0712:0009", "hub": "3", "port": True}):
        assert tw.parse_target(bad) is None


def test_find_device_in_fake_sysfs(tmp_path):
    for name, v, p in (("1-1", "1d6b", "0002"), ("3-2", "0712", "0009"), ("3-1", "1235", "8206")):
        d = tmp_path / name
        d.mkdir()
        (d / "idVendor").write_text(v + "\n")
        (d / "idProduct").write_text(p + "\n")
    (tmp_path / "3-2:1.0").mkdir()
    assert tw.find_device(T, tmp_path) == "3-2"
    assert tw.find_device(Target("dead", "beef", "3", 2), tmp_path) is None
    assert tw.find_device(T, tmp_path / "nope") is None


def test_location_of():
    assert tw.location_of("3-2") == "3/2" and tw.location_of("1-1.4") == "1-1/4" and tw.location_of("1-1.4.2") == "1-1.4/2"


def test_defaults_and_schema_agree():
    from amber import paths
    d = json.loads(paths.DEFAULTS.read_text())["hardware"]["touch_usb"]
    assert tw.parse_target(d) == T and d["enabled"] is True and d == tw.DEFAULTS
    keys = json.loads(paths.SCHEMA.read_text())["keys"]
    from amber import settings
    for k, v in d.items():
        spec = keys[f"hardware.touch_usb.{k}"]
        assert settings._check_value(f"hardware.touch_usb.{k}", spec, v) is None
    assert settings._check_value("x", keys["hardware.touch_usb.hub"], "3; rm") is not None


@pytest.mark.parametrize("rc", [127, 1])
def test_uhubctl_missing_or_failing_is_logged_and_polling_continues(rc, caplog):
    f = Fake(comes_back_after_cycle=False)
    f.rc = rc
    wd = f.wd()
    f.advance(wd, 4)
    f.present = False
    caplog.set_level(logging.INFO, logger="amber.touchwatch")
    res = f.advance(wd, 40)
    assert "failed" in res and f"uhubctl failed (exit {rc})" in caplog.text and "did NOT come back" in caplog.text
    assert len(f.cmds) == 1                      # back-off holds, no retry storm
    assert wd.poll() in ("wait", "missing")


def test_run_raising_is_caught(caplog):
    f = Fake()
    def boom(cmd): raise OSError("no uhubctl")
    wd = Watchdog(T, f.find, f.uptime, boom, sleep=f.sleep, clock=f.clock)
    f.advance(wd, 4)
    f.present = False
    caplog.set_level(logging.INFO, logger="amber.touchwatch")
    f.advance(wd, 30)
    assert "uhubctl failed (exit 127)" in caplog.text


def test_exception_inside_poll_does_not_stop_the_loop(caplog):
    class Bad:
        def poll(self): raise RuntimeError("bug")
    tw.safe_poll(Bad())
    assert "poll failed" in caplog.text
    # the loop itself: a poll that raises every time still finishes all iterations
    sleeps = []
    cfg = dict(tw.DEFAULTS)
    import unittest.mock as m
    with m.patch.object(tw.Watchdog, "poll", side_effect=RuntimeError("bug")), \
         m.patch.object(tw, "read_last_seen", return_value=""):
        assert tw.serve(cfg, polls=3, sleep=sleeps.append, run=lambda c: (_ for _ in ()).throw(AssertionError)) == 0
    assert sleeps == [tw.POLL_S] * 3


def test_disabled_stays_alive_and_never_runs(caplog):
    calls = []
    caplog.set_level(logging.INFO, logger="amber.touchwatch")
    assert tw.serve({**tw.DEFAULTS, "enabled": False}, polls=2, sleep=lambda s: None, run=calls.append) == 0
    assert calls == [] and "disabled" in caplog.text


def test_invalid_config_exits_2_and_never_runs():
    calls = []
    assert tw.serve({**tw.DEFAULTS, "hub": "3; reboot"}, polls=2, sleep=lambda s: None, run=calls.append) == 2
    assert calls == []
