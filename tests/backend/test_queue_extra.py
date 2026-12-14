"""impl-queue: SoloistClient.skip_next_n, duplicates on NAS, the output duck around a Spotify jump. Fakes only, never a live Soloist."""
import asyncio

import pytest

from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd
from amber.backend.spotify import SoloistClient
from test_queue import Solo, entry, ctrl  # noqa: F401  (ctrl is a fixture)

pytestmark = pytest.mark.asyncio


class Flaky(Solo):
    def __init__(self, ok=2):
        super().__init__()
        self.ok = ok

    async def _send_raw(self, command, **args):
        if len(self.cmds) >= self.ok:
            return False
        self.cmds.append((command, args))
        return True


async def test_skip_next_n_sends_n_commands_with_a_gap(monkeypatch):
    s, sleeps = Solo(), []

    async def fake_sleep(t):
        sleeps.append(t)
    monkeypatch.setattr("amber.backend.spotify.asyncio.sleep", fake_sleep)
    assert await s.skip_next_n(3) == 3
    assert s.cmds == [("skip_next", {})] * 3 and sleeps == [0.15, 0.15]
    s.cmds.clear()
    assert await s.skip_next_n(0) == 0 and s.cmds == []


async def test_skip_next_n_reports_a_failure_part_way():
    s = Flaky(ok=2)
    assert await s.skip_next_n(4, gap_s=0) == 2


async def test_jump_part_way_says_so_and_still_restores_the_output(ctrl, monkeypatch):
    ducks = []
    orig = ctrl._duck

    async def duck(down):
        ducks.append(down)
        await orig(down)
    ctrl._duck = duck
    ctrl.spotify.queue = {"previous": [], "upcoming": [entry(1), entry(2), entry(3)]}
    flaky = Flaky(ok=1)
    ctrl.spotify._send_raw = flaky._send_raw.__func__.__get__(ctrl.spotify)  # first skip goes out, then Soloist is gone
    ctrl.spotify.ok = 1
    monkeypatch.setattr("amber.backend.spotify.SKIP_GAP_S", 0)
    with pytest.raises(CommandError, match="HALFWAY"):
        await ctrl.handle_cmd(None, "queue.jump", {"source": "spotify", "index": 2})
    assert ducks == [True, False]


async def test_jump_ducks_the_output_until_the_target_plays(ctrl, monkeypatch):
    monkeypatch.setattr("amber.backend.spotify.SKIP_GAP_S", 0)
    mutes = []
    orig = ctrl.camilla.set_main_mute

    async def mute(on):
        mutes.append(on)
        await orig(on)
    ctrl.camilla.set_main_mute = mute
    ctrl.spotify.queue = {"previous": [], "upcoming": [entry(1), entry(2)]}
    ctrl.spotify.now = {**ctrl.spotify.now, "uri": "spotify:track:cur"}

    async def arrive():
        await asyncio.sleep(0.1)
        ctrl.spotify.now = {**ctrl.spotify.now, "uri": "spotify:track:t2"}
    task = asyncio.ensure_future(arrive())
    await ctrl.handle_cmd(None, "queue.jump", {"source": "spotify", "index": 1})
    await task
    assert mutes == [True, False]                       # muted for the skips, unmuted (user not muted) once t2 plays
    assert ctrl.spotify.now["uri"] == "spotify:track:t2"


async def test_jump_unmute_follows_the_users_mute(ctrl, monkeypatch):
    monkeypatch.setattr("amber.backend.spotify.SKIP_GAP_S", 0)
    ctrl.jump_wait_s = 0
    ctrl.volume.set_muted(True)
    mutes = []
    orig = ctrl.camilla.set_main_mute

    async def mute(on):
        mutes.append(on)
        await orig(on)
    ctrl.camilla.set_main_mute = mute
    ctrl.spotify.queue = {"previous": [], "upcoming": [entry(1)]}
    await ctrl.handle_cmd(None, "queue.jump", {"source": "spotify", "index": 0})
    assert mutes == [True, True]
