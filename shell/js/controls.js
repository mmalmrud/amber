// Generic "setting control" components driven by a schema entry.
import { store } from './store.js';
import { h, clamp, pct, blocks, labelFor, fmtValue, pretty } from './dom.js';

let ctl = { cmd: () => Promise.resolve() };
export const bindControls = c => { ctl = c; };

export function setValue(key, value) {
  store.setLocal(key, value);
  ctl.cmd('settings.set', { key, value }).catch(e => ctl.toast?.('ERR ' + e.message));
}
const decimals = s => (String(s).split('.')[1] || '').length;

// Returns a step function (delta in detents) for the setting.
export function stepper(key) {
  return d => {
    const sc = store.schemaFor(key) || {}, v = store.get(key);
    if (sc.type === 'bool') return setValue(key, !v);
    if (sc.type === 'enum') {
      const vals = sc.values || [], i = vals.indexOf(v);
      return setValue(key, vals[clamp((i < 0 ? 0 : i) + Math.sign(d), 0, vals.length - 1)]);
    }
    const step = sc.step || 1, lo = sc.min ?? -Infinity, hi = sc.max ?? Infinity;
    const n = clamp((v ?? 0) + Math.sign(d) * step, lo, hi);
    setValue(key, +n.toFixed(Math.max(decimals(step), 0)));
  };
}

// "LABEL      < value >" row (bool: whole row toggles). Pushes an encoder item into `items`.
export function settingRow(key, items, opts = {}) {
  const sc = store.schemaFor(key); if (!sc) return null;
  const v = store.get(key), step = stepper(key);
  const label = labelFor(key, sc);
  let row;
  if (sc.type === 'bool') {
    row = h('button', { class: 'row pad', onclick: () => step(1) }, h('span', { class: 'lbl' }, label), h('span', { class: v ? '' : 'd' }, v ? '[X] ON' : '[ ] OFF'));
    items.push({ el: row, kind: 'press', activate: () => step(1) });
  } else {
    const bar = sc.unit === '%' && sc.min != null ? blocks(pct(v, sc.min, sc.max), 6) + ' ' : '';
    row = h('div', { class: 'row' }, h('span', { class: 'lbl' + (opts.dim ? ' d' : '') }, label),
      h('span', { class: 'val' },
        h('button', { class: 'arr', 'aria-label': 'decrease', onclick: () => step(-1) }, '<'),
        h('span', { class: 'v' }, bar + fmtValue(sc, v)),
        h('button', { class: 'arr', 'aria-label': 'increase', onclick: () => step(1) }, '>')));
    items.push({ el: row, kind: 'edit', step });
  }
  row.dataset.key = key;
  return row;
}

// Segmented buttons for small enums (also bool).
export function segmented(key, items, labelOf = x => pretty(x)) {
  const sc = store.schemaFor(key); if (!sc) return null;
  const v = store.get(key);
  const wrap = h('div', { class: 'seg', 'data-key': key });
  const vals = sc.type === 'bool' ? [true, false] : sc.values || [];
  const name = sc.type === 'bool' ? x => (x ? 'ON' : 'OFF') : x => (sc.value_labels?.[x] ?? labelOf(x));
  vals.forEach(val => wrap.append(h('button', { class: 'btn' + (val === v ? ' on' : ''), onclick: () => setValue(key, val) }, String(name(val)).toUpperCase())));
  items.push({ el: wrap, kind: 'edit', step: stepper(key) });
  return wrap;
}

// Vertical slider used for EQ bands. get()/set(v) abstract list-vs-key storage.
export function bandSlider({ label, min, max, step, get, set, items, ui }) {
  const fill = h('i', { class: 'fill' }), val = h('div', { class: 'bv' });
  const bar = h('div', { class: 'bandbar' }, h('i', { class: 'mid' }), fill);
  const draw = v => {
    const half = 50, p = (clamp(v, min, max) - (min + max) / 2) / ((max - min) / 2) * half;
    fill.style.top = p >= 0 ? (50 - p) + '%' : '50%'; fill.style.bottom = p >= 0 ? '50%' : (50 + p) + '%';
    val.textContent = (v > 0 ? '+' : '') + (Math.round(v * 10) / 10);
  };
  const quant = v => +clamp(Math.round(v / step) * step, min, max).toFixed(decimals(step));
  let last = 0, timer;
  const fromY = ev => { const r = bar.getBoundingClientRect(), sc = r.height / bar.offsetHeight || 1; return quant(max - clamp((ev.clientY - r.top) / (r.height), 0, 1) * (max - min)); };
  // Drags send at most every 90 ms (about 11/s; the backend coalesces to 10/s) and always end with the final value:
  // the trailing send is flushed at once on pointer-up.
  let pending = null;
  const send = () => { clearTimeout(timer); timer = 0; if (pending === null) return; const v = pending; pending = null; last = performance.now(); set(v); };
  const apply = v => { draw(v); pending = v; clearTimeout(timer); const now = performance.now();
    if (now - last > 90) send(); else timer = setTimeout(send, 90 - (now - last)); };
  bar.addEventListener('pointerdown', ev => { ui.busy = true; bar.setPointerCapture(ev.pointerId); apply(fromY(ev)); });
  bar.addEventListener('pointermove', ev => { if (bar.hasPointerCapture(ev.pointerId)) apply(fromY(ev)); });
  const up = () => { send(); if (ui.busy) { ui.busy = false; ui.afterBusy?.(); } };
  bar.addEventListener('pointerup', up); bar.addEventListener('pointercancel', up);
  const v0 = get(); draw(v0 ?? 0);
  const el = h('div', { class: 'band' }, val, bar, h('div', { class: 'bandlab' }, label));
  items.push({ el, kind: 'edit', step: d => { const v = quant((get() ?? 0) + Math.sign(d) * step); draw(v); set(v); } });
  return el;
}
