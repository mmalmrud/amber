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
    assert ctrl.snapshot()["now"]["title"] == "" and ctrl.snapshot()["now"]["uri"] is None and ctrl.snapshot()["standby"]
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
    assert ctrl.snapshot()["now"]["title"] == "" and ctrl.snapshot()["now"]["source"] == "nas"
    await ctrl.dispatch_idle(ctrl.idle.activity())
    assert ctrl.snapshot()["now"]["title"] == ""


async def test_standby_survives_a_failing_source(ctrl):
    async def boom(*a):
        raise RuntimeError("mpd gone")
    ctrl.mpd.command = boom
    ctrl.now = {**empty_now("nas"), "title": "Old"}
    await ctrl.dispatch_idle(ctrl.idle.enter_standby())
    assert ctrl.snapshot()["standby"] and ctrl.camilla.main_mute
