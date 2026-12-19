"""Pairing with a passkey (numeric comparison): the panel shows the 6 digits, CONFIRM / REJECT answers, timeout or cancel refuse."""
import asyncio

import pytest

from amber.backend.bluetooth import ADAPTER, AGENT_CAPABILITY, AgentRejected
from amber.backend.controller import CommandError

from test_bluetooth import HCI, PHONE, PHONE2, A2DP_SINK, device, settle, started, stopped
from test_bluetooth_controller import ctrl, drain  # noqa: F401  (fixtures)

pytestmark = pytest.mark.asyncio

NEW = {HCI: {ADAPTER: {"Powered": False, "Alias": "x"}}, PHONE: device("AA:BB:CC:DD:EE:01", "New Phone", paired=False, trusted=False)}


async def start_prompt(svc, dev=PHONE, passkey=42):
    t = asyncio.ensure_future(svc.agent_request_confirmation(dev, passkey))
    await settle()
    return t


async def test_agent_registers_with_display_yes_no():
    svc, bus, _ = await started()
    reg = [c for c in bus.calls if c[2] == "RegisterAgent"][0]
    assert reg[3] == ("/amber/agent", "DisplayYesNo") and AGENT_CAPABILITY == "DisplayYesNo"
    await stopped(svc)


async def test_prompt_shows_passkey_and_confirm_accepts():
    svc, bus, changes = await started(NEW)
    await svc.pair_start(60)
    t = await start_prompt(svc)
    c = svc.snapshot()["confirm"]
    assert c["passkey"] == "000042" and c["addr"] == "AA:BB:CC:DD:EE:01" and c["name"] == "New Phone" and c["until"] > 1000
    assert "fut" not in c and "device" not in c
    assert svc.pair_confirm(True)
    await t                                              # returns None: BlueZ sees success
    assert svc.snapshot()["confirm"] is None
    assert not svc.pair_confirm(True)                    # nothing left to answer
    await stopped(svc)


async def test_reject_refuses():
    svc, bus, _ = await started(NEW)
    await svc.pair_start(60)
    t = await start_prompt(svc)
    assert svc.pair_confirm(False)
    with pytest.raises(AgentRejected):
        await t
    assert svc.snapshot()["confirm"] is None
    await stopped(svc)


async def test_timeout_refuses_and_clears():
    svc, bus, _ = await started(NEW)
    svc.confirm_timeout_s = 0.05
    await svc.pair_start(60)
    t = await start_prompt(svc)
    assert svc.snapshot()["confirm"] is not None
    with pytest.raises(AgentRejected):
        await t
    assert svc.snapshot()["confirm"] is None
    await stopped(svc)


async def test_phone_cancel_clears_prompt():
    svc, bus, _ = await started(NEW)
    await svc.pair_start(60)
    t = await start_prompt(svc)
    await svc.agent_cancel()                             # BlueZ: the phone gave up
    with pytest.raises(AgentRejected):
        await t
    assert svc.snapshot()["confirm"] is None
    await stopped(svc)


async def test_closing_the_window_clears_prompt():
    svc, bus, _ = await started(NEW)
    await svc.pair_start(60)
    t = await start_prompt(svc)
    await svc.pair_cancel()
    with pytest.raises(AgentRejected):
        await t
    assert svc.snapshot()["confirm"] is None
    await stopped(svc)


async def test_no_prompt_when_window_closed():
    svc, bus, _ = await started(NEW)
    with pytest.raises(AgentRejected):
        await svc.agent_request_confirmation(PHONE, 1)
    assert svc.snapshot()["confirm"] is None
    await stopped(svc)


async def test_second_request_replaces_first():
    svc, bus, _ = await started({**NEW, PHONE2: device("AA:BB:CC:DD:EE:02", "Other", paired=False, trusted=False)})
    await svc.pair_start(60)
    t1 = await start_prompt(svc, PHONE, 1)
    t2 = await start_prompt(svc, PHONE2, 2)
    with pytest.raises(AgentRejected):
        await t1
    assert svc.snapshot()["confirm"]["passkey"] == "000002"
    svc.pair_confirm(True)
    await t2
    await stopped(svc)


async def test_paired_device_reconnect_needs_no_prompt():
    """A reconnect of a trusted, paired phone only goes through AuthorizeService: no prompt, window closed."""
    svc, bus, _ = await started({PHONE: device("AA:BB:CC:DD:EE:01", "Phone", paired=True, trusted=True)})
    await svc.agent_authorize_service(PHONE, A2DP_SINK)
    assert svc.snapshot()["confirm"] is None
    await stopped(svc)


# ---- controller: state, command, wake

async def test_controller_state_command_and_wake(ctrl):
    c = ctrl
    assert c.snapshot()["bluetooth"]["confirm"] is None
    await c.handle_cmd(None, "bt.pair_start", {})
    c.idle.power = "off"
    c.bt.simulate_pair(confirm=True)
    await drain(c)
    s = c.snapshot()
    assert s["bluetooth"]["confirm"]["passkey"] == "123456" and s["bluetooth"]["confirm"]["name"] == "Mock Visitor"
    assert c.idle.power == "on"                          # woken from blank
    with pytest.raises(CommandError):
        await c.handle_cmd(None, "bt.pair_confirm", {"accept": "yes"})
    await c.handle_cmd(None, "bt.pair_confirm", {"accept": True})
    await drain(c)
    s = c.snapshot()["bluetooth"]
    assert s["confirm"] is None and any(d["addr"] == "DD:EE:FF:33:44:55" for d in s["devices"])
    with pytest.raises(CommandError):
        await c.handle_cmd(None, "bt.pair_confirm", {"accept": True})    # nothing pending any more


async def test_controller_reject(ctrl):
    c = ctrl
    await c.handle_cmd(None, "bt.pair_start", {})
    c.bt.simulate_pair(confirm=True)
    await drain(c)
    await c.handle_cmd(None, "bt.pair_confirm", {"accept": False})
    await drain(c)
    b = c.snapshot()["bluetooth"]
    assert b["confirm"] is None and not any(d["addr"] == "DD:EE:FF:33:44:55" for d in b["devices"])
