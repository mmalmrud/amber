"""Screen / standby state machine. Pure logic: time comes from an injectable clock.

Rules
  * any activity (touch, encoder, push) or playback start wakes the screen and leaves standby
  * playing: the screen only dims (never turns off), soft standby never counts
  * not playing: dim after `dim_after`, off after `off_after`, soft standby after `standby_after`
    (the last two count from the later of the last activity and the moment playback stopped)
  * a limit of 0 minutes means "never"
  * soft standby = screen off + DAC muted + DSP idle (the controller does the muting)
`tick()` returns the list of change events: "wake", "dim", "sleep", "standby", "resume".
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable


@dataclass
class IdleConfig:
    dim_after_min: float = 2
    off_after_min: float = 10
    standby_after_min: float = 30


class IdleMachine:
    def __init__(self, cfg: IdleConfig | None = None, clock: Callable[[], float] = time.monotonic):
        self.cfg = cfg or IdleConfig()
        self.clock = clock
        self.power = "on"           # on | dim | off
        self.standby = False
        self.playing = False
        now = clock()
        self._last_activity = now
        self._quiet_since = now     # last activity or the moment playback stopped

    # -- inputs
    def configure(self, cfg: IdleConfig) -> list[str]:
        self.cfg = cfg
        return self.tick()

    def activity(self) -> list[str]:
        """Touch / encoder / push / explicit wake."""
        now = self.clock()
        self._last_activity = self._quiet_since = now
        return self._wake()

    def restart_timers(self) -> None:
        """Boot: the dim / off / standby clocks count from now, not from when the process built the machine (the startup steps before the
        tick loop can take a minute on the Pi, which used to dim the panel the moment the UI appeared)."""
        now = self.clock()
        self._last_activity = self._quiet_since = now

    def set_playing(self, playing: bool) -> list[str]:
        if playing == self.playing:
            return []
        self.playing = playing
        now = self.clock()
        if playing:
            self._last_activity = now
            return self._wake()
        self._quiet_since = now
        return []

    def sleep(self) -> list[str]:
        """Explicit screen off (display.sleep). Not standby."""
        if self.power == "off":
            return []
        self.power = "off"
        return ["sleep"]

    def enter_standby(self) -> list[str]:
        events = self.sleep()
        if not self.standby:
            self.standby = True
            events.append("standby")
        return events

    # -- time
    def tick(self) -> list[str]:
        if self.standby:
            return []
        now = self.clock()
        events: list[str] = []
        idle = now - self._last_activity
        quiet = now - self._quiet_since
        c = self.cfg
        if not self.playing:
            if c.standby_after_min and quiet >= c.standby_after_min * 60:
                return self.enter_standby()
            if c.off_after_min and quiet >= c.off_after_min * 60 and self.power != "off":
                self.power = "off"
                return ["sleep"]
        if self.power == "on" and c.dim_after_min and idle >= c.dim_after_min * 60:
            self.power = "dim"
            events.append("dim")
        return events

    # -- helpers
    def _wake(self) -> list[str]:
        events = []
        if self.standby:
            self.standby = False
            events.append("resume")
        if self.power == "off":
            events.append("wake")
        elif self.power == "dim":
            events.append("undim")
        self.power = "on"
        return events
