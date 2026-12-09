"""The backend's brain: owns the state, applies it to CamillaDSP, handles commands and inputs.

Everything hardware-ish (CamillaDSP, MPD, inputs) is injected so tests and --mock-hw can swap fakes in.
Headphone switching, in short (all through CamillaDSP faders, no config reload; see camilla_gen.py):
  plug in : speakers gate (Aux1) mutes -> Main volume = headphone volume -> headphone gate (Aux2) opens
  unplug  : headphone gate mutes -> wait for the ramp -> Main volume = speaker volume -> speakers gate opens
"""
from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import time
from typing import Any, Callable

from amber import camilla_gen, paths, settings
from amber.backend import state as state_store
from amber.backend.camilla import AUX1, AUX2, AUX3
from amber.backend.idle import IdleConfig, IdleMachine
from amber.backend.mpd import empty_now
from amber.backend.volume import VolumeModel

log = logging.getLogger("amber.controller")

SOURCES = ("nas", "spotify", "bluetooth", "youtube")
APPS = ("spotify", "youtube")
AUDIO_ACTIVE_DB = -70.0       # capture RMS above this counts as "something is playing"
AUDIO_HOLD_S = 5.0
CLIP_HOLD_S = 3.0
DSP_KEYS = ("dsp.", "sub.", "output.", "vu.", "audio.", "room_correction.")


class CommandError(Exception):
    pass


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.grab = False


def _git_rev() -> str:
    try:
        out = subprocess.run(["git", "-C", str(paths.ROOT), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=2)
        return out.stdout.strip() or "dev"
    except Exception:
        return "dev"


class Controller:
    def __init__(self, camilla, mpd, *, clock: Callable[[], float] = time.monotonic, ramp_s: float = 0.45,
                 throttle_s: float = 0.1, dsp_debounce_s: float = 0.15, state_delay_s: float = 1.0,
                 poweroff: Callable[[], Any] | None = None, version: str | None = None):
        self.camilla, self.mpd = camilla, mpd
        self.inputs: Any = None
        self.clock = clock
        self.ramp_s, self.throttle_s, self.dsp_debounce_s = ramp_s, throttle_s, dsp_debounce_s
        self._poweroff = poweroff or self._systemctl_poweroff
        self.version = version or _git_rev()
        self.cfg = settings.effective()
        saved = state_store.load()
        self.volume = VolumeModel(lambda: self.cfg, speakers_db=None, headphones_db=saved["headphones_db"])
        self.idle = IdleMachine(self._idle_cfg(), clock)
        self.idle.standby = bool(saved["standby"])
        if self.idle.standby:
            self.idle.power = "off"
        self.now = empty_now(saved["source"] if saved["source"] in SOURCES else "nas")
        self.clients: set[Client] = set()
        self.writer = state_store.StateWriter(state_delay_s)
        self.dsp_state = "offline"
        self.clipped_total: int | None = None
        self._clip_until = 0.0
        self._audio_until = 0.0
        self._applied: dict | None = None
        self._levels_lock = asyncio.Lock()
        self._dirty = False
        self._flush_handle: asyncio.TimerHandle | None = None
        self._last_send = -1e9
        self._dsp_handle: asyncio.TimerHandle | None = None
        self._tasks: list[asyncio.Task] = []
        self._bg: set[asyncio.Task] = set()

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        try:
            await asyncio.to_thread(camilla_gen.write_all, self.cfg)
        except OSError as e:
            log.error("could not write generated CamillaDSP configs: %s", e)
        await self.apply_dsp(force=True)
        self._tasks = [asyncio.create_task(self._camilla_loop()), asyncio.create_task(self._mpd_loop()),
                       asyncio.create_task(self._tick_loop())]
        if self.inputs is not None:
            self._tasks.append(asyncio.create_task(self.inputs.run()))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.writer.flush(self._persisted())
        await self.camilla.close()
        await self.mpd.close()

    def _spawn(self, coro) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    # ------------------------------------------------------------ snapshot / broadcast
    def _idle_cfg(self) -> IdleConfig:
        d = self.cfg["display"]
        return IdleConfig(d["dim_after_min"], d["off_after_min"], d["standby_after_min"])

    def snapshot(self) -> dict:
        v, cfg = self.volume, self.cfg
        mode = cfg["output"]["mode"]
        return {
            "version": self.version,
            "now": dict(self.now),
            "volume": {"db": v.db, "min_db": v.min_db(), "max_db": v.max_db(), "muted": v.muted, "output": v.output},
            "output": {"mode": mode, "headphones": v.headphones, "label": camilla_gen.output_label(mode)},
            "dsp": {"bypass": cfg["dsp"]["bypass"], "preset": cfg["dsp"]["preset"],
                    "clipped": self.clock() < self._clip_until, "headroom_db": camilla_gen.headroom_db(cfg),
                    "state": "idle" if self.idle.standby and self.dsp_state == "running" else self.dsp_state},
            "display": {"power": self.idle.power},
            "standby": self.idle.standby,
            "services": {"camilladsp": bool(self.camilla.connected), "mpd": bool(self.mpd.connected), "bluetooth": False},
            "hardware": {"dac_present": bool(cfg["hardware"]["dac_present"]),
                         "encoder": bool(getattr(self.inputs, "encoder", False)),
                         "headphone_detect": bool(getattr(self.inputs, "headphone_detect", False))},
        }

    def settings_payload(self) -> dict:
        return {"schema": settings.load_schema(), "values": self.cfg}

    def changed(self) -> None:
        """State changed: send a snapshot to clients, at most every `throttle_s`."""
        self._dirty = True
        if self._flush_handle is None:
            loop = asyncio.get_running_loop()
            wait = max(0.0, self._last_send + self.throttle_s - loop.time())
            self._flush_handle = loop.call_later(wait, self._flush)

    def _flush(self) -> None:
        self._flush_handle = None
        if self._dirty:
            self._dirty = False
            self._last_send = asyncio.get_running_loop().time()
            self._spawn(self._send_all({"type": "state", "data": self.snapshot()}))

    async def _send_all(self, msg: dict) -> None:
        text = json.dumps(msg)
        for c in list(self.clients):
            try:
                await c.ws.send_str(text)
            except Exception:
                self.clients.discard(c)

    def event(self, name: str, data: dict | None = None) -> None:
        self._spawn(self._send_all({"type": "event", "name": name, "data": data or {}}))

    def toast(self, text: str) -> None:
        self.event("toast", {"text": text})

    def _persisted(self) -> dict:
        return {"speakers_db": self.volume.speakers_db, "headphones_db": self.volume.headphones_db,
                "source": self.now["source"], "standby": self.idle.standby}

    def save_state(self, now: bool = False) -> None:
        if now:
            self._spawn(self.writer.flush(self._persisted()))
        else:
            self.writer.request(self._persisted())

    # ------------------------------------------------------------ DSP / levels
    async def apply_dsp(self, force: bool = False) -> None:
        """Render the active config and load it into CamillaDSP if it changed; then re-assert levels."""
        rendered = camilla_gen.render(self.cfg, self.cfg["output"]["mode"])
        if force or rendered != self._applied:
            if await self.camilla.set_config(rendered):
                self._applied = rendered
        await asyncio.to_thread(self._write_generated)
        await self.apply_levels()
        self.changed()

    def _write_generated(self) -> None:
        try:
            camilla_gen.write_all(self.cfg)
        except OSError as e:
            log.error("could not write generated configs: %s", e)

    def schedule_dsp(self) -> None:
        if self._dsp_handle:
            self._dsp_handle.cancel()
        loop = asyncio.get_running_loop()
        self._dsp_handle = loop.call_later(self.dsp_debounce_s, lambda: self._spawn(self._dsp_now()))

    async def _dsp_now(self) -> None:
        self._dsp_handle = None
        await self.apply_dsp()

    async def apply_levels(self) -> None:
        """Push main volume, mute and the speaker/headphone gates for the current state."""
        v, standby = self.volume, self.idle.standby
        async with self._levels_lock:
            await self.camilla.set_main_volume(v.db)
            await self._set_vu_comp()
            await self.camilla.set_main_mute(v.muted or standby)
            await self.camilla.set_fader(AUX1, mute=v.headphones or standby)
            await self.camilla.set_fader(AUX2, mute=not v.headphones or standby)

    async def _set_vu_comp(self) -> None:
        if self.cfg["vu"]["tap"] == "pre":
            await self.camilla.set_fader(AUX3, db=min(50.0, -self.volume.db))

    async def set_headphones(self, plugged: bool) -> None:
        v = self.volume
        if plugged == v.headphones:
            return
        old_db = v.db
        async with self._levels_lock:
            if plugged:
                v.on_headphones(True)
                await self.camilla.set_fader(AUX1, mute=True)             # speakers fade out
                if v.db > old_db:
                    await asyncio.sleep(self.ramp_s)                      # never get louder while still faded in
                await self.camilla.set_main_volume(v.db)
                await self._set_vu_comp()
                await self.camilla.set_fader(AUX2, mute=self.idle.standby)
            else:
                await self.camilla.set_fader(AUX2, mute=True)             # headphones fade out
                await asyncio.sleep(self.ramp_s)
                v.on_headphones(False)
                await self.camilla.set_main_volume(v.db)
                await self._set_vu_comp()
                await self.camilla.set_fader(AUX1, mute=self.idle.standby)
        self.toast("HEADPHONES" if plugged else "SPEAKERS")
        self.save_state()
        self.changed()

    async def set_volume(self, db: float, *, step: bool = False) -> float:
        v = self.volume
        new = v.step(db) if step else v.set_db(db)
        if v.muted:
            v.set_muted(False)
            await self.camilla.set_main_mute(self.idle.standby)
        await self.camilla.set_main_volume(new)
        await self._set_vu_comp()
        self.event("volume", {"db": new, "muted": v.muted, "output": v.output})
        self.save_state()
        self.changed()
        return new

    # ------------------------------------------------------------ idle / standby
    async def dispatch_idle(self, events: list[str]) -> None:
        for e in events:
            if e in ("wake", "sleep", "dim", "undim"):
                self.event(e)
            elif e == "standby":
                self.save_state(now=True)
                await self.apply_levels()
            elif e == "resume":
                await self.apply_levels()
        if events:
            self.changed()

    async def activity(self) -> None:
        await self.dispatch_idle(self.idle.activity())

    async def tick(self) -> None:
        await self.dispatch_idle(self.idle.tick())
        await self._update_playing()

    async def _update_playing(self) -> None:
        playing = bool(self.now["playing"]) or self.clock() < self._audio_until
        await self.dispatch_idle(self.idle.set_playing(playing))

    # ------------------------------------------------------------ background loops
    async def _tick_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            await self.tick()

    async def _mpd_loop(self) -> None:
        while True:
            frag = await self.mpd.poll()
            if frag is not None:
                await self._on_mpd(frag)
            elif self.now["playing"]:
                self.now["playing"] = False
                self.changed()
            await asyncio.sleep(1)

    async def _on_mpd(self, frag: dict) -> None:
        if self.now["source"] != "nas":
            return
        old = self.now
        moved = abs(frag["position"] - (old["position"] + (frag["updated_at"] - old["updated_at"]) * old["playing"])) > 2
        meaningful = {k: v for k, v in frag.items() if k not in ("position", "updated_at")}
        if moved or meaningful != {k: old[k] for k in meaningful}:
            self.now = {**old, **frag}
            self.changed()
        else:
            self.now = {**old, "position": frag["position"], "updated_at": frag["updated_at"]}
        await self._update_playing()

    async def _camilla_loop(self) -> None:
        while True:
            if await self.camilla.ensure_connected():
                await asyncio.to_thread(self._write_generated)
                await self.camilla.ensure_active_config(paths.GENERATED / "active.yml")
                await self.apply_dsp(force=True)
            await self.poll_camilla()
            await asyncio.sleep(1)

    async def poll_camilla(self) -> None:
        if not self.camilla.connected:
            if self.dsp_state != "offline":
                self.dsp_state = "offline"
                self.changed()
            return
        clipped = await self.camilla.clipped_samples()
        rms = await self.camilla.capture_rms_db()
        state = await self.camilla.state()
        now = self.clock()
        if clipped is not None:
            if self.clipped_total is not None and clipped > self.clipped_total:
                self._clip_until = now + CLIP_HOLD_S
            self.clipped_total = clipped
        if rms is not None and rms > AUDIO_ACTIVE_DB:
            self._audio_until = now + AUDIO_HOLD_S
        if state != self.dsp_state:
            self.dsp_state = state
        self.changed()

    # ------------------------------------------------------------ inputs
    async def on_input(self, name: str, value: Any) -> None:
        if name == "headphones":
            await self.activity()
            await self.set_headphones(bool(value))
            return
        await self.activity()
        grabbed = any(c.grab for c in self.clients)
        if name == "encoder":
            if grabbed:
                self.event("encoder", {"delta": value})
            else:
                await self.set_volume(value, step=True)
        elif name == "push":
            if grabbed:
                self.event("encoder_push")
            else:
                await self.transport("toggle")
        elif name == "long":
            if grabbed:
                self.event("encoder_long")
            await self.app_home()

    # ------------------------------------------------------------ commands
    async def transport(self, action: str) -> None:
        if self.now["source"] != "nas":
            log.info("transport %s for source %s: MPRIS control not implemented yet", action, self.now["source"])
            return
        await self.mpd.command(action)
        frag = await self.mpd.poll()
        if frag:
            await self._on_mpd(frag)

    async def app_home(self) -> None:
        log.info("app.home (stub): focus the shell")
        self.event("home")

    async def _systemctl_poweroff(self) -> None:
        proc = await asyncio.create_subprocess_exec("systemctl", "poweroff")
        await proc.wait()

    async def handle_cmd(self, client: Client | None, cmd: str, args: dict) -> Any:
        """Run one client command; returns the reply result or raises CommandError."""
        try:
            return await self._dispatch(client, cmd, args or {})
        except settings.SettingsError as e:
            raise CommandError(str(e)) from e
        except (KeyError, TypeError, ValueError) as e:
            raise CommandError(f"bad arguments for {cmd}: {e}") from e

    async def _dispatch(self, client: Client | None, cmd: str, a: dict) -> Any:
        if cmd in ("volume.set", "volume.step"):
            await self.activity()
            return {"db": await self.set_volume(float(a["db"] if cmd == "volume.set" else a["steps"]), step=cmd == "volume.step")}
        if cmd == "volume.mute":
            self.volume.set_muted(bool(a["on"]))
            await self.camilla.set_main_mute(self.volume.muted or self.idle.standby)
            self.event("volume", {"db": self.volume.db, "muted": self.volume.muted, "output": self.volume.output})
            self.changed()
            return None
        if cmd.startswith("transport."):
            action = cmd.split(".", 1)[1]
            if action not in ("toggle", "play", "pause", "next", "prev"):
                raise CommandError(f"unknown command {cmd}")
            await self.activity()
            await self.transport(action)
            return None
        if cmd == "source.select":
            if a["source"] not in SOURCES:
                raise CommandError(f"unknown source {a['source']!r}")
            self.now = {**empty_now(a["source"])} if a["source"] != "nas" else {**self.now, "source": "nas"}
            self.save_state()
            self.changed()
            return None
        if cmd == "settings.set":
            return await self.set_setting(a["key"], a["value"])
        if cmd == "dsp.bypass":
            return await self.set_setting("dsp.bypass", bool(a["on"]))
        if cmd == "dsp.preset":
            return await self.set_preset(a["name"])
        if cmd == "display.wake":
            await self.activity()
            return None
        if cmd == "display.sleep":
            await self.dispatch_idle(self.idle.sleep())
            return None
        if cmd == "input.grab":
            if client is not None:
                client.grab = bool(a["on"])
            return None
        if cmd == "app.launch":
            if a["app"] not in APPS:
                raise CommandError(f"unknown app {a['app']!r}")
            log.info("app.launch %s (stub)", a["app"])
            self.toast(f"{a['app'].upper()} NOT AVAILABLE YET")
            return None
        if cmd == "app.home":
            await self.app_home()
            return None
        if cmd == "system.poweroff":
            if a.get("confirm") is not True:
                raise CommandError("system.poweroff needs confirm:true")
            await self.poweroff()
            return None
        raise CommandError(f"unknown command {cmd}")

    async def poweroff(self) -> None:
        log.warning("poweroff requested")
        await self.camilla.set_main_mute(True)
        await self.mpd.command("pause")
        await self.writer.flush(self._persisted())
        self.toast("POWERING OFF")
        await self._poweroff()

    # ------------------------------------------------------------ settings
    async def set_setting(self, key: str, value: Any) -> str:
        level = settings.set_value(key, value, origin="ui")
        await self.after_setting(key)
        return level

    async def set_preset(self, name: str) -> str:
        presets = self.cfg["dsp"]["presets"]
        if name not in presets:
            raise CommandError(f"unknown preset {name!r}")
        p = presets[name]
        settings.set_value("dsp.bands", p["bands"])
        settings.set_value("dsp.bass_db", p["bass_db"])
        settings.set_value("dsp.treble_db", p["treble_db"])
        settings.set_value("dsp.preset", name)
        await self.after_setting("dsp.preset")
        return "live"

    def _sync_preset_name(self) -> None:
        """Editing bands/shelves by hand makes the preset 'custom' (or a preset it now equals)."""
        d = self.cfg["dsp"]
        current = {"bands": d["bands"], "bass_db": d["bass_db"], "treble_db": d["treble_db"]}
        name = next((n for n, p in d["presets"].items() if p == current), "custom")
        if name != d["preset"]:
            settings.set_value("dsp.preset", name, origin="cli")

    async def after_setting(self, key: str) -> None:
        self.cfg = settings.effective()
        if key in ("dsp.bands", "dsp.bass_db", "dsp.treble_db"):
            self._sync_preset_name()
            self.cfg = settings.effective()
        if key.startswith("display."):
            await self.dispatch_idle(self.idle.configure(self._idle_cfg()))
        if key in ("audio.max_volume_db", "audio.min_volume_db", "headphones.volume_cap_db"):
            self.volume.reclamp()
            await self.apply_levels()
            self.save_state()
        if key.startswith(DSP_KEYS):
            self.schedule_dsp()
        await self._send_all({"type": "settings", "data": self.settings_payload()})
        self.changed()
