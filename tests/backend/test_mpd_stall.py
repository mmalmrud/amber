"""Browsing stalled "after a while": the shared MPD connection and the state broadcast (docs: the 2026-12-15 09:14 log)."""
import asyncio
import types

import pytest

from amber.backend import mpd as M
from amber.backend.controller import Controller

pytestmark = pytest.mark.asyncio


class FakeClient:
    """A python-mpd2 stand-in: one command at a time like the real connection, `wedge` makes MPD stop answering."""
    made: list = []

    def __init__(self):
        self.disconnected = False
        self.wedged = asyncio.Event()           # set: commands never answer (MPD stuck on a stalled HTTP seek)
        self._line = asyncio.Lock()
        FakeClient.made.append(self)

    async def connect(self, host, port):
        await asyncio.sleep(0.01)

    def disconnect(self):
        self.disconnected = True

    async def _cmd(self, result):
        async with self._line:
            if self.wedged.is_set():
                await asyncio.Event().wait()
            await asyncio.sleep(0)
            return result

    async def status(self):
        return await self._cmd({"state": "play", "elapsed": "5", "duration": "200"})

    async def currentsong(self):
        return await self._cmd({"title": "T", "file": "x.mp3"})

    async def lsinfo(self, *a):
        return await self._cmd([{"directory": "a"}])

    async def seekcur(self, *a):
        async with self._line:
            await asyncio.Event().wait()        # MPD blocked on the stream: holds the line


@pytest.fixture
def svc(monkeypatch):
    FakeClient.made = []
    monkeypatch.setattr(M, "CALL_TIMEOUT_S", 0.3)
    monkeypatch.setattr(M, "POLL_TIMEOUT_S", 0.05, raising=False)       # new names: absent on main, where the poll's 3 s is hard-coded
    monkeypatch.setattr(M, "SEEK_TIMEOUT_S", 0.2, raising=False)
    monkeypatch.setattr(M, "_MPDClient", FakeClient)                    # works on both trees
    return M.MpdService()


async def test_concurrent_connects_make_one_connection(svc):
    """The poll and a browse call both found MPD down and each connected: the first connection leaked (MPD allows only 10)."""
    await asyncio.gather(svc.poll(), svc.call("lsinfo", ""), svc.call("lsinfo", ""), svc.poll())
    assert len(FakeClient.made) == 1
    assert svc.connected


async def test_poll_behind_slow_command_does_not_kill_it(svc):
    """A seek holds the MPD line; the 1 Hz poll queued behind it used to time out and drop the connection under it, taking every
    browse call on the same connection down with it. The poll now waits and reports the last state; the seek ends on its own timeout.
    Known limit: a browse call queued behind the seek still waits for it (up to SEEK_TIMEOUT_S = 8 s) and goes down with the
    connection when the seek times out; browsing then recovers by itself on a new connection."""
    assert await svc.poll() is not None
    seek = asyncio.ensure_future(svc.seek(10))
    await asyncio.sleep(0.02)
    frag = await svc.poll()                      # times out behind the seek
    assert frag is not None and frag["title"] == "T"
    assert svc.connected and not FakeClient.made[0].disconnected
    with pytest.raises(M.MpdError):              # the seek is bounded by SEEK_TIMEOUT_S, then the line is dropped and rebuilt
        await asyncio.wait_for(seek, 2)
    assert not svc.connected
    assert await svc.call("lsinfo", "") == [{"directory": "a"}]       # browsing recovers by itself: a new connection
    assert len(FakeClient.made) == 2


async def test_poll_with_nothing_in_flight_still_drops_a_dead_connection(svc):
    assert await svc.poll() is not None
    FakeClient.made[0].wedged.set()
    assert await svc.poll() is None
    assert not svc.connected and FakeClient.made[0].disconnected


async def test_browse_call_is_bounded_while_mpd_is_wedged(svc):
    await svc.poll()
    FakeClient.made[0].wedged.set()
    with pytest.raises(M.MpdError):
        await asyncio.wait_for(svc.call("lsinfo", ""), 2)


async def test_stalled_client_does_not_delay_the_others(monkeypatch):
    """_send_all awaited each client in turn: one peer that stops reading held back every later one, panel included."""
    from amber.backend import controller as C
    monkeypatch.setattr(C, "SEND_TIMEOUT_S", 0.05, raising=False)
    got = []

    class WS:
        def __init__(self, stuck):
            self.stuck, self.closed = stuck, False

        async def send_str(self, t):
            if self.stuck:
                await asyncio.Event().wait()
            got.append(t)

        async def close(self):
            self.closed = True
    stuck, good = C.Client(WS(True)), C.Client(WS(False))
    ctrl = types.SimpleNamespace(clients={stuck, good}, _spawn=lambda coro: asyncio.ensure_future(coro))
    await asyncio.wait_for(Controller._send_all(ctrl, {"type": "state"}), 2)
    assert got and good in ctrl.clients and stuck not in ctrl.clients
    await asyncio.sleep(0.01)
    assert stuck.ws.closed
