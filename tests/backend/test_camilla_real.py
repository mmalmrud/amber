"""The real CamillaClient against the real CamillaDSP binary, started the way the unit starts it (-w)."""
import asyncio
import os
import shutil
import socket
import subprocess
import time

import pytest
import yaml

from amber.backend.camilla import CamillaClient, MockCamilla

BINARY = os.environ.get("CAMILLADSP_BIN") or "/tmp/camilladsp/camilladsp"
EXE = BINARY if os.path.exists(BINARY) else shutil.which("camilladsp")
pytestmark = pytest.mark.asyncio


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.skipif(not EXE, reason="camilladsp binary not found")
async def test_loads_active_yml_when_camilladsp_has_no_config(tmp_path):
    from amber import camilla_gen, settings
    conf = camilla_gen.render(settings.load_defaults(), "sub_off")
    conf["devices"].update(enable_rate_adjust=False, resampler=None,
                           capture={"type": "RawFile", "channels": 2, "filename": "/dev/zero", "format": "S32LE"})
    active = tmp_path / "active.yml"
    active.write_text(yaml.safe_dump(conf, sort_keys=False))
    statefile = tmp_path / "state.yml"
    statefile.write_text("config_path: ~\nmute: [false, false, false, false, false]\nvolume: [-20.0, 0.0, 0.0, 0.0, 0.0]\n")
    port = free_port()
    # with -w CamillaDSP stays up without a config (without it, it exits)
    proc = subprocess.Popen([EXE, "-w", "-p", str(port), "-a", "127.0.0.1", "-s", str(statefile)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        client = CamillaClient(port=port)
        for _ in range(50):
            if await client.ensure_connected():
                break
            await asyncio.sleep(0.1)
        assert client.connected and proc.poll() is None
        assert await client.state() == "idle"                       # Inactive
        assert await client.ensure_active_config(active) is True
        for _ in range(30):
            if await client.state() == "running":
                break
            await asyncio.sleep(0.1)
        assert client._client.config.file_path() == str(active)
        assert await client.state() == "running"
        assert await client.ensure_active_config(active) is False   # already has one: untouched
        assert str(active) in statefile.read_text() and "-20.0" in statefile.read_text()
    finally:
        proc.terminate()
        proc.wait(5)


async def test_mock_loads_active_config_only_without_one():
    m = MockCamilla()
    assert await m.ensure_active_config("/x/active.yml") is True and m.loaded_path == "/x/active.yml"
    await m.set_config({"devices": {}})
    assert await m.ensure_active_config("/x/active.yml") is False


@pytest.mark.skipif(not EXE, reason="camilladsp binary not found")
async def test_unit_flags_start_muted_and_bad_config_keeps_connection(tmp_path):
    from amber.backend.camilla import AUX1, AUX2
    statefile = tmp_path / "state.yml"
    statefile.write_text("config_path: ~\nmute: [false, false, false, false, false]\nvolume: [-5.0, 0.0, 0.0, 0.0, 0.0]\n")
    port = free_port()
    proc = subprocess.Popen([EXE, "-w", "--mute", "-g=-40.0", "--mute1", "--mute2", "-p", str(port), "-a", "127.0.0.1",
                             "-s", str(statefile)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        client = CamillaClient(port=port)
        for _ in range(50):
            if await client.ensure_connected():
                break
            await asyncio.sleep(0.1)
        vol = client._client.volume
        assert vol.main_volume() == -40.0 and vol.main_mute() is True       # whatever the statefile says
        assert vol.mute(AUX1) is True and vol.mute(AUX2) is True
        assert await client.set_config({"devices": {"samplerate": "nonsense"}}) is False
        assert client.connected and client.config_error                      # rejected, not a lost connection
        assert await client.state() == "idle"
    finally:
        proc.terminate()
        proc.wait(5)
