"""Boot robustness: sway socket discovery, display retry backoff, shell.ready reveal, POST /api/log (the shell's boot watchdog)."""
import asyncio
import json
import logging
import os

import pytest
from aiohttp.test_utils import TestClient, TestServer

from amber import settings
from amber.backend import wm
from amber.backend.app import create_app
from amber.backend.camilla import MockCamilla
from amber.backend.controller import Controller
from amber.backend.mpd import MockMpd


def test_find_sway_socket_takes_the_newest_by_mtime(tmp_path):
    old, new = tmp_path / "sway-ipc.1000.99999.sock", tmp_path / "sway-ipc.1000.100.sock"      # the newer file has the lower pid
    for p, t in ((old, 1000), (new, 2000)):
        p.write_text("")
        os.utime(p, (t, t))
    (tmp_path / "wayland-1").write_text("")
    (tmp_path / "wayland-1.lock").write_text("")
    assert wm.find_sway_socket(run_dir=tmp_path) == (str(new), "wayland-1")


def test_find_sway_socket_none_before_sway_starts(tmp_path):
    assert wm.find_sway_socket(run_dir=tmp_path) == (None, None)


@pytest.mark.asyncio
async def test_sway_env_uses_the_discovered_socket_and_msg_does_not_spawn_without_one(tmp_path, monkeypatch):
    monkeypatch.setenv("SWAYSOCK", "/stale/sway.sock")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    sway = wm.Sway(lambda: {})
    spawned = []

    async def boom(*a, **k):
        spawned.append(a)
        raise AssertionError("must not spawn")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", boom)
    with pytest.raises(wm.SwayUnavailable):                           # no socket yet: fail fast, no swaymsg process
        await sway.msg("output", "*", "power", "on")
    assert spawned == []
    sock = tmp_path / "sway-ipc.1000.5.sock"
    sock.write_text("")
    assert sway._env()["SWAYSOCK"] == str(sock)                       # found later, stale inherited value replaced


def make():
    c = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t")
    c._display_on = None
    return c


@pytest.mark.asyncio
async def test_display_backoff_and_single_log_line(env, caplog):
    c = make()
    now = {"t": 0.0}
    c.clock = lambda: now["t"]
    calls = []

    async def down(on):
        calls.append(now["t"])
        raise wm.SwayUnavailable("sway is not running")
    c.desktop.display = down
    caplog.set_level(logging.INFO, logger="amber.controller")
    for _ in range(80):                                               # 80 s of one-second ticks
        await c._apply_display()
        now["t"] += 1.0
    assert calls == [0.0, 1.0, 3.0, 7.0, 15.0, 31.0, 61.0]            # gaps 1, 2, 4, 8, 16, then capped at 30 s
    assert sum("desktop display" in r.message for r in caplog.records) == 1
    now["t"] += 100

    async def up(on):
        return True
    c.desktop.display = up
    await c._apply_display()
    assert c._display_on is True and c._display_fails == 0
    assert any("ok again" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_activity_retries_the_display_at_once(env):
    c = make()
    now = {"t": 0.0}
    c.clock = lambda: now["t"]
    state = {"up": False}
    calls = []

    async def flaky(on):
        calls.append(on)
        if not state["up"]:
            raise RuntimeError("no sway")
        return True
    c.desktop.display = flaky
    await c._apply_display()
    await c._apply_display()
    assert len(calls) == 1                                            # backoff
    state["up"] = True
    await c.activity()                                                # a touch does not wait for the backoff
    assert len(calls) == 2 and c._display_on is True


@pytest.mark.asyncio
async def test_shell_ready_reveals_the_window(env):
    c = make()
    await c.handle_cmd(None, "shell.ready", {})
    assert ("reveal_shell",) in c.desktop.calls


@pytest.mark.asyncio
async def test_reveal_shell_runs_swaymsg_opacity(monkeypatch):
    d = wm.Desktop(settings.effective)
    sent = []

    async def fake(self, *args, timeout=5.0):
        sent.append(args)
        return reply["v"]
    reply = {"v": '[{"success": true}]'}
    monkeypatch.setattr(wm.Sway, "msg", fake)
    assert await d.reveal_shell()
    assert sent == [('[app_id="^chrome-127\\.0\\.0\\.1__-"] opacity 1',)]
    reply["v"] = '[{"success": false, "error": "No matching node."}]'
    assert not await d.reveal_shell()


@pytest.mark.asyncio
async def test_api_log_writes_a_journal_line_and_is_limited(env, caplog):
    ctrl = make()
    client = TestClient(TestServer(create_app(ctrl, mock=True)))
    await client.start_server()
    caplog.set_level(logging.WARNING, logger="amber.app")
    try:
        r = await client.post("/api/log", data=json.dumps({"kind": "boot", "why": "load-error", "detail": "http://x/js/main.js\nline2", "attempt": 2}))
        assert r.status == 204
        msg = [x.message for x in caplog.records if x.name == "amber.app"][-1]
        assert msg.startswith("shell boot:") and "why='load-error'" in msg and "main.js line2" in msg and "\n" not in msg
        assert (await client.post("/api/log", data="not json")).status == 204
        assert (await client.post("/api/log", data=json.dumps({"kind": "x"}), headers={"Origin": "http://evil.example"})).status == 403
        codes = [(await client.post("/api/log", data="{}")).status for _ in range(40)]
        assert 429 in codes and codes.count(204) < 40
    finally:
        await client.close()
