"""OS updates (backend/osupdates.py): parsing apt output, security / held classification, rate limit, playback gating, the manual
install flow and the nightly root job (idle gating, held-back filtering). No apt, no systemd: every external call is a fake."""
import asyncio
import json
import types

import pytest

from amber.backend import osupdates as osu
from amber.backend.osupdates import OsUpdateError, OsUpdates

pytestmark = pytest.mark.filterwarnings('ignore::pytest.PytestWarning')

APT_LIST = """Listing...
chromium/stable 1:156.0.8078.149-1~deb13u1+rpt1 arm64 [upgradable from: 1:156.0.8078.129-1~deb13u1+rpt1]
dbus/stable-security 1.16.6-0+deb13u1 arm64 [upgradable from: 1.16.2-2]
dbus-system-bus-common/stable-security,stable-security 1.16.6-0+deb13u1 all [upgradable from: 1.16.2-2]
linux-image-rpi-2712/stable-security 6.12.62-1 arm64 [upgradable from: 6.12.47-1]
pipewire/stable 1.4.2-1 arm64 [upgradable from: 1.4.1-1]
libasound2t64/stable-security 1.2.14-1 arm64 [upgradable from: 1.2.13-1]
rpi-eeprom/stable 28.9-1 all [upgradable from: 28.8-1]
camilladsp/stable 3.0 arm64 [upgradable from: 2.0]
WARNING: apt does not have a stable CLI interface. Use with caution in scripts.
"""


def test_parse_classifies_security_and_held():
    pkgs = {p["name"]: p for p in osu.parse_upgradable(APT_LIST)}
    assert set(pkgs) == {"chromium", "dbus", "dbus-system-bus-common", "linux-image-rpi-2712", "pipewire", "libasound2t64", "rpi-eeprom", "camilladsp"}
    assert pkgs["dbus"]["security"] and not pkgs["dbus"]["held"]
    assert pkgs["dbus-system-bus-common"]["security"]                       # duplicate suite, still one package
    assert not pkgs["chromium"]["security"] and not pkgs["chromium"]["held"]
    assert pkgs["linux-image-rpi-2712"]["held"] and pkgs["linux-image-rpi-2712"]["security"]
    assert all(pkgs[n]["held"] for n in ("pipewire", "libasound2t64", "rpi-eeprom", "camilladsp"))
    s = osu.summarize(list(pkgs.values()))
    assert s["security"] == 2 and s["other"] == 1 and s["held_n"] == 5       # dbus x2 / chromium / the five held
    assert osu.security_plan(list(pkgs.values())) == ["dbus", "dbus-system-bus-common"]


def test_held_back_patterns():
    for n in ("linux-image-6.12", "raspberrypi-kernel", "raspi-firmware", "rpi-eeprom", "pipewire-pulse", "libpipewire-0.3-0",
              "wireplumber", "libasound2", "alsa-utils", "camilladsp"):
        assert osu.is_held(n), n
    for n in ("openssl", "libc6", "chromium", "firmware-atheros", "linux-libc-dev"):
        assert not osu.is_held(n), n


def test_idle_now_needs_standby_and_no_playback():
    assert osu.idle_now({"now": {"playing": False}, "standby": True})
    assert not osu.idle_now({"now": {"playing": True}, "standby": True})
    assert not osu.idle_now({"now": {"playing": False}, "standby": False})
    assert not osu.idle_now({"now": {"playing": False}, "standby": True, "usb": {"state": "running"}})
    assert not osu.idle_now({"now": {"playing": False}, "standby": True, "usb": {"state": "starting"}})
    assert osu.idle_now({"now": {"playing": False}, "standby": True, "usb": {"state": "idle"}})
    assert not osu.idle_now({})


class FakeSys:
    """systemctl + apt list for the backend side; the job's result file is written by `finish`."""

    def __init__(self, tmp):
        self.calls, self.dir, self.listing, self.start_rc, self.active = [], tmp, APT_LIST, 0, "inactive"
        self.on_start = None

    async def __call__(self, *args, timeout=0, **kw):
        self.calls.append(args)
        if args[0] == "systemctl" and args[1] == "start":
            if self.on_start and self.start_rc == 0:
                self.on_start(args[-1])
            return self.start_rc, "" if self.start_rc == 0 else "Access denied"
        if args[0] == "systemctl":
            return 0, f"ActiveState={self.active}\n"
        assert "apt" in args and "--upgradable" in args, args
        return 0, self.listing

    def starts(self):
        return [a[-1] for a in self.calls if a[:2] == ("systemctl", "start")]


def make(tmp_path, **kw):
    fake = FakeSys(tmp_path)
    clock = kw.pop("clock", [10000.0])

    async def nosleep(_):
        await asyncio.sleep(0)
    svc = OsUpdates(run=fake, wall=lambda: clock[0], state_dir=tmp_path, sleep=nosleep, reboot_file=tmp_path / "reboot-required", **kw)

    def job_done(unit, ok=True, **extra):
        (tmp_path / "result.json").write_text(json.dumps({"job": unit.split("@")[1].split(".")[0], "ok": ok, "finished": clock[0] + 5, **extra}))
    fake.on_start = job_done
    return svc, fake, clock


@pytest.mark.asyncio
async def test_check_runs_job_then_counts(tmp_path):
    svc, fake, clock = make(tmp_path)
    r = await svc.check()
    assert fake.starts() == ["amber-osupdate@check.service"]
    assert r["status"] == "idle" and (r["security"], r["other"], r["held_n"], r["total"]) == (2, 1, 5, 8) and r["checked_at"] == 10005.0
    assert ("systemctl", "start", "--no-block", "amber-osupdate@check.service") == fake.calls[0][:4]


@pytest.mark.asyncio
async def test_check_refused_during_playback_and_when_busy(tmp_path):
    playing = [True]
    svc, fake, clock = make(tmp_path, playing=lambda: playing[0])
    with pytest.raises(OsUpdateError, match="PLAYBACK"):
        await svc.check()
    assert fake.starts() == []
    playing[0] = False
    svc.st["status"] = "applying"
    with pytest.raises(OsUpdateError, match="already running"):
        await svc.check()


@pytest.mark.asyncio
async def test_manual_check_rate_limit(tmp_path):
    svc, fake, clock = make(tmp_path)
    await svc.check()
    clock[0] += 10
    with pytest.raises(OsUpdateError, match="moment ago"):
        await svc.check()
    clock[0] += 120
    await svc.check()
    assert len(fake.starts()) == 2


@pytest.mark.asyncio
async def test_failed_check_reports_error(tmp_path):
    svc, fake, clock = make(tmp_path)
    fake.on_start = lambda u: (tmp_path / "result.json").write_text(json.dumps({"job": "check", "ok": False, "error": "Temporary failure resolving", "finished": clock[0] + 1}))
    r = await svc.check()
    assert r["status"] == "failed" and "resolving" in r["error"]
    fake.start_rc = 1
    clock[0] += 100
    assert (await svc.check())["status"] == "failed" and "could not start" in svc.state()["error"]


@pytest.mark.asyncio
async def test_auto_check_every_6h_not_during_playback(tmp_path):
    playing = [True]
    svc, fake, clock = make(tmp_path, playing=lambda: playing[0])
    await svc.step()                                       # too early after start
    clock[0] += osu.FIRST_CHECK_S + 1
    await svc.step()                                       # due, but playing
    assert fake.starts() == []
    playing[0] = False
    await svc.step()
    assert fake.starts() == ["amber-osupdate@check.service"]
    clock[0] += 3600 * 5
    await svc.step()
    assert len(fake.starts()) == 1                         # not before 6 h
    clock[0] += 3600 * 2
    await svc.step()
    assert len(fake.starts()) == 2


@pytest.mark.asyncio
async def test_install_flow_and_reboot_flag(tmp_path):
    svc, fake, clock = make(tmp_path)
    with pytest.raises(OsUpdateError, match="CHECK FOR UPDATES"):
        await svc.install()                                # nothing known yet
    await svc.check()
    await svc.install()
    assert svc.state()["status"] == "applying"
    fake.listing = "Listing...\n"
    (tmp_path / "reboot-required").write_text("*** System restart required ***")
    await svc._task
    s = svc.state()
    assert s["status"] == "idle" and s["total"] == 0 and s["reboot_required"] is True
    assert s["last_install"]["ok"] and not s["last_install"]["auto"] and fake.starts()[-1] == "amber-osupdate@install.service"
    with pytest.raises(OsUpdateError):
        await svc.install()


@pytest.mark.asyncio
async def test_install_failure_shows_error(tmp_path):
    svc, fake, clock = make(tmp_path)
    await svc.check()
    clock[0] += 100
    fake.on_start = lambda u: (tmp_path / "result.json").write_text(json.dumps({"job": "install", "ok": False, "error": "dpkg was interrupted", "finished": clock[0] + 1}))
    await svc.install()
    await svc._task
    assert svc.state()["status"] == "failed" and "dpkg" in svc.state()["error"] and svc.state()["last_install"]["ok"] is False


@pytest.mark.asyncio
async def test_step_picks_up_the_nightly_result(tmp_path):
    svc, fake, clock = make(tmp_path)
    fake.listing = "Listing...\n"
    (tmp_path / "result.json").write_text(json.dumps({"job": "security", "ok": True, "installed": 3, "finished": 9999999.0}))
    await svc.step()
    li = svc.state()["last_install"]
    assert li["auto"] and li["n"] == 3 and li["ok"] and fake.starts() == []


# ---------------------------------------------------------------------------------------------- the root job
class FakeApt:
    def __init__(self, sim=""):
        self.calls, self.sim, self.rc = [], sim, {}

    def __call__(self, *args, timeout=0):
        self.calls.append(args)
        out = self.sim if args[0] == "-s" else ""
        return types.SimpleNamespace(returncode=self.rc.get(args[0], 0), stdout=out, stderr="boom" if self.rc.get(args[0]) else "")


def run_job(tmp_path, mode="security", *, apt=None, state=None, listing=None, now=1e9):
    apt = apt or FakeApt()
    pk = osu.parse_upgradable(listing if listing is not None else APT_LIST)
    rc = osu.job(mode, tmp_path, apt=apt, lister=lambda: pk, fetch=lambda: state, now=lambda: now)
    res = json.loads((tmp_path / "result.json").read_text()) if (tmp_path / "result.json").exists() else None
    return rc, res, apt


IDLE = {"now": {"playing": False}, "standby": True}


def test_job_security_installs_only_non_held_security(tmp_path):
    sim = "Inst dbus [1] (2 Debian-Security:13/stable-security [arm64])\nInst dbus-system-bus-common [1] (2 x [all])\n"
    rc, res, apt = run_job(tmp_path, apt=FakeApt(sim), state=IDLE)
    assert rc == 0 and res["ok"] and res["installed"] == 2 and res["job"] == "security"
    inst = [a for a in apt.calls if a[0] == "install"][0]
    assert inst[-2:] == ("dbus", "dbus-system-bus-common") and "--only-upgrade" in inst
    assert not any(n in inst for n in ("linux-image-rpi-2712", "libasound2t64", "pipewire", "chromium"))
    assert [a[0] for a in apt.calls] == ["update", "-s", "install"]
    assert (tmp_path / "security-last").exists()


def test_job_security_skips_when_busy_or_unreadable(tmp_path):
    for st in ({"now": {"playing": True}, "standby": True}, {"now": {"playing": False}, "standby": True, "usb": {"state": "running"}}, {"now": {"playing": False}, "standby": False}, None):
        rc, res, apt = run_job(tmp_path, state=st)
        assert rc == 0 and res is None and apt.calls == []


def test_job_security_once_a_day(tmp_path):
    (tmp_path / "security-last").write_text(str(1e9 - 3600))
    rc, res, apt = run_job(tmp_path, state=IDLE)
    assert rc == 0 and res is None and apt.calls == []
    (tmp_path / "security-last").write_text(str(1e9 - osu.SECURITY_EVERY_S - 1))
    assert run_job(tmp_path, apt=FakeApt("Inst dbus [1] (2 x [arm64])\n"), state=IDLE)[1]["ok"]


def test_job_security_aborts_when_a_held_package_is_pulled_in_or_something_removed(tmp_path):
    rc, res, apt = run_job(tmp_path, apt=FakeApt("Inst dbus [1] (2 x)\nInst libasound2 [1] (2 x)\n"), state=IDLE)
    assert rc == 1 and not res["ok"] and "held-back libasound2" in res["error"] and not any(a[0] == "install" for a in apt.calls)
    rc, res, apt = run_job(tmp_path, apt=FakeApt("Remv foo [1]\nInst dbus [1] (2 x)\n"), state=IDLE)
    assert rc == 1 and "remove foo" in res["error"]
    assert not (tmp_path / "security-last").exists()


def test_job_security_nothing_to_do_and_apt_update_failure(tmp_path):
    rc, res, apt = run_job(tmp_path, state=IDLE, listing="Listing...\nlinux-image-rpi-2712/stable-security 2 arm64 [upgradable from: 1]\n")
    assert rc == 0 and res["ok"] and res["installed"] == 0 and [a[0] for a in apt.calls] == ["update"]
    (tmp_path / "security-last").unlink()
    bad = FakeApt()
    bad.rc["update"] = 100
    rc, res, apt = run_job(tmp_path, apt=bad, state=IDLE)
    assert rc == 1 and not res["ok"]


def test_job_check_and_install_modes(tmp_path):
    rc, res, apt = run_job(tmp_path, "check")
    assert rc == 0 and res["ok"] and res["job"] == "check" and apt.calls[0][0] == "update"
    class Inst(FakeApt):
        def __call__(self, *a, timeout=0):
            r = super().__call__(*a, timeout=timeout)
            r.stdout = "Setting up a (1)\nSetting up b (1)\n"
            return r
    rc, res, apt = run_job(tmp_path, "install", apt=Inst())
    assert res["ok"] and res["installed"] == 2 and apt.calls[0][0] == "full-upgrade"
    assert run_job(tmp_path, "nonsense")[0] == 2
