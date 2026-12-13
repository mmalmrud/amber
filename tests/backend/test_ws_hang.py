import asyncio
import logging

import pytest

from amber.backend import mpd as M
from amber.backend import app as A
from amber.backend.controller import Controller

from test_ws import Conn, make_client, shell  # noqa: F401

pytestmark = pytest.mark.asyncio


async def test_hung_command_does_not_block_later_ones(shell, monkeypatch):
    ctrl, client = await make_client()
    gate = asyncio.Event()
    orig = Controller.handle_cmd

    async def handle(self, c, cmd, args):
        if cmd == "transport.next":
            await gate.wait()                   # never completes
        return await orig(self, c, cmd, args)
    monkeypatch.setattr(Controller, "handle_cmd", handle)
    try:
        c = Conn(await client.ws_connect("/ws"))
        await c.ws.send_json({"type": "cmd", "id": 1, "cmd": "transport.next", "args": {}})
        r = await c.call(2, "volume.mute", on=True)
        assert r["ok"]
        assert not any(m.get("id") == 1 for m in c.msgs if m["type"] == "reply")
    finally:
        await client.close()


async def test_slow_command_warning(shell, monkeypatch, caplog):
    ctrl, client = await make_client()
    monkeypatch.setattr(A, "SLOW_CMD_S", 0.05)
    orig = Controller.handle_cmd

    async def handle(self, c, cmd, args):
        await asyncio.sleep(0.2)
        return await orig(self, c, cmd, args)
    monkeypatch.setattr(Controller, "handle_cmd", handle)
    try:
        with caplog.at_level(logging.WARNING, logger="amber.app"):
            c = Conn(await client.ws_connect("/ws"))
            r = await c.call(1, "volume.mute", on=True)
        assert r["ok"]
        assert any("still running" in x.message and "volume.mute" in x.message for x in caplog.records)
    finally:
        await client.close()


class HangClient:
    def __init__(self):
        self.disconnected = False

    def _never(self):
        return asyncio.Event().wait()
    status = play = pause = next = previous = lambda self, *a: self._never()

    def disconnect(self):
        self.disconnected = True


@pytest.mark.parametrize("name", ["toggle", "play", "next"])
async def test_mpd_command_times_out(monkeypatch, name):
    monkeypatch.setattr(M, "CALL_TIMEOUT_S", 0.05)
    m = M.MpdService()
    fake = HangClient()
    m._c, m.connected = fake, True
    await asyncio.wait_for(m.command(name), 5.0)
    assert not m.connected and fake.disconnected


async def test_overlapping_volume_steps_end_at_state_value(shell):
    ctrl, client = await make_client()
    cam = ctrl.camilla
    orig = cam.set_main_volume

    async def slow(db):                       # the first write is slower: unserialized it would land last
        first = not getattr(slow, "n", 0)
        slow.n = 1
        await asyncio.sleep(0.15 if first else 0.0)
        await orig(db)
    cam.set_main_volume = slow
    try:
        c = Conn(await client.ws_connect("/ws"))
        await c.ws.send_json({"type": "cmd", "id": 1, "cmd": "volume.step", "args": {"steps": 1}})
        await c.ws.send_json({"type": "cmd", "id": 2, "cmd": "volume.step", "args": {"steps": 1}})
        await c.wait(lambda m: m["type"] == "reply" and m["id"] == 1)
        await c.wait(lambda m: m["type"] == "reply" and m["id"] == 2)
        assert cam.main_db == ctrl.volume.db
    finally:
        await client.close()
