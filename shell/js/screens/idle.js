// DISPLAY & IDLE: the idle group. Three timers must run in order, dim < screen off < standby (0 = never, not part of the order); changing one pushes
// the others on (a later timer moves to the next longer step, an earlier one to the next shorter step, or to never when no step fits).
// The BLANK SCREEN setting is shown as what it does: AT SCREEN OFF: STAY DIM | GO BLACK (the HDMI signal is cut).
import { store } from '../store.js';
import { h } from '../dom.js';
import { settingRow, setValue } from '../controls.js';
import { t } from '../i18n.js';

const K = { dim: 'display.dim_after_min', off: 'display.off_after_min', stby: 'display.standby_after_min' };
const ORDER = [K.dim, K.off, K.stby];
const valuesOf = k => store.schemaFor(k)?.values || [];
let prev = null, unsub = null, busy = false;

// Pure: given the current values and the key that just changed -> the values with the order restored.
export function orderFix(vals, changed, valuesFor) {
  const out = { ...vals }, ci = ORDER.indexOf(changed);
  if (ci < 0) return out;
  const longer = (k, than) => valuesFor(k).filter(v => v > than).sort((a, b) => a - b)[0] ?? 0;
  const shorter = (k, than) => valuesFor(k).filter(v => v > 0 && v < than).sort((a, b) => b - a)[0] ?? 0;
  if (out[changed] === 0) return out;
  for (let i = ci + 1; i < ORDER.length; i++) { const k = ORDER[i], p = out[ORDER[i - 1]]; if (out[k] && p && out[k] <= p) out[k] = longer(k, p); }
  for (let i = ci - 1; i >= 0; i--) { const k = ORDER[i], n = out[ORDER[i + 1]]; if (out[k] && n && out[k] >= n) out[k] = shorter(k, n); }
  return out;
}

// While the page is open, any change of one of the three timers (touch, encoder, backend) restores the order.
function watch() {
  if (unsub) return;
  prev = Object.fromEntries(ORDER.map(k => [k, store.get(k)]));
  unsub = store.sub(() => {
    if (busy || !document.querySelector('[data-idle-group]')) return;
    const now = Object.fromEntries(ORDER.map(k => [k, store.get(k)])), changed = ORDER.find(k => now[k] !== prev[k]);
    prev = now;
    if (!changed) return;
    const fixed = orderFix(now, changed, valuesOf);
    busy = true;
    try { for (const k of ORDER) if (fixed[k] !== now[k]) { prev[k] = fixed[k]; setValue(k, fixed[k]); } }
    finally { busy = false; }
  });
}

export function idleGroup(items) {
  watch();
  const rows = k => settingRow(k, items, { wide: true });
  const blank = settingRow('display.blank_mode', items, { wide: true });
  const brow = blank?.classList?.contains('row') ? blank : blank?.querySelector('.row');
  if (brow) {
    brow.querySelector('.lbl').textContent = t('AT SCREEN OFF');
    brow.querySelectorAll('[data-val]').forEach(b => { b.textContent = b.dataset.val === 'dim' ? t('STAY DIM') : t('GO BLACK'); });
  }
  const sub = blank && blank !== brow ? blank.querySelector('.note') : null;
  sub?.remove();
  return h('div', { class: 'grp', 'data-idle-group': '1' }, h('div', { class: 'lab' }, t('WHEN IDLE')),
    h('div', { class: 'stack' }, rows(K.dim), rows('display.dim_level'), brow ? h('div', { class: 'sitem' }, brow, h('div', { class: 'note', 'data-role': 'blank-note' }, t('STAY DIM: THE PANEL KEEPS THE DIM LEVEL AND WAKES AT ONCE · GO BLACK: THE HDMI SIGNAL IS CUT'))) : null,
      rows(K.off), rows(K.stby)),
    h('div', { class: 'note', 'data-role': 'idle-order' }, t('DIM, SCREEN OFF AND STANDBY RUN IN THAT ORDER: CHANGING ONE MOVES THE OTHERS · NEVER MEANS NO LIMIT')));
}
