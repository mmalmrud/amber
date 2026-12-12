"""YouTube source: yt-dlp search (fake JSON output), mpv control over a fake IPC socket, the queue, controller integration."""
import asyncio
import json

import pytest
import pytest_asyncio

from amber.backend import youtube as yt
from amber.backend.browse import BrowseError
from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd
from amber.backend.queue import QueueError
from amber.backend.wm import MockDesktop

pytestmark = pytest.mark.asyncio
A, B, C = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"


def entry(vid, title="T", ch="CH", dur=120.0):
    return {"id": vid, "title": title, "channel": ch, "duration": dur, "url": f"https://www.youtube.com/watch?v={vid}"}


def ytdlp_out(*ids):
    return json.dumps({"entries": [entry(v, f"title {v[0]}") for v in ids] + [{"id": "UC1234", "title": "a channel"}]})


class FakeProc:
    returncode = None

    def kill(self):
        self.returncode = -9

    async def wait(self):
        return self.returncode


class FakeMpv:
    """Just enough of mpv's JSON IPC: playlist, pause, time-pos, observed properties."""

    def __init__(self, path):
        self.path, self.cmds, self.playlist, self.pause, self.pos = path, [], [], False, 0.0
        self.observed, self.writers, self.server, self.proc = set(), [], None, FakeProc()
        self.mouse = (0, 0)

    async def start(self):
        self.server = await asyncio.start_unix_server(self._client, self.path)

    async def _client(self, r, w):
        self.writers.append(w)
        while line := await r.readline():
            msg = json.loads(line)
            cmd = msg["command"]
            self.cmds.append(cmd)
            try:
                data, err = await self.handle(cmd), "success"
            except RuntimeError as e:                      # a command mpv refuses
                data, err = None, str(e)
            w.write(json.dumps({"request_id": msg["request_id"], "error": err, "data": data}).encode() + b"\n")
            await w.drain()
            if cmd[0] == "quit":
                w.close()

    def emit(self, name, data):
        for w in self.writers:
            w.write(json.dumps({"event": "property-change", "name": name, "data": data}).encode() + b"\n")

    def message(self, *args):
        for w in self.writers:
            w.write(json.dumps({"event": "client-message", "args": list(args)}).encode() + b"\n")

    def cur(self):
        return next((i for i, e in enumerate(self.playlist) if e.get("current")), -1)

    def _set_cur(self, i):
        for k, e in enumerate(self.playlist):
            e.pop("current", None)
            if k == i:
                e["current"] = True
        self.emit("path", self.playlist[i]["filename"] if 0 <= i < len(self.playlist) else None)
        self.emit("playlist-pos", i)
        self.emit("playlist-count", len(self.playlist))

    async def handle(self, cmd):
        n = cmd[0]
        if n == "observe_property":
            self.observed.add(cmd[2])
        elif n == "loadfile":
            url, flag = cmd[1], cmd[2]
            e = {"filename": url, "id": len(self.cmds)}
            if flag == "replace":
                self.playlist = [e]
                self._set_cur(0)
            elif flag == "append":
                self.playlist.append(e)
            elif flag == "insert-next":
                self.playlist.insert(self.cur() + 1, e)
            self.emit("playlist-count", len(self.playlist))
        elif n == "set_property":
            if cmd[1] == "pause":
                self.pause = cmd[2]
                self.emit("pause", cmd[2])
        elif n == "get_property":
            if cmd[1] == "mouse-pos":
                return {"x": self.mouse[0], "y": self.mouse[1], "hover": True}
            if cmd[1] == "osd-dimensions":
                return {"w": 960, "h": 544}
            return self.playlist if cmd[1] == "playlist" else self.pos
        elif n == "playlist-next":
            self._set_cur(min(self.cur() + 1, len(self.playlist) - 1))
        elif n == "playlist-prev":
            self._set_cur(max(self.cur() - 1, 0))
        elif n == "playlist-play-index":
            self._set_cur(cmd[1])
            for w in self.writers:
                w.write(json.dumps({"event": "file-loaded"}).encode() + b"\n")
        elif n == "playlist-remove":
            del self.playlist[cmd[1]]
        elif n == "playlist-move":
            e = self.playlist.pop(cmd[1])
            self.playlist.insert(cmd[2] - (1 if cmd[2] > cmd[1] else 0), e)
        elif n == "playlist-clear":
            self.playlist = [e for e in self.playlist if e.get("current")]
        elif n == "seek":
            self.pos = cmd[1]
        elif n == "quit":
            self.proc.returncode = 0
            for w in self.writers:
                w.close()
        return None


@pytest_asyncio.fixture
async def rig(tmp_path):
    sock = str(tmp_path / "mpv.sock")
    fake = FakeMpv(sock)
    spawned, runs = [], []

    async def spawn(*args, **kw):                        # "starting mpv" = its socket appears (the service removes a stale one first)
        spawned.append((args, kw))
        if fake.server is not None:
            fake.server.close()
        fake.proc, fake.writers, fake.playlist = FakeProc(), [], []
        await fake.start()
        return fake.proc

    async def run(*args, timeout=0):
        runs.append(args)
        q = args[-1]
        n = int(q.split("ytsearch")[1].split(":")[0])
        ids = ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"] + [f"id{i:09d}" for i in range(n)]
        return 0, ytdlp_out(*ids[:n]), ""

    cfg = {"youtube": {"default_mode": "video", "max_height": 720}}
    desktop = MockDesktop()
    changes = []
    svc = yt.YoutubeService(lambda: cfg, on_change=lambda: changes.append(1), desktop=desktop, ytdlp="/v/yt-dlp", mpv="/usr/bin/mpv",
                            sock=sock, run=run, spawn=spawn)
    svc.watch_s = 3600                                  # the stall check is driven by hand with a fake clock
    svc.cfg_dict, svc.spawned, svc.runs, svc.fake, svc.desktop_, svc.changes = cfg, spawned, runs, fake, desktop, changes
    yield svc
    await svc.close()
    if fake.server is not None:
        fake.server.close()


async def settle():
    for _ in range(5):
        await asyncio.sleep(0.01)


async def until(cond, timeout=3.0):
    """Wait for a condition instead of a fixed time (the event loop is shared with the fake mpv, so timings vary under load)."""
    end = asyncio.get_running_loop().time() + timeout
    while not cond():
        assert asyncio.get_running_loop().time() < end, "condition not reached"
        await asyncio.sleep(0.005)


# ---------------------------------------------------------------- pure helpers
async def test_parse_search_keeps_videos_only():
    items = yt.parse_search(ytdlp_out(A, B))
    assert [i["uri"] for i in items] == [f"youtube:video:{A}", f"youtube:video:{B}"]
    assert items[0]["name"] == "title a" and items[0]["subtitle"] == "CH" and items[0]["duration_ms"] == 120000
    assert items[0]["image"] == f"https://i.ytimg.com/vi/{A}/mqdefault.jpg" and items[0]["playable"] and not items[0]["browsable"]
    with pytest.raises(yt.YoutubeError):
        yt.parse_search("not json")


async def test_format_caps_height_and_prefers_vp9_av1():
    f = yt.format_for(540, False)
    assert "height<=?540" in f and "vp0?9|av01" in f and f.endswith("/best")
    assert yt.format_for(540, True) == "bestaudio/best"


async def test_mpv_args_use_the_amber_sink_and_pinned_volume():
    a = yt.mpv_args("/usr/bin/mpv", "/run/s", "/v/yt-dlp", 480)
    assert "--audio-device=pipewire/amber_loopback" in a and "--volume=100" in a and "--input-ipc-server=/run/s" in a
    assert any("height<=?480" in x for x in a) and "--script-opts=ytdl_hook-ytdl_path=/v/yt-dlp" in a


async def test_video_id_validation():
    assert yt.video_id(f"youtube:video:{A}") == A
    for bad in ("youtube:video:short", "spotify:track:x", None, "youtube:video:aaaaaaaaaaa; rm"):
        with pytest.raises(BrowseError):
            yt.video_id(bad)


# ---------------------------------------------------------------- search
async def test_search_pages_slice_a_growing_ytsearch(rig):
    items, nxt = await rig.search("miles  davis", 0)
    assert len(items) == 10 and nxt == 10
    assert rig.runs[0][-1] == "ytsearch10:miles davis" and "--flat-playlist" in rig.runs[0] and "-J" in rig.runs[0]
    items, nxt = await rig.search("x", 10)
    assert rig.runs[-1][-1] == "ytsearch20:x" and len(items) == 10 and nxt == 20
    assert [i["uri"] for i in items][0] != [i["uri"] for i in (await rig.search("x", 0))[0]][0]       # the second page, not the first again
    assert await rig.search("x", 50) == ([], None) and await rig.search("   ") == ([], None)


async def test_search_failure_and_timeout_are_errors(rig):
    async def bad(*a, timeout=0):
        return 1, "", "ERROR: Sign in to confirm"
    rig._run = bad
    with pytest.raises(yt.YoutubeError, match="UPDATE"):
        await rig.search("x")

    async def slow(*a, timeout=0):
        raise yt.YoutubeError("YOUTUBE SEARCH TIMED OUT")
    rig._run = slow
    with pytest.raises(yt.YoutubeError, match="TIMED OUT"):
        await rig.search("x")


async def test_real_run_times_out_and_kills(tmp_path):
    with pytest.raises(yt.YoutubeError, match="TIMED OUT"):
        await yt.real_run("sleep", "5", timeout=0.2)
    rc, out, _ = await yt.real_run("echo", "hi")
    assert rc == 0 and out.strip() == "hi"


async def test_provider_shapes_sections_and_flat_pages(rig):
    p = yt.YoutubeProvider(rig)
    page = await p.search("q", [], 0)
    assert page["sections"][0]["title"] == "VIDEOS" and len(page["sections"][0]["items"]) == 10
    flat = await p.search("q", ["video"], 10)
    assert len(flat["items"]) == 10 and flat["next_offset"] == 20 and "sections" not in flat
    assert (await p.browse("youtube:home"))["title"] == "YOUTUBE"
    with pytest.raises(BrowseError):
        await p.browse("youtube:nope")


# ---------------------------------------------------------------- mpv
async def test_play_spawns_mpv_and_reports_now(rig):
    await rig.search("q")
    r = await rig.play(f"youtube:video:{A}", "now", audio=False)
    await settle()
    assert r == {"action": "now", "added": 1, "audio": False} and rig.spawned[0][0][0] == "/usr/bin/mpv"
    assert rig.fake.observed >= {"pause", "path", "duration"}
    load = next(c for c in rig.fake.cmds if c[0] == "loadfile")
    assert load[1] == f"https://www.youtube.com/watch?v={A}" and load[2] == "replace" and "vid=" not in load[4] and "ytdl-format=%" in load[4]
    n = rig.now()
    assert n["title"] == "title a" and n["artist"] == "CH" and n["duration"] == 120 and n["cover_url"].endswith(f"/vi/{A}/mqdefault.jpg")
    assert n["source"] == "youtube" and n["uri"] == f"youtube:video:{A}" and rig.changes


async def test_audio_only_sets_vid_no_and_default_mode_applies(rig):
    await rig.play(f"youtube:video:{A}", "now", audio=True)
    assert "vid=%2%no" in next(c for c in rig.fake.cmds if c[0] == "loadfile")[4] and "bestaudio" in rig.fake.cmds[-2][4]
    rig.cfg_dict["youtube"]["default_mode"] = "audio"
    await rig.play(f"youtube:video:{B}", "now")                         # no explicit flag: the setting decides
    assert "vid=%2%no" in [c for c in rig.fake.cmds if c[0] == "loadfile"][-1][4]


async def test_max_height_setting_reaches_the_format(rig):
    rig.cfg_dict["youtube"]["max_height"] = 540
    await rig.play(f"youtube:video:{A}", "now", audio=False)
    assert "height<=?540" in next(c for c in rig.fake.cmds if c[0] == "loadfile")[4]
    assert any("height<=?540" in x for x in rig.spawned[0][0])


async def test_queue_actions_next_and_append(rig):
    await rig.play(f"youtube:video:{A}", "now", audio=True)
    await rig.play(f"youtube:video:{B}", "queue", audio=True)
    await rig.play(f"youtube:video:{C}", "next", audio=True)
    ids = [e["filename"][-11:] for e in rig.fake.playlist]
    assert ids == [A, C, B]
    q = await yt.YoutubeQueue(rig).get()
    assert q["current"]["uri"] == f"youtube:video:{A}" and [i["uri"][-11:] for i in q["upcoming"]] == [C, B]
    assert q["capabilities"]["remove"] and q["upcoming"][0]["index"] == 0 and q["previous"] == []


async def test_queue_edit_jump_remove_move_clear(rig):
    for v in (A, B, C):
        await rig.play(f"youtube:video:{v}", "queue" if v != A else "now", audio=True)
    q = yt.YoutubeQueue(rig)
    await q.move(0, 1)                                                  # B and C swap
    assert ["playlist-move", 1, 3] in rig.fake.cmds                     # forward: mpv's target index is the entry it goes before
    assert [e["filename"][-11:] for e in rig.fake.playlist] == [A, C, B]
    await q.move(1, 0)                                                  # backward: the index is sent as is
    assert ["playlist-move", 2, 1] in rig.fake.cmds
    await q.move(0, 1)
    await q.remove(index=0)
    assert [e["filename"][-11:] for e in rig.fake.playlist] == [A, B]
    await q.jump(index=0)
    assert rig.fake.cur() == 1
    got = await q.get()
    assert got["current"]["uri"][-11:] == B and [i["uri"][-11:] for i in got["previous"]] == [A] and got["previous"][0]["index"] == -1
    await q.clear()
    assert len(rig.fake.playlist) == 1
    with pytest.raises(QueueError):
        await q.remove(index=5)


async def test_queue_empty_when_mpv_is_not_running(rig):
    q = await yt.YoutubeQueue(rig).get()
    assert q["current"] is None and q["upcoming"] == []


async def test_transport(rig):
    await rig.play(f"youtube:video:{A}", "now", audio=True)
    await rig.play(f"youtube:video:{B}", "queue", audio=True)
    await rig.transport("pause")
    assert rig.fake.pause is True
    await rig.transport("toggle")
    await settle()
    assert rig.fake.pause is False
    await rig.transport("next")
    await settle()
    assert rig.fake.cur() == 1
    await rig.transport("prev")                                         # position is ~0: the previous entry
    assert rig.fake.cur() == 0
    await rig.seek(42)
    assert rig.fake.pos == 42 and ["seek", 42.0, "absolute"] in rig.fake.cmds
    with pytest.raises(yt.YoutubeError):
        await rig.transport("rewind")


async def test_transport_without_mpv_says_nothing_playing(rig):
    with pytest.raises(yt.YoutubeError, match="NOTHING PLAYING"):
        await rig.transport("toggle")


async def test_video_window_is_shown_when_vo_configures_and_hidden_by_home(rig):
    await rig.play(f"youtube:video:{A}", "now", audio=False)
    rig.fake.emit("vo-configured", True)
    await settle()
    assert ("show_player",) in rig.desktop_.calls
    assert await rig.hide_video() is True and ["set_property", "vid", "no"] in rig.fake.cmds
    rig.fake.emit("vo-configured", False)
    await settle()
    assert await rig.hide_video() is False                              # audio only now: nothing to hide


async def test_hidden_video_is_reported_kept_across_entries_and_cleared_by_show(rig):
    await rig.play(f"youtube:video:{A}", "now", audio=False)
    await rig.play(f"youtube:video:{B}", "queue", audio=False)
    rig.fake.emit("vo-configured", True)
    await settle()
    assert rig.state()["video_hidden"] is False
    await rig.hide_video()
    assert rig.state()["video_hidden"] is True
    rig.fake.cmds.clear()
    await rig.transport("next")                                         # the next entry must not bring the window back
    await settle()
    assert ["set_property", "vid", "no"] in rig.fake.cmds and rig.state()["video_hidden"] is True
    await rig.show_video()
    assert ["set_property", "vid", "auto"] in rig.fake.cmds and rig.state()["video_hidden"] is False


async def test_audio_only_entry_never_reports_hidden_video(rig):
    await rig.play(f"youtube:video:{A}", "now", audio=True)
    rig._hidden = True
    assert rig.state()["video_hidden"] is False
    await rig.play(f"youtube:video:{B}", "now", audio=False)            # a new PLAY resets it
    assert rig._hidden is False


async def test_stop_quits_mpv_and_clears_now(rig):
    await rig.play(f"youtube:video:{A}", "now", audio=True)
    await rig.stop()
    assert ["quit"] in rig.fake.cmds and rig.now() is None and not rig.running
    await rig.play(f"youtube:video:{B}", "now", audio=True)             # starts a fresh mpv
    assert len(rig.spawned) == 2


async def test_mpv_dying_is_noticed(rig):
    await rig.play(f"youtube:video:{A}", "now", audio=True)
    before = len(rig.changes)
    for w in rig.fake.writers:
        w.close()
    await settle()
    assert rig.ipc is None and rig.now() is None and len(rig.changes) > before


async def test_observe_failure_leaves_nothing_half_started(rig):
    orig = rig.fake.handle

    async def failing(cmd):
        if cmd[0] == "observe_property":
            raise RuntimeError("boom")
        return await orig(cmd)
    rig.fake.handle = failing
    with pytest.raises(yt.YoutubeError, match="DID NOT START"):
        await rig.play(f"youtube:video:{A}", "now", audio=True)
    assert rig.ipc is None and not rig.running


async def test_late_close_of_an_old_connection_keeps_the_new_one(rig):
    await rig.play(f"youtube:video:{A}", "now", audio=True)
    old = rig.ipc
    await rig.stop()
    await rig.play(f"youtube:video:{B}", "now", audio=True)
    new = rig.ipc
    rig._closed(old)
    assert rig.ipc is new and rig.running


async def test_socket_dir_never_a_bare_tmp_path(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    d = yt._runtime_dir()
    assert d != yt.Path("/tmp") and oct(d.stat().st_mode & 0o777) == "0o700"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert yt._runtime_dir() == tmp_path


async def test_missing_binaries(rig):
    rig.mpv = None
    with pytest.raises(yt.YoutubeError, match="NOT INSTALLED"):
        await rig.play(f"youtube:video:{A}", "now")
    assert rig.state()["available"] is False


async def test_position_drift_notifies_but_steady_playback_does_not(rig):
    await rig.play(f"youtube:video:{A}", "now", audio=True)
    rig.fake.emit("pause", False)
    rig.fake.emit("idle-active", False)
    await settle()
    rig.fake.emit("time-pos", 1.0)
    await settle()
    n = len(rig.changes)
    rig.fake.emit("time-pos", 1.1)
    await settle()
    assert len(rig.changes) == n
    rig.fake.emit("time-pos", 60.0)
    await settle()
    assert len(rig.changes) > n and rig.now()["position"] >= 60


# ---------------------------------------------------------------- controller
@pytest_asyncio.fixture
async def ctrl(env, rig):
    c = Controller(MockCamilla(), MockMpd(), youtube=rig, desktop=rig.desktop_)
    rig.cfg = lambda: c.cfg
    rig.on_change = c._youtube_changed
    yield c


async def test_browse_play_selects_youtube_and_fills_now(ctrl, rig):
    await ctrl.handle_cmd(None, "browse.search", {"q": "x", "source": "youtube"})
    r = await ctrl.handle_cmd(None, "browse.play", {"uri": f"youtube:video:{A}", "action": "now", "audio": True})
    await settle()
    assert r["audio"] is True and ctrl.now["source"] == "youtube" and ctrl.now["uri"] == f"youtube:video:{A}" and ctrl.now["playing"] is True
    assert ctrl.snapshot()["youtube"]["available"] is True
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "youtube"})
    assert q["current"]["uri"] == f"youtube:video:{A}"
    await ctrl.handle_cmd(None, "browse.play", {"uri": f"youtube:video:{B}", "action": "queue"})
    assert (await ctrl.handle_cmd(None, "queue.get", {"source": "youtube"}))["upcoming"][0]["uri"][-11:] == B


async def test_browse_play_validates(ctrl):
    for a in ({"uri": "youtube:video:bad", "action": "now"}, {"uri": f"youtube:video:{A}", "action": "from_here"},
              {"uri": f"youtube:video:{A}", "action": "now", "audio": "yes"}):
        with pytest.raises(CommandError):
            await ctrl.handle_cmd(None, "browse.play", a)


async def test_transport_seek_and_stop_through_the_controller(ctrl, rig):
    await ctrl.handle_cmd(None, "browse.play", {"uri": f"youtube:video:{A}", "action": "now", "audio": True})
    await ctrl.handle_cmd(None, "transport.pause", {})
    assert rig.fake.pause is True
    await ctrl.handle_cmd(None, "transport.seek", {"position": 30})
    assert rig.fake.pos == 30
    await ctrl.handle_cmd(None, "youtube.stop", {})
    await settle()
    assert ctrl.now["title"] == "" and ctrl.now["playing"] is False


async def test_home_hides_the_video_and_focuses_the_shell(ctrl, rig):
    await ctrl.handle_cmd(None, "browse.play", {"uri": f"youtube:video:{A}", "action": "now", "audio": False})
    rig.fake.emit("vo-configured", True)
    await settle()
    await ctrl.handle_cmd(None, "app.home", {})
    assert ["set_property", "vid", "no"] in rig.fake.cmds and ("home",) in rig.desktop_.calls


async def test_leaving_youtube_stops_mpv(ctrl, rig):
    await ctrl.handle_cmd(None, "browse.play", {"uri": f"youtube:video:{A}", "action": "now", "audio": True})
    await ctrl.handle_cmd(None, "source.select", {"source": "nas"})
    assert ["quit"] in rig.fake.cmds and ctrl.now["source"] == "nas"


async def test_search_error_is_a_command_error(ctrl, rig):
    async def bad(*a, timeout=0):
        return 1, "", "boom"
    rig._run = bad
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "browse.search", {"q": "x", "source": "youtube"})


async def test_settings_keys_exist(ctrl):
    s = ctrl.cfg["youtube"]
    assert s == {"default_mode": "video", "max_height": 720}
    await ctrl.handle_cmd(None, "settings.set", {"key": "youtube.max_height", "value": 480})
    assert ctrl.cfg["youtube"]["max_height"] == 480
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "settings.set", {"key": "youtube.max_height", "value": 1080})


# ---------------------------------------------------------------- touch bar over the video (client-message amber-tap / amber-home)
def overlays(rig):
    return [c for c in rig.fake.cmds if c[0] == "osd-overlay"]


async def tap(rig, x=480, y=100):
    rig.fake.mouse = (x, y)
    rig.fake.message("amber-tap")
    await asyncio.sleep(0.15)


async def bar_rig(rig):
    homes = []

    async def home():
        homes.append(1)
        await rig.hide_video()
    rig.on_home = home
    rig.on_stop = lambda: rig.stop()
    rig.bar_s = 0.6
    await rig.play(f"youtube:video:{A}", "now", audio=False)
    rig.fake.emit("vo-configured", True)
    await settle()
    return homes


async def test_bindings_are_sent_when_mpv_starts(rig):
    await rig.play(f"youtube:video:{A}", "now", audio=False)
    binds = {c[1]: c[2] for c in rig.fake.cmds if c[0] == "keybind"}
    assert binds["MBTN_LEFT"] == "script-message amber-tap" and binds["MBTN_LEFT_DBL"] == "script-message amber-home"
    assert binds["ESC"] == "script-message amber-home" and binds["BS"] == "script-message amber-home"


async def test_first_tap_shows_the_amber_bar_and_it_hides_itself(rig):
    await bar_rig(rig)
    await tap(rig)
    o = overlays(rig)
    assert len(o) == 1 and o[0][2] == "ass-events" and o[0][4:] == [1280, 720]
    ass = o[0][3]
    assert "HOME" in ass and "PAUSE" in ass and "STOP" in ass and "&H00B0FF&" in ass      # amber on black, the playing label is PAUSE
    await asyncio.sleep(0.9)                                                              # bar_s elapsed: removed again
    assert overlays(rig)[-1][2] == "none"


async def test_tap_on_home_calls_the_home_path_and_removes_the_bar(rig):
    homes = await bar_rig(rig)
    await tap(rig)
    await tap(rig, x=480, y=500)                                                          # centre of the HOME button: x 40..420 of 1280 -> 30..315 px
    assert homes == [] and overlays(rig)[-1][2] == "ass-events"                           # x=480 is the PLAY button, not HOME
    await tap(rig, x=150, y=500)
    assert homes == [1] and overlays(rig)[-1][2] == "none" and ["set_property", "vid", "no"] in rig.fake.cmds


async def test_tap_on_play_pauses_and_redraws_with_the_other_label(rig):
    await bar_rig(rig)
    await tap(rig)
    await tap(rig, x=480, y=500)
    assert rig.fake.pause is True
    assert "PLAY" in overlays(rig)[-1][3] and "PAUSE" not in overlays(rig)[-1][3]


async def test_tap_on_stop_quits_mpv(rig):
    await bar_rig(rig)
    await tap(rig)
    await tap(rig, x=800, y=500)
    assert ["quit"] in rig.fake.cmds and not rig.running


async def test_tap_on_the_video_hides_the_bar_and_a_tap_in_the_gap_keeps_it(rig):
    homes = await bar_rig(rig)
    await tap(rig)
    await tap(rig, x=330, y=500)                                                          # between HOME and PLAY: stays
    assert overlays(rig)[-1][2] == "ass-events"
    await tap(rig, x=480, y=100)                                                          # on the picture: away
    assert overlays(rig)[-1][2] == "none" and homes == []


async def test_double_tap_and_escape_go_home_directly(rig):
    homes = await bar_rig(rig)
    rig.fake.message("amber-home")
    await settle()
    assert homes == [1]
    await tap(rig)
    rig.fake.message("amber-home")
    await settle()
    assert homes == [1, 1] and overlays(rig)[-1][2] == "none"


async def test_hide_video_clears_the_bar(rig):
    await bar_rig(rig)
    await tap(rig)
    await rig.hide_video()
    assert overlays(rig)[-1][2] == "none"


async def test_hit_button_layout():
    assert yt.hit_button(100, 500, 960, 544) == "home" and yt.hit_button(480, 500, 960, 544) == "play"
    assert yt.hit_button(800, 500, 960, 544) == "stop" and yt.hit_button(330, 500, 960, 544) == "bar"
    assert yt.hit_button(100, 100, 960, 544) is None and yt.hit_button(1, 1, 0, 0) is None
    assert (yt.BAR_Y1 - yt.BAR_Y0) / yt.RES_Y * 544 >= 64                                  # touch targets on the 544 px panel


async def test_controller_wires_home_and_stop_taps(ctrl, rig):
    await ctrl.handle_cmd(None, "browse.play", {"uri": f"youtube:video:{A}", "action": "now", "audio": False})
    rig.fake.emit("vo-configured", True)
    await settle()
    await tap(rig)
    await tap(rig, x=100, y=500)                                                          # HOME
    assert ["set_property", "vid", "no"] in rig.fake.cmds and ("home",) in rig.desktop_.calls
    rig.desktop_.calls.clear()
    await ctrl.handle_cmd(None, "youtube.video", {})
    rig.fake.emit("vo-configured", True)
    await settle()
    await tap(rig)
    await tap(rig, x=800, y=500)                                                          # STOP
    await settle()
    assert ["quit"] in rig.fake.cmds and ("home",) in rig.desktop_.calls


# ---------------------------------------------------------------- mpv away while its window is on screen: the shell must come back
def homes_of(rig):
    return [c for c in rig.desktop_.calls if c == ("home",)]


async def gone_rig(rig, wired=True, ctrl=None):
    """A video playing with its window shown (vo-configured); `wired` counts on_gone calls instead of the controller's handler."""
    calls = []

    async def gone():
        calls.append(1)
    if wired:
        rig.on_gone = gone
    rig.gone_delay = 0.3
    if ctrl is not None:
        await ctrl.handle_cmd(None, "browse.play", {"uri": f"youtube:video:{A}", "action": "now", "audio": False})
    else:
        await rig.play(f"youtube:video:{A}", "now", audio=False)
    rig.fake.emit("vo-configured", True)
    await until(lambda: rig._video_shown)                             # show_player ran: the window counts as shown
    return calls


async def test_mpv_crash_while_the_video_is_shown_refocuses_the_shell(rig):
    calls = await gone_rig(rig)
    for w in rig.fake.writers:                                        # pkill -9: the socket just ends
        w.close()
    await settle()
    assert calls == [1] and not rig.running


async def test_stop_while_the_video_is_shown_refocuses_once(rig):
    calls = await gone_rig(rig)
    await rig.stop()
    await settle()
    assert calls == [1]
    await rig.stop()                                                  # idempotent
    assert calls == [1]


async def test_mpv_gone_while_the_video_is_hidden_is_harmless(rig):
    calls = await gone_rig(rig)
    await rig.hide_video()
    rig.fake.emit("vo-configured", False)
    await settle()
    await asyncio.sleep(0.5)                                          # longer than the grace time
    for w in rig.fake.writers:
        w.close()
    await settle()
    assert calls == [] and not rig.running                            # app.home did the refocus, the exit has nothing to do


async def test_audio_only_mpv_exit_does_not_touch_the_shell(rig):
    calls = []

    async def gone():
        calls.append(1)
    rig.on_gone = gone
    await rig.play(f"youtube:video:{B}", "now", audio=True)
    await rig.stop()
    await settle()
    assert calls == []


async def test_window_unmapping_by_itself_refocuses_after_the_grace_time(rig):
    calls = await gone_rig(rig)
    rig.fake.emit("vo-configured", False)                             # end of the video / an audio-only entry: mpv drops its window
    await until(lambda: rig.props.get("vo-configured") is False)
    assert calls == []                                                # inside the grace time
    await until(lambda: calls == [1])


async def test_video_to_video_flicker_does_not_refocus(rig):
    calls = await gone_rig(rig)
    rig.fake.emit("vo-configured", False)
    rig.fake.emit("vo-configured", True)
    await until(lambda: rig.props.get("vo-configured") is True)
    await asyncio.sleep(0.5)                                          # longer than the grace time
    assert calls == []


async def test_source_change_with_the_video_shown_focuses_the_shell(ctrl, rig):
    await gone_rig(rig, wired=False, ctrl=ctrl)
    rig.desktop_.calls.clear()
    await ctrl.handle_cmd(None, "source.select", {"source": "nas"})
    await settle()
    assert len(homes_of(rig)) == 1


async def test_youtube_stop_command_and_crash_focus_the_shell(ctrl, rig):
    await gone_rig(rig, wired=False, ctrl=ctrl)
    rig.desktop_.calls.clear()
    await ctrl.handle_cmd(None, "youtube.stop", {})
    await settle()
    assert len(homes_of(rig)) == 1
    await gone_rig(rig, wired=False, ctrl=ctrl)
    rig.desktop_.calls.clear()
    for w in rig.fake.writers:
        w.close()
    await settle()
    assert len(homes_of(rig)) == 1 and ctrl.now["playing"] is False


# ---------------------------------------------------------------- stalled streams: reload twice per entry, then STREAM STALLED
async def stall_rig(rig):
    t = [100.0]
    rig.clock = lambda: t[0]
    toasts = []
    rig.on_error = toasts.append
    await rig.play(f"youtube:video:{A}", "now", audio=True)
    await rig.play(f"youtube:video:{B}", "queue", audio=True)
    rig.fake.emit("pause", False)
    rig.fake.emit("time-pos", 10.0)
    await settle()
    rig.fake.cmds.clear()
    return t, toasts


def reloads(rig):
    return [c for c in rig.fake.cmds if c[0] == "playlist-play-index"]


async def test_frozen_time_pos_reloads_the_entry_at_the_saved_position(rig):
    t, toasts = await stall_rig(rig)
    t[0] = 105
    await rig._check_stall()
    assert reloads(rig) == []                                           # not long enough yet
    t[0] = 109
    await rig._check_stall()
    await settle()
    assert reloads(rig) == [["playlist-play-index", 0]] and ["set_property", "pause", False] in rig.fake.cmds
    assert ["seek", 10.0, "absolute"] in rig.fake.cmds                  # after file-loaded: back where it was
    assert len(rig.fake.playlist) == 2                                  # the queue is untouched


async def test_two_reloads_then_stream_stalled_state_and_toast(rig):
    t, toasts = await stall_rig(rig)
    for step in (109, 118):
        t[0] = step
        await rig._check_stall()
        await settle()
    assert len(reloads(rig)) == 2 and toasts == [] and rig.state()["error"] is None
    t[0] = 127
    await rig._check_stall()
    assert len(reloads(rig)) == 2 and toasts == ["STREAM STALLED"] and rig.state()["error"] == "STREAM STALLED"
    assert rig.now()["playing"] is False
    t[0] = 200
    await rig._check_stall()
    assert toasts == ["STREAM STALLED"] and len(reloads(rig)) == 2        # no loop, no second toast
    rig.fake.emit("time-pos", 15.0)                                     # real progress past where it stalled (10 s): the error clears
    await settle()
    assert rig.state()["error"] is None


async def test_a_paused_stream_is_not_a_stall(rig):
    t, toasts = await stall_rig(rig)
    rig.fake.emit("pause", True)
    await settle()
    t[0] = 400
    await rig._check_stall()
    assert reloads(rig) == [] and toasts == []


async def test_progress_resets_the_stall_clock(rig):
    t, _ = await stall_rig(rig)
    t[0] = 106
    rig.fake.emit("time-pos", 16.0)
    await settle()
    t[0] = 112                                                          # 12 s since the start but 6 s since the last progress
    await rig._check_stall()
    assert reloads(rig) == []


async def test_long_pause_reloads_on_resume_short_pause_does_not(rig):
    t, _ = await stall_rig(rig)
    rig.fake.emit("pause", True)
    await settle()
    t[0] += 30
    await rig.transport("play")
    assert reloads(rig) == [] and ["set_property", "pause", False] in rig.fake.cmds
    rig.fake.emit("pause", True)
    await settle()
    t[0] += 61
    await rig.transport("toggle")
    await settle()
    assert reloads(rig) == [["playlist-play-index", 0]] and ["seek", 10.0, "absolute"] in rig.fake.cmds


async def test_new_play_forgets_earlier_stalls(rig):
    t, toasts = await stall_rig(rig)
    for step in (109, 118, 127):
        t[0] = step
        await rig._check_stall()
        await settle()
    assert rig.state()["error"]
    await rig.play(f"youtube:video:{C}", "now", audio=True)
    assert rig.state()["error"] is None and rig._retries == {}


async def test_stall_toast_reaches_the_controller_toast(ctrl, rig):
    t, _ = await stall_rig(rig)
    rig.on_error = ctrl.toast
    sent = []
    ctrl.event = lambda name, data=None: sent.append((name, data))
    for step in (109, 118, 127):
        t[0] = step
        await rig._check_stall()
        await settle()
    assert any("STREAM STALLED" in str(x) for x in sent)


def watch_url_of(v):
    return f"https://www.youtube.com/watch?v={v}"


async def test_second_reload_keeps_the_saved_position_when_time_pos_is_unavailable(rig):
    t, toasts = await stall_rig(rig)
    rig.fake.emit("time-pos", 4000.0)
    await settle()
    rig.fake.cmds.clear()
    t[0] += 9
    await rig._check_stall()                                          # reload 1
    await until(lambda: ["seek", 4000.0, "absolute"] in rig.fake.cmds)
    rig.fake.emit("path", None)                                       # the reloaded entry never plays: mpv has no time-pos, the path blinks
    rig.fake.emit("path", watch_url_of(A))
    rig.fake.emit("time-pos", 0.0)                                    # first frame, before the seek lands
    await settle()
    assert rig.now()["position"] >= 4000                              # NOW does not fall back to 0 either
    rig.fake.cmds.clear()
    t[0] += 9
    await rig._check_stall()                                          # reload 2
    await until(lambda: ["seek", 4000.0, "absolute"] in rig.fake.cmds)
    assert reloads(rig) == [["playlist-play-index", 0]]


async def test_stream_stalled_error_and_toast_survive_late_reload_events(rig):
    t, toasts = await stall_rig(rig)
    rig.fake.emit("time-pos", 4000.0)
    await settle()
    for _ in range(2):
        t[0] += 9
        await rig._check_stall()
        await settle()
    t[0] += 9
    await rig._check_stall()                                          # give up
    assert toasts == ["STREAM STALLED"] and rig.state()["error"] == "STREAM STALLED"
    rig.fake.emit("time-pos", 0.0)                                    # late first frames of the second reload
    rig.fake.emit("time-pos", 1.0)
    rig.fake.emit("path", None)
    rig.fake.emit("idle-active", True)
    await settle()
    assert rig.state()["error"] == "STREAM STALLED"
    await rig.stop()
    assert rig.state()["error"] == "STREAM STALLED"                   # a stop does not hide it either
    await rig.play(f"youtube:video:{B}", "now", audio=True)           # a new play does
    assert rig.state()["error"] is None


async def test_real_progress_past_the_stall_clears_the_error(rig):
    t, _ = await stall_rig(rig)
    rig.fake.emit("time-pos", 4000.0)
    await settle()
    for _ in range(3):
        t[0] += 9
        await rig._check_stall()
        await settle()
    assert rig.state()["error"]
    rig.fake.emit("time-pos", 4005.0)
    await until(lambda: rig.state()["error"] is None)


async def test_queueing_while_playing_does_not_reset_the_position(rig):
    t, _ = await stall_rig(rig)
    before = rig.now()["position"]
    await rig.play(f"youtube:video:{C}", "queue", audio=True)
    assert rig.now()["position"] >= before >= 10
