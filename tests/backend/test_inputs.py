import asyncio

import pytest

from amber.backend.inputs import PushDetector

pytestmark = pytest.mark.asyncio


async def run(hold, long_s=0.05, give_up_s=0.3):
    got = []

    async def emit(name, value):
        got.append(name)

    d = PushDetector(emit, long_s=long_s, give_up_s=give_up_s)
    d.press()
    d.press()                       # duplicate down is ignored
    await asyncio.sleep(hold)
    d.release()
    await asyncio.sleep(0.02)
    return got


async def test_short_press_is_push():
    assert await run(0.01) == ["push"]


async def test_long_press_is_home_once_and_not_push():
    assert await run(0.15) == ["long"]


async def test_very_long_press_is_ignored_beyond_give_up():
    # held past the long threshold: long fired once, release does nothing more
    assert await run(0.4) == ["long"]


async def test_release_without_press_is_ignored():
    got = []

    async def emit(n, v):
        got.append(n)

    PushDetector(emit).release()
    await asyncio.sleep(0.01)
    assert got == []


async def test_stuck_key_released_after_give_up_without_long():
    # long_s larger than give_up_s models "never act beyond ~4 s" for a press that ends late
    assert await run(0.15, long_s=10.0, give_up_s=0.1) == []
