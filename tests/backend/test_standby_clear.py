"""impl-standby: entering soft standby stops the paused source and clears NOW and the queue; waking shows nothing playing. Fakes only."""
import pytest

from amber.backend.mpd import empty_now
from test_queue import ctrl, entry  # noqa: F401  (ctrl is a fixture: fake Soloist, MockMpd, MockCamilla)

pytestmark = pytest.mark.asyncio


async def test_spotify_paused_track_is_stopped_and_cleared_on_standby(ctrl):
    sp = ctrl.spotify
    sp.queue = {"previous": [], "upcoming": [entry(1), entry(2)]}
    ctrl.now = {**ctrl.now, "source": "spotify", "title": "Now Song", "uri": "spotify:track:cur", "playing": False}
    assert (await ctrl._queue_payload("spotify"))["upcoming"]
    await ctrl.dispatch_idle(ctrl.idle.enter_standby())
    assert ("pause", {}) in sp.cmds and not any(c[0] in ("play", "skip_next") for c in sp.cmds)
    assert ctrl.snapshot()["now"]["title"] == "" and ctrl.snapshot()["now"].get("uri") is None and ctrl.snapshot()["standby"]
    q = await ctrl._queue_payload("spotify")
    assert q["upcoming"] == [] and q["current"] is None
    # Soloist's paused echo of the same track does not bring it back (while standby or after waking)
    await ctrl._on_spotify({**sp.now, "playing": False})
    assert ctrl.now["title"] == ""
    await ctrl.dispatch_idle(ctrl.idle.activity())
    assert not ctrl.snapshot()["standby"] and ctrl.snapshot()["now"]["title"] == ""
    assert (await ctrl._queue_payload("spotify"))["upcoming"] == []
    # playing again shows the new state
    await ctrl._on_spotify({**sp.now, "playing": True})
    assert ctrl.now["title"] == "Now Song" and (await ctrl._queue_payload("spotify"))["upcoming"]


async def test_nas_paused_track_is_stopped_and_queue_emptied_on_standby(ctrl):
    mpd, calls = ctrl.mpd, []
    orig_cmd, orig_call = mpd.command, mpd.call

    async def command(name):
        calls.append(name)
        return await orig_cmd(name)

    async def call(name, *a):
        calls.append(name)
        return await orig_call(name, *a)
    mpd.command, mpd.call = command, call
    ctrl.now = {**empty_now("nas"), "title": "Old", "artist": "A"}
    await ctrl.dispatch_idle(ctrl.idle.enter_standby())
    assert calls == ["stop", "clear"]
    assert ctrl.snapshot()["now"]["title"] == "" and ctrl.snapshot()["now"]["source"] is None
    await ctrl.dispatch_idle(ctrl.idle.activity())
    assert ctrl.snapshot()["now"]["title"] == ""


async def test_standby_survives_a_failing_source(ctrl):
    async def boom(*a):
        raise RuntimeError("mpd gone")
    ctrl.mpd.command = boom
    ctrl.now = {**empty_now("nas"), "title": "Old"}
    await ctrl.dispatch_idle(ctrl.idle.enter_standby())
    assert ctrl.snapshot()["standby"] and ctrl.camilla.main_mute


async def test_bluetooth_is_paused_and_now_cleared_on_standby(ctrl):
    sent = []

    async def pause():
        sent.append("pause")
        return True

    class BT:
        def snapshot(self):
            return {"connected": True, "available": True}
    bt = BT()
    bt.pause = pause
    ctrl.bluetooth = bt
    ctrl.now = {**empty_now("bluetooth"), "title": "Phone Song", "device": "Phone"}
    await ctrl.dispatch_idle(ctrl.idle.enter_standby())
    assert sent == ["pause"] and ctrl.now["title"] == "" and ctrl.now["source"] is None


async def test_usb_input_is_stopped_and_unselected_on_standby(ctrl):
    stops = []
    orig = ctrl._usb_stop

    async def usb_stop(duck=None):
        stops.append(duck)
        return await orig(duck)
    ctrl._usb_stop = usb_stop
    ctrl.now = {**empty_now("usb"), "title": "USB · CARD", "device": "CARD"}
    await ctrl.dispatch_idle(ctrl.idle.enter_standby())
    assert stops == [None]                     # default duck: _usb_stop ramps itself
    assert ctrl.now["source"] is None and ctrl.snapshot()["standby"]


async def test_boot_in_saved_standby_hides_soloists_paused_echo(ctrl):
    from amber.backend import state as state_store
    from amber.backend.controller import Controller
    from amber.backend.camilla import MockCamilla
    from amber.backend.mpd import MockMpd
    s = state_store.load()
    await state_store.StateWriter().flush({**s, "standby": True, "source": "spotify"})
    c = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t", spotify=ctrl.spotify, spotify_web=ctrl.spotify_web)
    assert c.idle.standby
    c.spotify.queue = {"previous": [], "upcoming": [entry(1)]}
    await c._on_spotify({**ctrl.spotify.now, "playing": False})
    assert c.now["title"] == "" and (await c._queue_payload("spotify"))["upcoming"] == []


# ---- UX2-38: after standby no source is selected ----
async def test_standby_unselects_the_source_and_wake_keeps_it_unselected(ctrl):
    from amber.backend import state as state_store
    ctrl.now = {**empty_now("nas"), "title": "Old"}
    await ctrl.dispatch_idle(ctrl.idle.enter_standby())
    assert ctrl.snapshot()["now"]["source"] is None and ctrl.snapshot()["standby"]
    await ctrl.dispatch_idle(ctrl.idle.activity())                   # wake: still no source, nothing playing
    snap = ctrl.snapshot()
    assert not snap["standby"] and snap["now"]["source"] is None and not snap["now"]["playing"] and snap["now"]["title"] == ""
    await ctrl.writer.flush(ctrl._persisted())
    assert state_store.load()["source"] is None


async def test_a_source_picked_during_the_wake_animation_stays(ctrl):
    ctrl.now = {**empty_now("nas"), "title": "Old"}
    await ctrl.dispatch_idle(ctrl.idle.enter_standby())
    await ctrl.dispatch_idle(ctrl.idle.activity())
    await ctrl._dispatch(None, "source.select", {"source": "youtube"})
    assert ctrl.snapshot()["now"]["source"] == "youtube"
    await ctrl.dispatch_idle(ctrl.idle.activity())                   # more input: nothing clears it again
    assert ctrl.snapshot()["now"]["source"] == "youtube"


async def test_mpd_started_while_no_source_selects_nas(ctrl):
    ctrl.now = {**empty_now("nas"), "title": "Old"}
    await ctrl.dispatch_idle(ctrl.idle.enter_standby())
    await ctrl.dispatch_idle(ctrl.idle.activity())
    ctrl._mpd_quiet_until = 0              # (standby's own MPD stop is quiet for 3 s)
    await ctrl._on_mpd({"playing": True, "title": "Song", "artist": "", "album": "", "duration": 10, "position": 0, "updated_at": ctrl.clock(), "cover_url": None})
    assert ctrl.now["source"] == "nas"


async def test_boot_in_saved_standby_has_no_source(ctrl):
    from amber.backend import state as state_store
    from amber.backend.controller import Controller
    from amber.backend.camilla import MockCamilla
    from amber.backend.mpd import MockMpd
    s = state_store.load()
    await state_store.StateWriter().flush({**s, "standby": True, "source": None})
    c = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t", spotify=ctrl.spotify, spotify_web=ctrl.spotify_web)
    assert c.now["source"] is None


async def test_mpd_stays_stopped_and_source_none_until_something_plays(ctrl):
    ctrl.now = {**empty_now("nas"), "title": "Old"}
    await ctrl.dispatch_idle(ctrl.idle.enter_standby())
    await ctrl.dispatch_idle(ctrl.idle.activity())
    ctrl._mpd_quiet_until = 0
    await ctrl._on_mpd({"playing": False, "title": "", "artist": "", "album": "", "duration": 0, "position": 0, "updated_at": ctrl.clock(), "cover_url": None})
    assert ctrl.now["source"] is None and not ctrl.now["playing"]


async def test_boot_with_a_saved_null_source_and_no_standby_keeps_none(ctrl):
    from amber.backend import state as state_store
    from amber.backend.controller import Controller
    from amber.backend.camilla import MockCamilla
    from amber.backend.mpd import MockMpd
    s = state_store.load()
    await state_store.StateWriter().flush({**s, "standby": False, "source": None})
    c = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t", spotify=ctrl.spotify, spotify_web=ctrl.spotify_web)
    assert not c.idle.standby and c.now["source"] is None
    for saved in ("bluetooth", "nas", "spotify", "usb", "bogus"):          # a reboot starts with no source, whatever was saved
        await state_store.StateWriter().flush({**s, "standby": False, "source": saved})
        c = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t", spotify=ctrl.spotify, spotify_web=ctrl.spotify_web)
        assert c.now["source"] is None, saved
