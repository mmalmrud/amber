"""browse.open / browse.search answer within the shell's 8 s command window: a stuck source gives a plain refusal."""
import asyncio

import pytest
import pytest_asyncio

from amber.backend import controller as C
from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd
from amber.backend.spotify_api import NeedsReauth, SpotifyApiError

pytestmark = pytest.mark.asyncio
TRACKS = [f"spotify:track:t{i}" for i in range(80)]



class Solo:
    connected, logged_in = True, True
    async def send(self, command, **args): return True
    async def run(self): pass
    async def close(self): pass


class Stuck:
    async def open(self, path, offset=0): await asyncio.sleep(60)
    async def search(self, *a): await asyncio.sleep(60)


@pytest_asyncio.fixture
async def ctrl(env, monkeypatch):
    c = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t")
    c.spotify = Solo()
    c.browse = Stuck()
    monkeypatch.setattr(Controller, "BROWSE_ANSWER_S", 0.05)
    yield c
    c.spotify = None
    await c.writer.flush()


@pytest.mark.parametrize("cmd,a,msg", [
    ("browse.open", {"path": "spotify:home"}, "SPOTIFY DID NOT ANSWER"),
    ("browse.open", {"path": "nas:srv"}, "NAS DID NOT ANSWER"),
    ("browse.search", {"q": "x", "source": "youtube"}, "YOUTUBE DID NOT ANSWER"),
    ("browse.search", {"q": "x"}, "SPOTIFY DID NOT ANSWER"),
])
async def test_stuck_browse_answers_in_time(ctrl, cmd, a, msg):
    with pytest.raises(CommandError) as e:
        await ctrl.handle_cmd(None, cmd, a)
    assert str(e.value) == msg and e.value.key == "{source} DID NOT ANSWER"


async def test_stuck_open_without_source_uses_generic_message(ctrl):
    with pytest.raises(CommandError) as e:
        await ctrl.handle_cmd(None, "browse.open", {"path": "/music"})
    assert str(e.value) == "AMBER DID NOT ANSWER IN TIME"
