// Encoder turn-speed acceleration (UX2-16). Pure functions + a tiny stateful tracker; input.js applies them to real encoder events only
// (the keyboard fallback never accelerates). A slow turn (>= SLOW_MS between detents) is always exactly 1 step, as before.
export const SLOW_MS = 130;
// [dt below this many ms, multiplier]: first match wins; the last row catches everything faster.
export const LIST_CURVE = [[SLOW_MS, 1], [80, 2], [45, 5], [0, 10]];
export const VOL_UP_CURVE = [[SLOW_MS, 1], [70, 2], [0, 2]];       // upward is capped hard anyway (VOL_UP_MAX_DB)
export const VOL_DOWN_CURVE = [[SLOW_MS, 1], [70, 2], [40, 4], [0, 6]];
export const VOL_UP_MAX_DB = 2;                                    // safety: one encoder event never raises the volume by more than this
export const VOL_DOWN_MAX_DB = 6;

export function multiplier(dtMs, curve) {
  if (!(dtMs >= 0) || dtMs >= SLOW_MS) return 1;
  let m = 1;
  for (const [limit, mult] of curve) if (dtMs >= limit || limit === 0) { m = mult; break; }
  return m;
}
// Rows to move for a turn of `d` detents at dtMs between detents; lists shorter than 12 items never accelerate.
export function listSteps(d, dtMs, listLen) {
  const n = Math.abs(Math.round(d)); if (!n) return 0;
  const cap = Math.max(1, Math.floor(listLen / 6));
  return n * Math.min(multiplier(dtMs / n, LIST_CURVE), cap);
}
// Volume steps (always >= 1 per detent) for a turn: the dB per event is capped (up: VOL_UP_MAX_DB, down: VOL_DOWN_MAX_DB),
// but never below one configured step, so slow turns are exactly what they were.
export function volumeSteps(d, dtMs, stepDb) {
  const n = Math.abs(Math.round(d)); if (!n) return 0;
  const up = d > 0, sdb = stepDb > 0 ? stepDb : 1;
  const cap = Math.max(1, Math.floor((up ? VOL_UP_MAX_DB : VOL_DOWN_MAX_DB) / sdb + 1e-9));
  const per = Math.min(multiplier(dtMs / n, up ? VOL_UP_CURVE : VOL_DOWN_CURVE), cap);
  return Math.min(n * per, Math.max(cap, n));      // a batched event of n detents is never boosted past the cap either
}
// Gap since the previous encoder event in the same direction (Infinity after a reversal or the first event).
export function makeTracker(now = () => performance.now()) {
  let last = -Infinity, dir = 0;
  return d => {
    const t = now(), s = Math.sign(d);
    const dt = s === dir ? t - last : Infinity;
    last = t; dir = s;
    return dt;
  };
}
