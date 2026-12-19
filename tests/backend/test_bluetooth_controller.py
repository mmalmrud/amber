"""Controller integration of the Bluetooth source (MockBluetooth): auto source, last started wins, transport, commands."""
import asyncio

import pytest
import pytest_asyncio

from amber.backend.bluetooth import MockBluetooth
from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd
from amber.backend.spotify import empty_spotify_now

pytestmark = pytest.mark.asyncio
ADDR = "AA:BB:CC:00:11:22"


class FakeSpotify:
    def __init__(self):
        self.connected, self.logged_in = True, True
        self.cmds, self.now = [], {}
        self.on_now = self.on_volume = None

    async def send(self, command, **args):
        self.cmds.append((command, args))
        return True


class RecMpd(MockMpd):
    def __init__(self):
        super().__init__()
        self.sent = []

    async def command(self, action, *a):
        self.sent.append(action)
        return await super().command(action, *a)


class RecBt(MockBluetooth):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.calls = []

    async def pause(self):
        self.calls.append("pause")
        return await super().pause()

    async def play(self):
        self.calls.append("play")
        return await super().play()


async def drain(c):
    for _ in range(5):
        await asyncio.sleep(0.01)
        if c._bg:
            await asyncio.gather(*list(c._bg), return_exceptions=True)


@pytest_asyncio.fixture
async def ctrl(env):
    sp = FakeSpotify()
    c = Controller(MockCamilla(), RecMpd(), clock=lambda: 1000.0, ramp_s=0, throttle_s=0, dsp_min_interval_s=0,
                   state_delay_s=0.01, version="test", spotify=sp)
    c.sp = sp
    c.bluetooth = c.bt = RecBt(c.on_bluetooth_change, lambda: c.cfg)
    c.bt_pause_check_s = 0.05
    await c.apply_dsp(force=True)
    yield c
    await c.writer.flush()


async def phone_plays(c):
    await c.bt.connect(ADDR)
    await c.bt.play()
    await drain(c)


async def test_snapshot_has_bluetooth_section(ctrl):
    b = ctrl.snapshot()["bluetooth"]
    assert set(b) == {"available", "pairing", "confirm", "devices", "connected", "playing"} and b["available"] is True
    assert b["pairing"] == {"active": False, "until": None} and b["devices"][0]["addr"] == ADDR
    assert ctrl.snapshot()["services"]["bluetooth"] is True


async def test_snapshot_without_bluetooth(env):
    c = Controller(MockCamilla(), MockMpd(), clock=lambda: 1000.0)
    b = c.snapshot()["bluetooth"]
    assert b["available"] is False and b["devices"] == [] and c.snapshot()["services"]["bluetooth"] is False
    with pytest.raises(CommandError):
        await c.handle_cmd(None, "bt.pair_start", {})


async def test_phone_playing_takes_over_and_fills_now(ctrl):
    ctrl.now = {**ctrl.now, "source": "nas", "playing": True}
    ctrl.idle.power = "off"
    await phone_plays(ctrl)
    n = ctrl.snapshot()["now"]
    assert n["source"] == "bluetooth" and n["playing"] and n["title"] == "Mock Stream" and n["cover_url"] is None
    assert n["device"] == "Mock Phone"
    assert ctrl.mpd.sent == ["pause"] and ctrl.idle.power == "on"


async def test_phone_playing_pauses_spotify(ctrl):
    ctrl.now = {**empty_spotify_now(), "playing": True}
    await phone_plays(ctrl)
    assert ctrl.now["source"] == "bluetooth" and ("pause", {}) in ctrl.sp.cmds


async def test_auto_source_off_never_preempts(ctrl):
    await ctrl.handle_cmd(None, "settings.set", {"key": "bluetooth.auto_source", "value": False})
    ctrl.now = {**ctrl.now, "source": "nas"}
    await phone_plays(ctrl)
    assert ctrl.now["source"] == "nas" and ctrl.snapshot()["bluetooth"]["playing"] is True


async def test_spotify_start_pauses_phone_and_selects_spotify(ctrl):
    await phone_plays(ctrl)
    assert ctrl.now["source"] == "bluetooth"
    await ctrl.sp.on_now({**empty_spotify_now(), "title": "T", "playing": True})
    assert ctrl.now["source"] == "spotify" and ctrl.bt.calls == ["play", "pause"]
    assert ctrl.bt.snapshot()["connected"] is True                  # paused, not disconnected
    assert ctrl.bt.snapshot()["playing"] is False


async def test_still_playing_after_pause_notifies(ctrl):
    ctrl.client = type("C", (), {"ws": type("W", (), {"sent": [], "send_str": None})()})()
    msgs = []

    async def send_all(m):
        msgs.append(m)
    ctrl._send_all = send_all

    async def no_pause():
        ctrl.bt.calls.append("pause")
        return True
    await phone_plays(ctrl)
    ctrl.bt.pause = no_pause                                       # a phone that ignores AVRCP pause
    await ctrl.handle_cmd(None, "source.select", {"source": "nas"})
    await asyncio.sleep(0.15)
    await drain(ctrl)
    assert any(m.get("name") == "notice" and "PHONE STILL PLAYING" in m["data"]["text"] for m in msgs)


async def test_mpd_start_while_bluetooth_pauses_phone(ctrl):
    await phone_plays(ctrl)
    from amber.backend.mpd import empty_now
    await ctrl._on_mpd({**empty_now("nas"), "title": "x", "playing": True, "position": 1, "updated_at": 5})
    assert ctrl.now["source"] == "nas" and ctrl.bt.calls[-1] == "pause"


async def test_leaving_bluetooth_clears_its_metadata(ctrl):
    await phone_plays(ctrl)
    await ctrl.handle_cmd(None, "source.select", {"source": "nas"})
    assert ctrl.now["source"] == "nas" and ctrl.now["title"] == "" and "device" not in ctrl.now


async def test_transport_routes_to_avrcp_and_seek_is_refused(ctrl):
    await ctrl.bt.connect(ADDR)
    await ctrl.handle_cmd(None, "source.select", {"source": "bluetooth"})
    await ctrl.handle_cmd(None, "transport.toggle", {})
    await drain(ctrl)
    assert ctrl.bt.calls == ["play"] and ctrl.now["playing"] is True
    await ctrl.handle_cmd(None, "transport.toggle", {})
    await drain(ctrl)
    assert ctrl.bt.calls == ["play", "pause"] and ctrl.now["playing"] is False
    await ctrl.handle_cmd(None, "transport.next", {})
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "transport.seek", {"position": 3})


async def test_connected_without_player_shows_device(ctrl):
    await ctrl.bt.connect(ADDR)
    await ctrl.handle_cmd(None, "source.select", {"source": "bluetooth"})
    assert ctrl.now["device"] == "Mock Phone"
    await ctrl.bt.disconnect(ADDR)
    await drain(ctrl)
    assert ctrl.now["device"] is None and ctrl.now["source"] == "bluetooth"


async def test_pair_commands(ctrl):
    r = await ctrl.handle_cmd(None, "bt.pair_start", {"seconds": 20})
    assert r["until"] and ctrl.snapshot()["bluetooth"]["pairing"]["active"] is True
    assert ctrl.snapshot()["bluetooth"]["pairing"]["until"] == r["until"]
    await ctrl.handle_cmd(None, "bt.pair_cancel", {})
    assert ctrl.snapshot()["bluetooth"]["pairing"] == {"active": False, "until": None}
    for bad in (1, 99999, "x", True):
        with pytest.raises(CommandError):
            await ctrl.handle_cmd(None, "bt.pair_start", {"seconds": bad})


async def test_device_commands(ctrl):
    await ctrl.handle_cmd(None, "bt.connect", {"addr": ADDR.lower()})
    assert ctrl.snapshot()["bluetooth"]["connected"] is True
    await ctrl.handle_cmd(None, "bt.disconnect", {"addr": ADDR})
    assert ctrl.snapshot()["bluetooth"]["connected"] is False
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "bt.connect", {"addr": "11:22:33:44:55:66"})
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "bt.forget", {"addr": "nonsense"})
    await ctrl.handle_cmd(None, "bt.forget", {"addr": ADDR})
    assert ctrl.snapshot()["bluetooth"]["devices"] == []


async def test_device_name_setting_is_live(ctrl):
    calls = []

    async def apply():
        calls.append(1)
    ctrl.bt.apply_settings = apply
    assert await ctrl.handle_cmd(None, "settings.set", {"key": "bluetooth.device_name", "value": "Den"}) == "live"
    assert calls == [1]


# ---------------------------------------------------------------- volume and play/pause sync

@pytest.fixture
def fast_vol(monkeypatch):
    from amber.backend import controller
    monkeypatch.setattr(controller, "BT_VOL_DEBOUNCE_S", 0.01)


async def settle_vol(c):
    for _ in range(4):
        await asyncio.sleep(0.03)
        await drain(c)


async def bt_source(c):
    await c.bt.connect(ADDR)
    await c.handle_cmd(None, "source.select", {"source": "bluetooth"})
    await settle_vol(c)


async def test_amber_volume_moves_the_phone_slider_debounced_and_not_back(ctrl, fast_vol):
    await bt_source(ctrl)
    assert ctrl.bt.volume_writes, "a phone with absolute volume gets Amber's volume when it appears"
    ctrl.bt.volume_writes.clear()
    for i in range(1, 6):                                       # an encoder burst
        await ctrl.set_volume(-40 + i)
    await settle_vol(ctrl)
    db = ctrl.volume.db
    assert ctrl.bt.volume_writes == [ctrl._bt_v127(db)]         # one write, the latest value
    assert ctrl.volume.db == db


async def test_phone_slider_moves_amber_volume_and_is_not_pushed_back(ctrl, fast_vol):
    await bt_source(ctrl)
    ctrl.bt.volume_writes.clear()
    ctrl.bt.simulate_phone_volume(80)
    await settle_vol(ctrl)
    exp = round(__import__("amber.backend.controller", fromlist=["x"]).percent_to_db(
        80 * 100 / 127, ctrl.volume.min_db(), ctrl.volume.max_db()) * 2) / 2
    assert ctrl.volume.db == exp
    assert ctrl.bt.volume_writes == []                          # no echo to the phone
    ctrl.bt.simulate_phone_volume(81)                           # a second phone move still works
    await settle_vol(ctrl)
    assert ctrl.volume.db > exp and ctrl.bt.volume_writes == []


async def test_phone_echo_of_our_push_within_a_step_is_ignored(ctrl, fast_vol):
    await bt_source(ctrl)
    await ctrl.set_volume(-30)
    await settle_vol(ctrl)
    pushed = ctrl.bt.volume_writes[-1]
    ctrl.bt.simulate_phone_volume(pushed - 2)                   # the phone quantised our value (Android: 15 steps)
    await settle_vol(ctrl)
    assert ctrl.volume.db == -30
    assert len(ctrl.bt.volume_writes) >= 1 and ctrl.bt.volume_writes[-1] == pushed
    ctrl.clock = lambda: 1010.0                                 # later the same move is a real user action
    ctrl.bt.simulate_phone_volume(pushed - 2)
    await settle_vol(ctrl)
    assert ctrl.volume.db < -30


async def test_phone_volume_is_ignored_unless_bluetooth_is_the_source(ctrl, fast_vol):
    await ctrl.bt.connect(ADDR)
    await ctrl.handle_cmd(None, "source.select", {"source": "nas"})
    await settle_vol(ctrl)
    before = ctrl.volume.db
    ctrl.bt.simulate_phone_volume(10)
    await settle_vol(ctrl)
    assert ctrl.volume.db == before


async def test_phone_beyond_the_output_cap_gets_its_slider_put_back(ctrl, fast_vol):
    await bt_source(ctrl)
    ctrl.volume.on_headphones(True)                             # headphones: a jump rises at most 6 dB
    start = ctrl.volume.db
    ctrl.bt.volume_writes.clear()
    ctrl.bt.simulate_phone_volume(127)
    await settle_vol(ctrl)
    assert ctrl.volume.db == start + 6.0
    assert ctrl.bt.volume_writes and ctrl.bt.volume_writes[-1] == ctrl._bt_v127(ctrl.volume.db)


async def test_phone_not_connected_nothing_is_written(ctrl, fast_vol):
    await ctrl.set_volume(-33)
    await settle_vol(ctrl)
    assert ctrl.bt.volume_writes == []


async def test_volume_mapping_roundtrip():
    from amber.backend.controller import db_to_percent, percent_to_db
    for pct in (0, 10, 50, 100):
        assert db_to_percent(percent_to_db(pct, -80, -6), -80, -6) == pytest.approx(pct)


async def test_player_status_wins_over_a_lingering_active_transport(ctrl):
    await bt_source(ctrl)
    snap = ctrl.bt.snapshot()
    paused = {**snap, "playing": True, "player": {**(snap["player"] or {}), "status": "paused", "title": "T", "artist": None,
                                                  "album": None, "duration_s": None, "position_s": 3.0, "updated_at": 1000.0}}
    ctrl.bt.snapshot = lambda: paused
    assert ctrl._bt_now()["playing"] is False                   # AVRCP said paused: the transport stays active a while
    paused["player"]["status"] = "stopped"
    assert ctrl._bt_now()["playing"] is True                    # not definite: the transport decides
    paused["player"] = None
    assert ctrl._bt_now()["playing"] is True


async def test_quantised_phone_echo_never_moves_amber_volume(ctrl, fast_vol):
    """A 15-step phone rounds every push to its grid (8.5/127 per step) and reports it back."""
    await bt_source(ctrl)
    grid = lambda v: round(v / 127 * 15) * 127 / 15
    for db in (-40.0, -39.0, -38.0, -37.0, -36.0, -35.0):
        await ctrl.set_volume(db)
        await settle_vol(ctrl)
        ctrl.bt.simulate_phone_volume(round(grid(ctrl.bt.volume_writes[-1])))     # the phone's echo
        await settle_vol(ctrl)
        assert ctrl.volume.db == db


async def test_absolute_volume_setting_off_disables_both_ways(ctrl, fast_vol):
    ctrl.cfg.setdefault("bluetooth", {})["absolute_volume"] = False
    await bt_source(ctrl)
    ctrl.bt.volume_writes.clear()
    await ctrl.set_volume(-33)
    ctrl.bt.simulate_phone_volume(120)
    await settle_vol(ctrl)
    assert ctrl.bt.volume_writes == [] and ctrl.volume.db == -33
