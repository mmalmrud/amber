import asyncio
import json

import pytest

from amber import paths
from amber.backend import state

pytestmark = pytest.mark.asyncio


async def test_load_defaults_and_corrupt(env):
    assert state.load()["source"] == "nas"
    paths.STATE.parent.mkdir(parents=True)
    paths.STATE.write_text("{not json")
    assert state.load()["standby"] is False


async def test_debounced_write_latest_wins(env):
    w = state.StateWriter(delay=0.05)
    for i in range(5):
        w.request({"speakers_db": -40 + i})
    assert not paths.STATE.exists()
    await asyncio.sleep(0.2)
    assert json.loads(paths.STATE.read_text())["speakers_db"] == -36
    assert state.load()["speakers_db"] == -36


async def test_flush_writes_immediately(env):
    w = state.StateWriter(delay=60)
    await w.flush({"standby": True})
    assert state.load()["standby"] is True
