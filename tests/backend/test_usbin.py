"""USB INPUT: the service with a fake PipeWire and fake processes, and its integration in the controller (exclusion with the other
sources, hot-unplug, room correction, auto-switch)."""
import asyncio
import struct

import pytest
import pytest_asyncio

from amber.backend import usbin as li
from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.hardware import Card
from amber.backend.mpd import MockMpd

pytestmark = pytest.mark.asyncio

CARD = Card(id="usb:08bb:2902@usb1/1-2", card_id="CODEC", index=2, name="USB Audio CODEC", kind="usb", channels=2, capture=True)
PLAYBACK_ONLY = Card(id="alsa:sndrpihifiberry", card_id="sndrpihifiberry", index=0, name="HiFiBerry DAC8x", kind="platform", channels=8)
SRC_NAME = "alsa_input.usb-Burr-Brown_from_TI_USB_Audio_CODEC-00.analog-stereo"
NODES = [{"id": 31, "name": SRC_NAME, "props": {"media.class": "Audio/Source", "alsa.card": "2", "alsa.card_name": "USB Audio CODEC",
                                                "api.alsa.path": "hw:2"}},
         {"id": 32, "name": "amber_loopback", "props": {"media.class": "Audio/Sink"}}]


UMIK_NODE = {"id": 40, "name": "alsa_input.usb-UMIK.analog-stereo", "props": {"media.class": "Audio/Source", "alsa.card": "3", "alsa.card_name": "UMIK-1"}}


def block(amp: int, n: int = 4800) -> bytes:
    """One 100 ms meter window of 48 kHz stereo s16 samples, all at `amp`."""
    return struct.pack("<h", amp) * (n * 2)


class FakeProc:
    def __init__(self, argv):
        self.argv, self.returncode = argv, None
        self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
        self._done = asyncio.Event()
        self.terminated = self.killed = False

    def finish(self, rc=0, err=b""):
        if err:
            self.stderr.feed_data(err)
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self.returncode = rc
        self._done.set()

    def terminate(self):
        self.terminated = True
        self.finish(-15)

    def kill(self):
        self.killed = True
        self.finish(-9)

    async def wait(self):
        await self._done.wait()
        return self.returncode


class Spawner:
    def __init__(self):
        self.procs: list[FakeProc] = []
        self.fail: Exception | None = None

    async def __call__(self, argv, *, stdout=False):
        if self.fail:
            raise self.fail
        p = FakeProc(argv)
        self.procs.append(p)
        return p

    def of(self, prog: str) -> list[FakeProc]:
        return [p for p in self.procs if p.argv[0] == prog]


class FakePw:
    """pw-dump / pw-cli: the loopback's playback stream is `running` (linked) unless `out_state` says otherwise; `src_state` is the card's source."""

    def __init__(self, nodes=NODES, events=None):
        self.nodes_list, self.volumes, self.events = list(nodes), [], events if events is not None else []
        self.out_state, self.src_state = "running", "idle"

    async def nodes(self):
        res = [dict(n, state=self.src_state if n["name"].startswith("alsa_input") else None) for n in self.nodes_list]
        return res + [{"id": 90, "name": li.OUT_NAME, "props": {}, "state": self.out_state}]

    async def set_volume(self, name, linear):
        self.volumes.append((name, round(linear, 4)))
        self.events.append(("trim", round(linear, 4)))
        return True


async def settle(n=6):
    for _ in range(n):
        await asyncio.sleep(0.005)


def make(cards, **kw):
    cfg = {"usb": {"inputs": {}, "auto_threshold_db": -45, "auto_hold_s": 3, "latency_ms": 20}}
    sp, pw, changes = Spawner(), FakePw(), []
    svc = li.UsbIn(lambda: cfg, lambda: cards, lambda: changes.append(1), spawn=sp, pw=pw, find_wait_s=0.001, monitor_retry_s=0.01, **kw)
    return svc, sp, pw, cfg, changes


# ---- pure helpers
async def test_peak_dbfs():
    assert li.peak_dbfs(b"") == li.FLOOR_DB and li.peak_dbfs(block(0)) == li.FLOOR_DB
    assert li.peak_dbfs(block(16384)) == pytest.approx(-6.02, abs=0.01)
    assert li.peak_dbfs(block(-32768)) == pytest.approx(0.0, abs=0.01)


async def test_source_node_matches_card_index_name_or_path():
    assert li.source_node(NODES, CARD)["id"] == 31
    other = Card(id="usb:1:2@x", card_id="OTHER", index=7, name="Other", kind="usb", capture=True)
    assert li.source_node(NODES, other) is None
    by_path = [{"id": 5, "name": "alsa_input.x", "props": {"media.class": "Audio/Source", "api.alsa.path": "hw:CARD=OTHER,DEV=0"}}]
    assert li.source_node(by_path, other)["id"] == 5


async def test_loopback_argv_targets_source_and_amber_sink_without_fallback():
    argv = li.loopback_argv(SRC_NAME, 20)
    assert argv[0] == "pw-loopback" and f"target.object={SRC_NAME}" in " ".join(argv) and f"target.object={li.SINK}" in " ".join(argv)
    assert "node.dont-fallback=true" in " ".join(argv) and argv[argv.index("-l") + 1] == "20"


# ---- the service
async def test_start_runs_loopback_and_meter_then_stop_terminates_both():
    svc, sp, pw, cfg, changes = make([CARD, PLAYBACK_ONLY])
    assert svc.state()["available"] and [c["id"] for c in svc.state()["inputs"]] == [CARD.id]
    await svc.start()
    await settle()
    assert svc.state_name == "running" and svc.state()["name"] == "USB Audio CODEC"
    assert [p.argv[0] for p in sp.procs] == ["pw-loopback", "pw-cat"]
    sp.of("pw-cat")[0].stdout.feed_data(block(16384))
    await settle()
    assert svc.state()["level_db"] == pytest.approx(-6.0, abs=0.1)
    assert pw.volumes == [(li.OUT_NAME, 1.0)]
    await svc.stop()
    assert svc.state_name == "idle" and svc.state()["level_db"] is None
    assert all(p.terminated for p in sp.procs) and all(p.returncode is not None for p in sp.procs)


async def test_trim_is_applied_live_and_added_to_the_level():
    svc, sp, pw, cfg, _ = make([CARD])
    cfg["usb"]["inputs"][CARD.id] = {"trim_db": -6.0}
    await svc.start()
    await settle()
    assert pw.volumes[-1] == (li.OUT_NAME, round(10 ** (-6 / 20), 4))
    cfg["usb"]["inputs"][CARD.id] = {"trim_db": 6.0}
    await svc.inputs_changed()
    assert pw.volumes[-1] == (li.OUT_NAME, round(10 ** (6 / 20), 4))
    sp.of("pw-cat")[0].stdout.feed_data(block(8192))                 # -12 dBFS + 6 dB trim
    await settle()
    assert svc.state()["level_db"] == pytest.approx(-6.0, abs=0.1)
    await svc.stop()


async def test_no_capture_card_refuses_with_a_reason():
    svc, sp, *_ = make([PLAYBACK_ONLY])
    assert svc.state()["available"] is False and svc.state()["device"] is None
    with pytest.raises(li.UsbInError, match="NO USB AUDIO INPUTS"):
        await svc.start()
    assert svc.state_name == "error" and svc.state()["error"] == "NO USB AUDIO INPUTS" and sp.procs == []


async def test_explicit_card_wins_else_the_last_one_else_the_first():
    second = Card(id="usb:1:2@usb1/1-3", card_id="UMIK", index=3, name="UMIK-1", kind="usb", capture=True)
    svc, sp, pw, cfg, _ = make([CARD, second])
    assert svc.pick_card() is CARD
    assert svc.pick_card(second.id) is second and svc.pick_card("usb:gone") is None
    pw.nodes_list = NODES + [UMIK_NODE]
    await svc.start(second.id)
    await svc.stop()
    assert svc.pick_card() is second                        # the input chosen last is the default


async def test_capture_node_never_appears_is_an_inline_error():
    svc, sp, pw, *_ = make([CARD])
    pw.nodes_list = []
    with pytest.raises(li.UsbInError, match="INPUT NOT READY"):
        await svc.start()
    assert svc.state_name == "error" and sp.procs == []


async def test_missing_pw_loopback_binary():
    svc, sp, *_ = make([CARD])
    sp.fail = FileNotFoundError("pw-loopback")
    with pytest.raises(li.UsbInError, match="PW-LOOPBACK MISSING"):
        await svc.start()


async def test_loopback_dying_stops_everything_with_a_reason():
    svc, sp, *_ = make([CARD])
    await svc.start()
    await settle()
    sp.of("pw-loopback")[0].finish(1, b"stream error\n")
    await settle()
    assert svc.state_name == "error" and svc.error == "INPUT STOPPED UNEXPECTEDLY"
    assert sp.of("pw-cat")[0].returncode is not None            # the meter went with it


async def test_unplug_stops_cleanly_with_the_card_name():
    svc, sp, *_ = make([CARD])
    await svc.start()
    await settle()
    await svc.card_removed({"usb:other"})
    assert svc.state_name == "running"
    await svc.card_removed({CARD.id})
    assert svc.state_name == "error" and svc.error == "USB AUDIO CODEC UNPLUGGED"
    assert all(p.returncode is not None for p in sp.procs)


async def test_room_correction_holding_the_card_refuses():
    svc, sp, *_ = make([CARD], rc_busy=lambda c: True)
    with pytest.raises(li.UsbInError, match="ROOM CORRECTION"):
        await svc.start()
    assert sp.procs == []


async def test_auto_switch_needs_threshold_and_hold_and_silence_elsewhere():
    t = [0.0]
    triggered = []

    async def trigger(did):
        triggered.append(did)

    busy = [False]
    cards = [CARD]
    cfg = {"usb": {"inputs": {CARD.id: {"auto_switch": True}}, "auto_threshold_db": -45, "auto_hold_s": 3, "latency_ms": 20}}
    sp = Spawner()
    svc = li.UsbIn(lambda: cfg, lambda: cards, lambda: None, spawn=sp, pw=FakePw(), clock=lambda: t[0], trigger=trigger,
                    playing=lambda: busy[0], source=lambda: "nas", find_wait_s=0.001, monitor_retry_s=0.01)
    svc.sync_monitor()
    await settle(10)
    meter = sp.of("pw-cat")[0]
    async def feed(amp, at):                                    # the clock is read when the window is processed: one window at a time
        t[0] = at
        meter.stdout.feed_data(block(amp))
        await settle()

    for at in (0.0, 1.0):                                       # -50 dBFS: below the threshold, never switches
        await feed(100, at)
    assert triggered == []
    for at in (10.0, 11.0, 12.0):                               # loud for 2 s: not yet 3 s
        await feed(8000, at)
    assert triggered == []
    busy[0] = True                                              # held 3 s but something else is playing: no switch
    await feed(8000, 13.0)
    assert triggered == []
    busy[0] = False
    await feed(8000, 14.5)
    assert triggered == [CARD.id]
    await svc.close()
    cfg["usb"]["auto_switch"] = False
    svc.sync_monitor()


async def test_auto_switch_is_off_by_default():
    svc, sp, *_ = make([CARD], trigger=lambda d: None)
    svc.sync_monitor()
    await settle()
    assert sp.procs == []


# ---- the controller
class RecMpd(MockMpd):
    def __init__(self):
        super().__init__()
        self.sent = []

    async def command(self, action, *a):
        self.sent.append(action)
        return await super().command(action, *a)


class FakeRc:
    def __init__(self, step="idle", dev="CODEC"):
        self.step, self.dev, self.calls = step, dev, []

    def _device(self):
        return {"id": self.dev, "name": "x"} if self.dev else None

    def state(self):
        return {}

    async def command(self, name, a):
        self.calls.append(name)

    async def stop(self):
        pass


@pytest_asyncio.fixture
async def ctrl(env):
    c = Controller(MockCamilla(), RecMpd(), clock=lambda: 1000.0, ramp_s=0, throttle_s=0, dsp_min_interval_s=0, state_delay_s=0.01,
                   version="test")
    c.spawner, c.pw = Spawner(), FakePw()
    c._cards = [CARD]
    c.usb = li.UsbIn(lambda: c.cfg, lambda: c._cards, c._usb_changed, rc_busy=c._rc_has_card, source=lambda: c.now["source"],
                         playing=c.is_playing, trigger=c._usb_auto, spawn=c.spawner, pw=c.pw, find_wait_s=0.001)
    await c.apply_dsp(force=True)
    yield c
    await c.usb.close()
    await c.writer.flush()


async def test_select_usb_plays_and_leaving_stops_it(ctrl):
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    await settle()
    s = ctrl.snapshot()
    assert s["now"]["source"] == "usb" and s["now"]["title"] == "USB · USB AUDIO CODEC" and s["now"]["playing"]
    assert s["usb"]["state"] == "running" and s["usb"]["available"]
    assert [p.argv[0] for p in ctrl.spawner.procs] == ["pw-loopback", "pw-cat"]
    await ctrl.handle_cmd(None, "source.select", {"source": "youtube"})
    assert ctrl.snapshot()["usb"]["state"] == "idle" and all(p.returncode is not None for p in ctrl.spawner.procs)


async def test_selecting_usb_pauses_a_playing_mpd(ctrl):
    ctrl.now = {**ctrl.now, "source": "nas", "playing": True}
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    assert ctrl.mpd.sent == ["pause"]


@pytest.mark.parametrize("other", ["nas", "spotify", "bluetooth", "youtube"])
async def test_every_other_source_stops_usb(ctrl, other):
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    await settle()
    await ctrl._select_source(other)
    assert ctrl.usb.state_name == "idle" and ctrl.now["source"] == other


async def test_no_card_is_refused_without_switching(ctrl):
    ctrl._cards = [PLAYBACK_ONLY]
    with pytest.raises(CommandError, match="NO USB AUDIO INPUTS"):
        await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    assert ctrl.now["source"] is None and ctrl.snapshot()["usb"]["available"] is False          # (a boot starts with no source: nothing was switched)


async def test_start_failure_keeps_the_source_and_shows_the_reason(ctrl):
    ctrl.pw.nodes_list = []
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    s = ctrl.snapshot()
    assert s["now"]["source"] == "usb" and not s["now"]["playing"] and s["usb"]["state"] == "error" and "NOT READY" in s["usb"]["error"]


async def test_hot_unplug_while_playing(ctrl):
    ctrl.notices = []
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    await settle()
    await ctrl.on_devices([], [], [CARD])
    s = ctrl.snapshot()
    assert s["now"]["source"] == "usb" and s["now"]["playing"] is False
    assert s["usb"]["state"] == "error" and s["usb"]["error"] == "USB AUDIO CODEC UNPLUGGED" and s["usb"]["available"] is False
    assert all(p.returncode is not None for p in ctrl.spawner.procs)


async def test_room_correction_cannot_start_while_usb_plays(ctrl):
    ctrl.roomcorr = FakeRc()
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    await settle()
    assert ctrl._rc_blocker() == "A USB INPUT IS PLAYING: SELECT ANOTHER SOURCE FIRST"
    with pytest.raises(CommandError, match="A USB INPUT IS PLAYING"):
        await ctrl.handle_cmd(None, "rc.start", {})
    assert ctrl.roomcorr.calls == []
    await ctrl._select_source("nas")
    assert ctrl._rc_blocker() != "A USB INPUT IS PLAYING: SELECT ANOTHER SOURCE FIRST"
    await ctrl.handle_cmd(None, "rc.start", {})
    assert ctrl.roomcorr.calls == ["start"]


async def test_usb_refuses_while_the_wizard_has_the_card(ctrl):
    ctrl.roomcorr = FakeRc(step="setup", dev="CODEC")
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    assert ctrl.snapshot()["usb"]["error"].startswith("ROOM CORRECTION") and ctrl.spawner.procs == []
    ctrl.roomcorr = FakeRc(step="setup", dev="UMIK")                # the wizard records from another card: fine
    await ctrl._select_source("nas")
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    assert ctrl.snapshot()["usb"]["state"] == "running"


async def test_usb_is_not_resumed_at_boot(env):
    from amber.backend import state as state_store
    c = Controller(MockCamilla(), MockMpd(), clock=lambda: 1000.0)
    c.now = {**c.now, "source": "usb"}
    c.save_state(now=True)
    await asyncio.sleep(0.05)
    assert state_store.load()["source"] == "usb"
    assert Controller(MockCamilla(), MockMpd(), clock=lambda: 1000.0).now["source"] is None        # a boot starts with no source (UX2-38)


async def test_settings_trim_reaches_the_stream(ctrl):
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    await settle()
    r = await ctrl.handle_cmd(None, "usb.set_input", {"device": CARD.id, "trim_db": -3})
    assert r == {"device": CARD.id, "trim_db": -3.0, "auto_switch": False}
    assert ctrl.pw.volumes[-1] == (li.OUT_NAME, round(10 ** (-3 / 20), 4))
    assert ctrl.snapshot()["usb"]["inputs"][0]["trim_db"] == -3.0
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "usb.set_input", {"device": CARD.id, "trim_db": 40})
    with pytest.raises(CommandError, match="NO SUCH USB INPUT"):
        await ctrl.handle_cmd(None, "usb.set_input", {"device": "usb:ffff:ffff@x", "trim_db": 1})


async def test_changing_the_card_while_playing_restarts_on_the_new_one(ctrl):
    second = Card(id="usb:1:2@usb1/1-3", card_id="UMIK", index=3, name="UMIK-1", kind="usb", capture=True)
    ctrl._cards = [CARD, second]
    ctrl.pw.nodes_list = NODES + [UMIK_NODE]
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    await settle()
    await ctrl.handle_cmd(None, "usb.play", {"device": second.id})
    await settle()
    assert ctrl.usb.state()["device"] == second.id and ctrl.usb.state_name == "running"
    assert "target.object=alsa_input.usb-UMIK.analog-stereo" in " ".join(ctrl.spawner.of("pw-loopback")[-1].argv)


async def test_rows_show_playing_available_and_in_use_by_room_correction():
    second = Card(id="usb:1:2@usb1/1-3", card_id="UMIK", index=3, name="UMIK-1", kind="usb", capture=True)
    busy = {second.id}
    svc, sp, pw, cfg, _ = make([CARD, second], rc_busy=lambda c: c.id in busy)
    pw.nodes_list = NODES + [UMIK_NODE]
    rows = lambda: {r["id"]: r["state"] for r in svc.state()["inputs"]}
    assert rows() == {CARD.id: "available", second.id: "busy"}
    with pytest.raises(li.UsbInError, match="ROOM CORRECTION"):
        await svc.start(second.id)
    busy.clear()
    await svc.start(CARD.id)
    assert rows() == {CARD.id: "playing", second.id: "available"}
    await svc.stop()


async def test_the_list_follows_hot_plug_and_an_unknown_id_is_refused():
    cards = [CARD]
    svc, sp, *_ = make(cards)
    assert [r["id"] for r in svc.state()["inputs"]] == [CARD.id]
    cards.clear()
    assert svc.state()["inputs"] == [] and svc.state()["available"] is False
    with pytest.raises(li.UsbInError, match="INPUT NOT AVAILABLE"):
        await svc.start(CARD.id)


async def test_each_input_has_its_own_trim_and_auto_switch(ctrl):
    second = Card(id="usb:1:2@usb1/1-3", card_id="UMIK", index=3, name="UMIK-1", kind="usb", capture=True)
    ctrl._cards = [CARD, second]
    await ctrl.handle_cmd(None, "usb.set_input", {"device": CARD.id, "trim_db": 2.5, "auto_switch": True})
    rows = {r["id"]: r for r in ctrl.snapshot()["usb"]["inputs"]}
    assert rows[CARD.id]["trim_db"] == 2.5 and rows[CARD.id]["auto_switch"] is True
    assert rows[second.id]["trim_db"] == 0.0 and rows[second.id]["auto_switch"] is False
    assert ctrl.cfg["usb"]["inputs"] == {CARD.id: {"trim_db": 2.5, "auto_switch": True}}
    await settle()
    assert len(ctrl.spawner.of("pw-cat")) == 1                      # the monitor of the input with auto-switch on listens
    with pytest.raises(CommandError, match="NO SUCH USB INPUT"):
        await ctrl.handle_cmd(None, "usb.play", {"device": "usb:ffff:ffff@x"})


async def test_room_correction_taking_the_card_ends_the_auto_switch_listening(ctrl):
    ctrl.roomcorr = FakeRc()
    await ctrl.handle_cmd(None, "usb.set_input", {"device": CARD.id, "auto_switch": True})
    await settle()
    cat = ctrl.spawner.of("pw-cat")
    assert len(cat) == 1 and cat[0].returncode is None
    ctrl.roomcorr.step = "setup"                                   # the wizard opens its SETUP meter on that card
    ctrl._rc_changed()
    await settle()
    assert cat[0].returncode is not None and ctrl.usb._monitors == {}
    ctrl.roomcorr.step = "idle"
    ctrl._rc_changed()
    await settle()
    assert len(ctrl.spawner.of("pw-cat")) == 2                     # back to listening afterwards


# ---- ducking around start/stop, the wait for the link
async def test_start_waits_until_the_playback_stream_is_running():
    svc, sp, pw, *_ = make([CARD])
    pw.out_state = "idle"
    svc.find_wait_s = 0.03                                           # 12 tries of 30 ms: long enough to observe the wait
    task = asyncio.ensure_future(svc.start())
    await settle(10)
    assert sp.of("pw-loopback") and not task.done()                  # spawned, but not reported started: no link yet
    pw.out_state = "running"
    await asyncio.wait_for(task, 2)
    assert svc.state_name == "running" and pw.volumes                # the trim was applied before start() returned
    await svc.stop()


async def test_usb_start_and_stop_are_ducked_around_the_stream(ctrl):
    ev = []
    cam = ctrl.camilla
    orig = cam.set_main_mute

    async def mute(on):
        ev.append(("mute", on))
        await orig(on)
    cam.set_main_mute = mute
    ctrl.pw.events = ev
    real_spawn = ctrl.spawner.__call__

    async def spawn(argv, *, stdout=False):
        ev.append(("spawn", argv[0]))
        return await real_spawn(argv, stdout=stdout)
    ctrl.usb.spawn = spawn
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    await settle()
    iu = ev.index(("mute", True))
    il = ev.index(("spawn", "pw-loopback"))
    it = next(i for i, e in enumerate(ev) if e[0] == "trim")
    ie = ev.index(("mute", False))
    assert iu < il < it < ie                                           # mute, then the stream, its link and trim, then back to the user's state
    ev.clear()
    await ctrl.handle_cmd(None, "source.select", {"source": "spotify"})
    assert ev[0] == ("mute", True) and ev[-1] == ("mute", False) and ctrl.usb.state_name == "idle"
    assert all(p.returncode is not None for p in ctrl.spawner.procs)


async def test_the_duck_restores_the_users_mute(ctrl):
    ctrl.volume.muted = True
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    await settle()
    assert ctrl.camilla.main_mute is True                              # muted by the user: the unmute after the duck keeps it muted


# ---- room correction handover
async def test_release_waits_for_the_listener_to_exit_and_the_source_to_idle():
    svc, sp, pw, cfg, _ = make([CARD], trigger=lambda d: None)
    cfg["usb"]["inputs"][CARD.id] = {"auto_switch": True}
    pw.src_state = "running"
    svc.sync_monitor()
    await settle(10)
    cat = sp.of("pw-cat")[0]
    assert cat.returncode is None
    done = []

    async def go():
        await svc.release()
        done.append(1)
    task = asyncio.ensure_future(go())
    await settle(10)
    assert cat.returncode is not None and not done                       # the listener is gone, the source still reads running: still waiting
    assert svc.hold_monitors and svc._monitor_ids() == set()             # and nothing restarts meanwhile
    svc.sync_monitor()
    await settle()
    assert len(sp.of("pw-cat")) == 1
    pw.src_state = "idle"
    await asyncio.wait_for(task, 2)
    assert done and not svc.hold_monitors


async def test_wizard_setup_meter_opens_the_card_only_after_the_listener_released_it(ctrl):
    from amber.backend import roomcorr as rc
    ev = []

    class Audio(rc.FakeAudio):
        async def devices(self):
            return [{"id": "CODEC", "name": "USB Audio CODEC", "card": 2, "mic": False}]

        async def level(self, device, seconds=0.25):
            ev.append("arecord")
            return {"peak_db": -60.0, "rms_db": -70.0}
    ctrl.attach_roomcorr(Audio(), tick_s=0.01, meter_s=0.01)
    ctrl._user.setdefault("room_correction", {})["upload_port"] = 0
    await ctrl.handle_cmd(None, "usb.set_input", {"device": CARD.id, "auto_switch": True})
    ctrl.pw.src_state = "running"
    await settle(10)
    cat = ctrl.spawner.of("pw-cat")[0]
    real_kill = ctrl.usb._kill

    async def kill(proc):
        await real_kill(proc)
        if proc is cat:
            ev.append("listener exited")
            ctrl.pw.src_state = "idle"
    ctrl.usb._kill = kill
    await ctrl.handle_cmd(None, "rc.start", {})
    await settle(10)
    await ctrl.roomcorr.stop()
    assert ev[0] == "listener exited" and "arecord" in ev                 # the first arecord comes after the listener's exit


class Rec:
    """Records the mute calls of a controller's CamillaDSP."""

    def __init__(self, c):
        self.ev = []
        orig = c.camilla.set_main_mute

        async def mute(on):
            self.ev.append(("mute", on))
            await orig(on)
        c.camilla.set_main_mute = mute


async def test_the_duck_ends_with_the_unmute_when_the_start_fails(ctrl):
    rec = Rec(ctrl)
    ctrl.pw.nodes_list = []                                            # the capture node never appears: INPUT NOT READY
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    assert "NOT READY" in ctrl.usb.error
    assert rec.ev[0] == ("mute", True) and rec.ev[-1] == ("mute", False) and ctrl.camilla.main_mute is False


async def test_the_duck_ends_with_the_unmute_when_the_stop_raises(ctrl):
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    await settle()
    rec = Rec(ctrl)

    async def boom(error=None):
        raise RuntimeError("stop failed")
    real_stop, ctrl.usb.stop = ctrl.usb.stop, boom
    with pytest.raises(RuntimeError):
        await ctrl.handle_cmd(None, "source.select", {"source": "spotify"})
    ctrl.usb.stop = real_stop                                          # so the fixture can clean up
    assert rec.ev[0] == ("mute", True) and rec.ev[-1] == ("mute", False) and ctrl.camilla.main_mute is False


async def test_switching_inputs_is_one_duck(ctrl):
    second = Card(id="usb:1:2@usb1/1-3", card_id="UMIK", index=3, name="UMIK-1", kind="usb", capture=True)
    ctrl._cards = [CARD, second]
    ctrl.pw.nodes_list = NODES + [UMIK_NODE]
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    await settle()
    rec = Rec(ctrl)
    await ctrl.handle_cmd(None, "usb.play", {"device": second.id})
    await settle()
    assert rec.ev == [("mute", True), ("mute", False)] and ctrl.usb.card.id == second.id


async def test_no_wait_for_the_link_without_camilladsp(ctrl):
    ctrl.camilla.connected = False
    ctrl.pw.out_state = "idle"                                         # nothing consumes the sink: the stream would never run
    ctrl.usb.find_wait_s = 0.05
    t0 = asyncio.get_event_loop().time()
    await ctrl.handle_cmd(None, "source.select", {"source": "usb"})
    assert ctrl.usb.state_name == "running" and asyncio.get_event_loop().time() - t0 < 0.5
