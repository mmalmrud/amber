"""Volume model: one remembered volume per output, caps, headphone start level. Pure logic."""
from __future__ import annotations

from typing import Callable


STARTUP_CEILING_DB = -20.0   # hard limits that hold even if settings.json predates the schema maxima
HEADPHONE_CEILING_DB = -10.0
HEADPHONE_MAX_RISE_DB = 6.0  # one set/step command can raise the headphone level by at most this


def _round(db: float) -> float:
    return round(float(db) * 4) / 4   # quarter-dB grid


STEP_UP_MAX_DB = 2.0                                      # largest rise per volume.step call / encoder event (UX2-16)


class VolumeModel:
    """`cfg()` returns the effective settings dict (read live so setting changes apply at once)."""

    def __init__(self, cfg: Callable[[], dict], speakers_db: float | None = None, headphones_db: float | None = None):
        self.cfg = cfg
        c = cfg()
        self.speakers_db = _round(min(c["audio"]["startup_volume_db"], STARTUP_CEILING_DB)
                                  if speakers_db is None else speakers_db)
        self.headphones_db = _round(min(c["headphones"]["start_db"], STARTUP_CEILING_DB)
                                    if headphones_db is None else headphones_db)
        self.headphones = False
        self.muted = False
        self._hp_seen = False       # first plug-in after boot starts at the low start level
        self.speakers_db = self._clamp(self.speakers_db, False)
        self.headphones_db = self._clamp(self.headphones_db, True)

    # -- limits
    @property
    def output(self) -> str:
        return "headphones" if self.headphones else "speakers"

    def min_db(self) -> float:
        return self.cfg()["audio"]["min_volume_db"]

    def max_db(self, headphones: bool | None = None) -> float:
        hp = self.headphones if headphones is None else headphones
        c = self.cfg()
        top = c["audio"]["max_volume_db"]
        return min(top, c["headphones"]["volume_cap_db"], HEADPHONE_CEILING_DB) if hp else top

    def _clamp(self, db: float, headphones: bool) -> float:
        return max(self.min_db(), min(self.max_db(headphones), _round(db)))

    @property
    def db(self) -> float:
        return self.headphones_db if self.headphones else self.speakers_db

    # -- changes
    def set_db(self, db: float) -> float:
        value = self._clamp(db, self.headphones)
        if self.headphones:
            value = min(value, _round(self.headphones_db + HEADPHONE_MAX_RISE_DB))   # big jumps clamp
            self.headphones_db = value
        else:
            self.speakers_db = value
        return value

    def step(self, steps: float) -> float:
        step_db = self.cfg()["audio"]["volume_step_db"]
        delta = steps * step_db
        if delta > 0:                                     # safety: one call never raises the volume by more than STEP_UP_MAX_DB (or one configured step)
            delta = min(delta, max(STEP_UP_MAX_DB, step_db))
        return self.set_db(self.db + delta)

    def set_muted(self, on: bool) -> None:
        self.muted = bool(on)

    def on_headphones(self, plugged: bool) -> float:
        """Switch output. Returns the volume now in force."""
        if plugged == self.headphones:
            return self.db
        self.headphones = plugged
        if plugged and not self._hp_seen:
            self._hp_seen = True
            self.headphones_db = min(self.headphones_db, self.cfg()["headphones"]["start_db"], STARTUP_CEILING_DB)
        self.reclamp()
        return self.db

    def reclamp(self) -> None:
        """Call after max/cap settings change."""
        self.speakers_db = self._clamp(self.speakers_db, False)
        self.headphones_db = self._clamp(self.headphones_db, True)
