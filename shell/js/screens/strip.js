// Home strip (F28): quick-access tiles that sit inline in SRC's top row after SEARCH (SRC mounts it inside .shead): the last played tracks
// (a tile switches back to that track's source and goes to NOW). The sleep timer itself lives in the backend (state.sleep,
// command sleep.set), so a shell reload loses nothing. It is set on NOW > SLEEP TIMER (sleep.js); the helpers below are shared.
import { store } from '../store.js';
import { h, mmss } from '../dom.js';
import { t } from '../i18n.js';

const KEY = 'amber.recent', MAX = 2;                 // the two last tracks fit next to the chip on 912 px
const SRC_NAME = { nas: 'NAS', spotify: 'SPOTIFY', youtube: 'YOUTUBE' };

// Seconds left on the sleep timer (counted down from the snapshot that carried it), or null when it is off.
export function sleepLeft() {
  const sl = store.state?.sleep;
  if (!sl || !sl.minutes) return null;
  return Math.max(0, sl.remaining_s - (performance.now() - store.stateAt) / 1000);
}
export const sleepStatus = () => { const l = sleepLeft(); return l == null ? t('SLEEP TIMER: OFF') : t('SLEEP {time}', { time: mmss(l) }); };

export function recents() {
  try { const l = JSON.parse(localStorage.getItem(KEY) || '[]'); return Array.isArray(l) ? l.filter(r => SRC_NAME[r?.source] && r.title) : []; } catch { return []; }
}
// Called by NOW on every state: remembers what plays (the panel's own localStorage; it is the kiosk's browser profile).
export function recordRecent(now) {
  if (!now || !SRC_NAME[now.source] || !now.title || !now.playing) return;
  const cur = recents();
  if (cur[0] && cur[0].source === now.source && cur[0].title === now.title) return;
  const l = [{ source: now.source, title: now.title, artist: now.artist || '' }, ...cur.filter(r => !(r.source === now.source && r.title === now.title))].slice(0, MAX);
  try { localStorage.setItem(KEY, JSON.stringify(l)); } catch { /* storage full or off: no recents */ }
}
// (The source name of a recent tile is drawn by CSS from data-s: it is a proper noun, and screens and tests that look for the SRC row by its text do not find a tile.)
// What the strip shows apart from the countdown: SRC folds this into its signature so the screen re-renders when it changes.
export const stripSig = () => JSON.stringify([recents()]);

export function createStrip(ctx, items) {
  const fail = e => (ctx.fail || (() => {}))(e);
  const el = h('div', { class: 'strip' });
  for (const r of recents()) {
    const go = () => { ctx.cmd('source.select', { source: r.source }).then(() => ctx.go('now'), fail); };
    const b = h('button', { class: 'stile', onclick: go }, h('span', { class: 'tl1', 'data-s': SRC_NAME[r.source] }), h('span', { class: 'tl2' }, String(r.title).toUpperCase()));
    items.push({ el: b, kind: 'press', activate: go });
    el.append(b);
  }
  return el;
}
