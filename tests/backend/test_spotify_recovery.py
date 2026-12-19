"""Soloist boot race: logged out with a saved session -> restart amber-soloist with backoff; no session -> the real "not paired" case.
Plus NAS seek (MPD seekcur) through transport.seek."""
import asyncio

import pytest
import pytest_asyncio

pytestmark = pytest.mark.asyncio

from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd, MpdError
from amber.backend.spotify import SoloistClient, saved_session_exists


class Rig(SoloistClient):
    def __init__(self, session=True, delays=(0.01, 0.02, 0.03)):
        self.restarts = 0
        self.has_session = session

        async def restart():
            self.restarts += 1
        super().__init__(clock=lambda: 1000.0, session_exists=lambda: self.has_session, restart=restart, recover_delays=delays)
        self.connected = True

    async def _send_raw(self, command, **args):
        return True


async def settle(n=0.1):
    await asyncio.sleep(n)


async def test_login_failure_with_saved_session_restarts_with_growing_backoff():
    c = Rig(delays=(0.02, 0.05, 0.05))
    await c.handle({"type": "auth_state", "logged_in": False})
    assert c.recovering and c.restarts == 0
    await settle(0.04)
    assert c.restarts == 1 and c.recover_step == 1 and c.recovering      # still logged out until the next auth_state says otherwise
    await c.handle({"type": "auth_state", "logged_in": False})          # soloist came back and failed again: the second delay
    await settle(0.03)
    assert c.restarts == 1                                               # 0.05 s not elapsed yet
    await settle(0.05)
    assert c.restarts == 2 and c.recover_step == 2
    await c.handle({"type": "auth_state", "logged_in": False})
    await c.handle({"type": "auth_state", "logged_in": False})          # a repeated report does not schedule twice
    await settle(0.1)
    assert c.restarts == 3                                               # the last delay repeats (capped)


async def test_good_login_resets_backoff_and_cancels_pending_restart():
    c = Rig(delays=(0.05, 0.2))
    await c.handle({"type": "auth_state", "logged_in": False})
    await settle(0.07)
    assert c.recover_step == 1
    await c.handle({"type": "auth_state", "logged_in": False})
    await c.handle({"type": "auth_state", "logged_in": True})
    assert c.recover_step == 0 and not c.recovering
    await settle(0.3)
    assert c.restarts == 1                                               # the pending second restart was cancelled


async def test_no_saved_session_is_plain_not_paired_without_restarts():
    c = Rig(session=False)
    await c.handle({"type": "auth_state", "logged_in": False})
    await settle()
    assert c.restarts == 0 and not c.recovering and c.logged_in is False


async def test_restart_failure_does_not_kill_recovery():
    c = Rig(delays=(0.01, 0.01))

    async def boom():
        c.restarts += 1
        raise OSError("no systemctl")
    c.restart = boom
    await c.handle({"type": "auth_state", "logged_in": False})
    await settle(0.05)
    await c.handle({"type": "auth_state", "logged_in": False})
    await settle(0.05)
    assert c.restarts == 2


async def test_auth_state_during_restart_still_schedules_next_attempt():
    c = Rig(delays=(0.01, 0.01))

    async def restart():
        c.restarts += 1
        if c.restarts == 1:
            await c.handle({"type": "auth_state", "logged_in": False})      # Soloist is back before systemctl returned
    c.restart = restart
    await c.handle({"type": "auth_state", "logged_in": False})
    await settle(0.15)
    assert c.restarts >= 2


async def test_saved_session_detection_paired_and_unpaired_layouts(tmp_path):
    assert not saved_session_exists(tmp_path / "missing")
    for f in (".device_id", ".lock", "soloist.pid", "ws.addr", "ws.port", "settings/ad-device-state", "credentials/api_key",
              "cache/Storage/x", "crashpad/x", "cache/user_settings"):         # what an unpaired Soloist has
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("x")
    assert not saved_session_exists(tmp_path)
    (tmp_path / "settings/Users/abc-user").mkdir(parents=True)               # empty user dir: not yet a session
    assert not saved_session_exists(tmp_path)
    (tmp_path / "settings/Users/abc-user/s").write_text("x")                 # after a login
    assert saved_session_exists(tmp_path)


async def test_saved_session_detected_from_cache_users_too(tmp_path):
    (tmp_path / "cache/Users/abc-user").mkdir(parents=True)
    (tmp_path / "cache/Users/abc-user/c").write_text("x")
    assert saved_session_exists(tmp_path)


# ---- state wording
class FakeSp:
    def __init__(self, recovering, logged_in):
        self.connected, self.logged_in, self.recovering = True, logged_in, recovering
        self.now, self.on_now, self.on_volume, self.on_queue = {}, None, None, None
        self.device_name, self.active = None, None

    async def send(self, *a, **k):
        return True

    async def run(self):
        await asyncio.sleep(3600)

    async def close(self):
        pass


async def make_ctrl(sp):
    c = Controller(MockCamilla(), MockMpd(), clock=lambda: 1000.0, ramp_s=0, throttle_s=0, dsp_min_interval_s=0,
                   state_delay_s=0.01, version="test", spotify=sp)
    await c.apply_dsp(force=True)
    return c


async def test_state_says_connecting_while_recovering_and_paired_only_when_no_session(env):
    c = await make_ctrl(FakeSp(recovering=True, logged_in=False))
    sv = c.snapshot()["services"]
    assert sv["spotify_connecting"] is True and sv["spotify_paired"] is None
    with pytest.raises(CommandError, match="connecting"):
        await c.handle_cmd(None, "spotify.play", {"uri": "spotify:album:abc"})
    await c.writer.flush()
    c = await make_ctrl(FakeSp(recovering=False, logged_in=False))
    sv = c.snapshot()["services"]
    assert sv["spotify_connecting"] is False and sv["spotify_paired"] is False
    await c.writer.flush()


# ---- NAS seek
@pytest_asyncio.fixture
async def nas(env):
    mpd = MockMpd()
    seeks = []
    real = mpd.seek

    async def seek(p):
        seeks.append(p)
        await real(p)
    mpd.seek = seek
    c = Controller(MockCamilla(), mpd, clock=lambda: 1000.0, ramp_s=0, throttle_s=0, dsp_min_interval_s=0,
                   state_delay_s=0.01, version="test")
    c.seeks = seeks
    await c.apply_dsp(force=True)
    yield c
    await c.writer.flush()


async def test_nas_seek_goes_to_mpd_and_updates_position(nas):
    await nas._select_source("nas")
    nas.now = {**nas.now, **(await nas.mpd.poll()), "source": "nas"}
    await nas.handle_cmd(None, "transport.seek", {"position": 100})
    assert nas.seeks == [100.0]
    assert abs(nas.now["position"] - 100) < 2


async def test_nas_seek_clamps_to_duration_and_rejects_negative_and_idle(nas):
    await nas._select_source("nas")
    with pytest.raises(CommandError):                                     # nothing loaded
        await nas.handle_cmd(None, "transport.seek", {"position": 5})
    nas.now = {**nas.now, **(await nas.mpd.poll()), "source": "nas"}
    dur = nas.now["duration"]
    await nas.handle_cmd(None, "transport.seek", {"position": dur + 500})
    assert nas.seeks == [dur]
    with pytest.raises(CommandError):
        await nas.handle_cmd(None, "transport.seek", {"position": -1})


async def test_nas_seek_mpd_error_becomes_command_error(nas):
    await nas._select_source("nas")
    nas.now = {**nas.now, **(await nas.mpd.poll()), "source": "nas"}

    async def bad(p):
        raise MpdError("MPD is not reachable")
    nas.mpd.seek = bad
    with pytest.raises(CommandError, match="MPD"):
        await nas.handle_cmd(None, "transport.seek", {"position": 3})


async def test_usb_seek_refused(nas):
    nas.now = {**nas.now, "source": "usb"}
    with pytest.raises(CommandError):
        await nas.handle_cmd(None, "transport.seek", {"position": 3})


async def test_mpd_seek_sends_seekcur():
    from amber.backend.mpd import MpdService
    m = MpdService()
    calls = []

    async def call(name, *a, **kw):
        calls.append((name, a))
    m.call = call
    await m.seek(12.3456)
    await m.seek(-4)
    assert calls == [("seekcur", ("12.346",)), ("seekcur", ("0.000",))]
