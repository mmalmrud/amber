// Generic "setting control" components driven by a schema entry.
import { store } from './store.js';
import { h, clamp, pct, labelFor, fmtValue, pretty } from './dom.js';
import { focus } from './focus.js';
import { t, tr, errText, onLang } from './i18n.js';

let ctl = { cmd: () => Promise.resolve() };
export const bindControls = c => { ctl = c; };

export function setValue(key, value) {
  store.setLocal(key, value);
  return ctl.cmd('settings.set', { key, value }).then(level => { noteApply(level); return level; }, e => { ctl.fail?.(e); });
}

// ---- RESTART NEEDED / REBOOT NEEDED: a setting with apply restart|reboot takes effect only after that. The banner stays (bottom of the
// content area, above everything) until its button is pressed; a reboot need supersedes a restart need. One helper for every screen.
// state.audio.pending ({key: {requested, running}} for every restart-level setting whose value differs from the running one) is the
// authority for RESTART NEEDED when the backend sends it: changing a value back clears the note. Without it (older backend) the note is sticky.
let needed = null, restartPend = false, bar = null, installNeeded = false, installing = false, sawApplying = false, installError = null;
export const applyNeeded = () => needed;
export function noteApply(level) {
  if (level === 'install') { installNeeded = true; drawBar(); return; }               // stored, but only the installer makes it so: a note and an APPLY button
  if (level !== 'restart' && level !== 'reboot') return;
  if (level === 'restart' && store.state?.audio?.pending !== undefined) return;     // the backend tracks it: the next state decides
  if (needed === 'reboot') return;
  needed = level; drawBar();
}
store.sub(k => {
  if (k !== 'state') return;
  const u = store.state?.update;
  if (installing) {                                                    // APPLY pressed: RESTARTING shows until the new backend is back; a failed install ends it here
    if (u?.status === 'applying') sawApplying = true;
    else if (sawApplying && u?.status === 'failed') { installing = false; installError = String(u.error || 'UNKNOWN ERROR'); store.setRestarting(false); drawBar(); return; }
  }
  const sp = store.state?.audio?.pending;
  if (sp !== undefined) {
    const rp = Object.keys(sp || {}).length > 0;
    if (rp !== restartPend) { restartPend = rp; drawBar(); }
  }
  const pend = store.state?.audio?.rate_pending;
  if (pend && !installNeeded && needed == null) { installNeeded = true; drawBar(); return; }          // a rate is pending (also after a panel reload or a failed install)
  if (installNeeded && store.state?.audio && !pend) { installNeeded = installing = false; installError = null; drawBar(); }
});
onLang(() => { if (bar) drawBar(); });                                 // the note and its button follow a language change
function drawBar() {
  bar?.remove(); bar = null;
  const need = needed || (restartPend ? 'restart' : null);
  if (!need && installNeeded) {
    const kids = [h('span', {}, installError ? t('INSTALL FAILED: {why}', { why: tr(installError).toUpperCase().slice(0, 90) }) : t('SAMPLE RATE CHANGE NEEDS INSTALL (NOT ACTIVE YET)')),
      h('button', { class: 'btn big tbtn', 'data-act': 'apply-install', onclick: () => confirmApply('install', t('APPLY')) }, t('APPLY'))];
    bar = h('div', { class: 'applybar' + (installError ? ' bad' : ''), 'data-need': 'install' }, ...kids);
    (document.getElementById('content') || document.body).append(bar); return;
  }
  if (!need) return;
  const lv = need, word = lv === 'reboot' ? t('REBOOT') : t('RESTART');
  const go = () => confirmApply(lv, word);
  bar = h('div', { class: 'applybar', 'data-need': lv }, h('span', {}, t('{what} NEEDED', { what: word })), h('button', { class: 'btn big tbtn', 'data-act': 'apply-' + lv, onclick: go }, t('{what} NOW', { what: word })));
  (document.getElementById('content') || document.body).append(bar);
}

// The banner button first opens a confirm sheet; only its confirm button sends the command. CANCEL sends nothing and keeps the banner.
let confirmEl = null;
function closeConfirm() { if (!confirmEl) return; const c = confirmEl; confirmEl = null; c.el.remove(); ctl.refresh?.(); focus.setIndex(c.idx); ctl.syncInput?.(); }
function confirmApply(lv, word) {
  if (confirmEl) return;
  const inst = lv === 'install';
  const run = inst ? () => {                                           // the installer on this checkout (no pull): the panel restarts when it is done
    closeConfirm(); installError = null; installing = true; sawApplying = false; store.setRestarting(true);
    ctl.cmd('update.install').catch(e => { installing = false; store.setRestarting(false); ctl.fail?.(e); });
  } : () => { closeConfirm(); bar?.remove(); bar = null; needed = null; store.setRestarting(true); ctl.cmd('system.' + lv).catch(e => { store.setRestarting(false); ctl.fail?.(e); }); };
  const cancel = h('button', { class: 'btn big sbtn', 'data-act': 'apply-cancel', onclick: closeConfirm }, t('CANCEL'));
  const ok = h('button', { class: 'btn big sbtn btok', 'data-act': 'apply-confirm', onclick: run }, word);
  const el = h('div', { class: 'sheetwrap', 'data-sheet': 'apply' }, h('div', { class: 'scrim', onclick: closeConfirm }),
    h('div', { class: 'sheet' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, inst ? t('APPLY SAMPLE RATE?') : t('{what} NOW?', { what: word }))), inst ? h('div', { class: 'd', 'data-role': 'apply-text' }, t('A SHORT DROPOUT, THEN THE PANEL RESTARTS')) : null, h('div', { class: 'sgrid' }, cancel, ok)));
  confirmEl = { el, idx: focus.index() };
  (document.getElementById('content') || document.body).append(el);
  focus.set([{ el: cancel, kind: 'press', activate: closeConfirm }, { el: ok, kind: 'press', activate: run }]); focus.setIndex(0); focus.show(); ctl.syncInput?.();
}

// ---- text entry for string settings. Rules come from the schema entry: min_len, max_len, pattern (regex source), values (enum-like list).
export function textProblem(sc, v) {
  const tv = String(v).trim();
  if (sc.min_len != null && tv.length < sc.min_len) return sc.min_len <= 1 ? t('TYPE A VALUE') : t('AT LEAST {n} CHARACTERS', { n: sc.min_len });
  if (sc.max_len != null && tv.length > sc.max_len) return t('AT MOST {n} CHARACTERS', { n: sc.max_len });
  if (sc.pattern && !new RegExp('^(?:' + sc.pattern + ')$').test(tv)) return t('CHARACTERS NOT ALLOWED');
  if (Array.isArray(sc.values) && !sc.values.includes(tv)) return t('NOT AN ALLOWED VALUE');
  return '';
}
let textSheet = null;
export function closeTextSheet() { if (textSheet) { const s = textSheet; textSheet = null; s.el.remove(); document.removeEventListener('click', s.tabs, true); ctl.refresh?.(); focus.setIndex(s.idx); ctl.syncInput?.(); } }
export function editText(key) {
  const sc = store.schemaFor(key); if (!sc || textSheet) return;
  const input = h('input', { class: 'sfield', type: 'text', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', 'aria-label': labelFor(key, sc), value: String(store.get(key) ?? '') });
  if (sc.max_len) input.maxLength = sc.max_len;
  const msg = h('div', { class: 'note smsg' }, '');
  const ok = h('button', { class: 'btn big sbtn btok', 'data-act': 'text-save' }, t('SAVE')), cancel = h('button', { class: 'btn big sbtn', 'data-act': 'text-cancel', onclick: closeTextSheet }, t('CANCEL'));
  const refresh = () => { const p = textProblem(sc, input.value); msg.textContent = p; msg.classList.toggle('bad', !!p); };
  const save = async () => {
    const p = textProblem(sc, input.value); if (p) { msg.textContent = p; msg.classList.add('bad'); return; }
    const v = input.value.trim();
    try { await ctl.cmd('settings.set', { key, value: v }); store.setLocal(key, v); input.blur(); closeTextSheet(); noteApply(sc.apply); }
    catch (e) { msg.textContent = errText(e, 60); msg.classList.add('bad'); }
  };
  ok.onclick = save;
  input.addEventListener('input', refresh);
  input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); save(); } else if (e.key === 'Escape') { e.preventDefault(); input.blur(); closeTextSheet(); } });
  const box = h('div', { class: 'sheet top' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, labelFor(key, sc).toUpperCase())), input, msg, h('div', { class: 'sgrid' }, cancel, ok));
  const el = h('div', { class: 'sheetwrap', 'data-sheet': 'text' }, h('div', { class: 'scrim', onclick: closeTextSheet }), box);
  const tabs = ev => { if (ev.target.closest?.('.tab')) closeTextSheet(); };
  textSheet = { el, tabs, idx: focus.index() };
  document.addEventListener('click', tabs, true);
  (document.getElementById('content') || document.body).append(el);
  const its = [{ el: cancel, kind: 'press', activate: closeTextSheet }, { el: ok, kind: 'press', activate: save }];
  focus.set(its); focus.setIndex(1); focus.show(); ctl.syncInput?.();
  refresh();
  setTimeout(() => { if (input.isConnected) { input.focus(); input.select(); } }, 60);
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

// Tap / drag bar for a numeric setting with a range on the full-width settings pages (`opts.wide`; the narrow two-column panels keep the arrows) (F34): the fill is the position between min and max, the value is written on it. The `< >` arrows
// next to it (and the encoder) do the fine steps. A drag sends at most every 90 ms and always ends with the final value; the screen is not rebuilt
// under the finger (ctl.ui.busy defers the re-render until the pointer is up).
function numBar(key, sc, v0) {
  const lo = sc.min, hi = sc.max, st = sc.step || 1, dec = decimals(st);
  const fill = h('i', { class: 'nfill' }), txt = h('span', { class: 'v' });
  const bar = h('div', { class: 'nbar', 'aria-label': labelFor(key, sc) }, fill, txt);
  const draw = v => { fill.style.width = pct(v, lo, hi) + '%'; txt.textContent = fmtValue(sc, v); };
  const fromX = ev => { const r = bar.getBoundingClientRect(); return +clamp(Math.round((lo + clamp((ev.clientX - r.left) / r.width, 0, 1) * (hi - lo)) / st) * st, lo, hi).toFixed(dec); };
  let pending = null, last = 0, timer = 0;
  const send = () => { clearTimeout(timer); timer = 0; if (pending === null) return; const v = pending; pending = null; last = performance.now(); setValue(key, v); };
  const apply = v => { draw(v); pending = v; const now = performance.now(); clearTimeout(timer); if (now - last > 90) send(); else timer = setTimeout(send, 90 - (now - last)); };
  bar.addEventListener('pointerdown', ev => { if (ctl.ui) ctl.ui.busy = true; bar.setPointerCapture(ev.pointerId); apply(fromX(ev)); });
  bar.addEventListener('pointermove', ev => { if (bar.hasPointerCapture(ev.pointerId)) apply(fromX(ev)); });
  const up = () => { send(); if (ctl.ui?.busy) ctl.ui.busy = false; };
  bar.addEventListener('pointerup', up); bar.addEventListener('pointercancel', up);
  draw(v0);
  return bar;
}

// A setting row, by type: bool = whole row toggles; string = text sheet; enum of up to SEG_MAX choices = segmented buttons in the row (every choice
// visible, one tap); else "LABEL  < value >" with 72x56 arrows. A schema `note` (the explanation the label used to carry) goes under the row.
const SEG_MAX = 4;
// Segments only when the choices fit the row: short names anywhere, long ones (AMBER DUOTONE ...) only on a full-width page (`opts.wide`).
const segFits = (sc, wide) => { const n = (sc.values || []).reduce((a, x) => a + fmtValue(sc, x).length, 0); return n <= (wide ? 48 : 24); };
export function settingRow(key, items, opts = {}) {
  const sc = store.schemaFor(key); if (!sc) return null;
  const v = store.get(key), step = stepper(key);
  const label = labelFor(key, sc);
  let row;
  if (sc.type === 'bool') {
    row = h('button', { class: 'row pad', onclick: () => step(1) }, h('span', { class: 'lbl' }, label), h('span', { class: v ? '' : 'd' }, v ? '[X] ' + t('ON') : '[ ] ' + t('OFF')));
    items.push({ el: row, kind: 'press', activate: () => step(1) });
  } else if (sc.type === 'string') {
    row = h('button', { class: 'row pad', 'data-edit': 'text', onclick: () => editText(key) }, h('span', { class: 'lbl' + (opts.dim ? ' d' : '') }, label), h('span', { class: 'v' }, String(v ?? '').toUpperCase() || '-'));
    items.push({ el: row, kind: 'press', activate: () => editText(key) });
  } else if (sc.type === 'enum' && (sc.values || []).length <= SEG_MAX && segFits(sc, opts.wide)) {
    const seg = h('div', { class: 'seg' }, (sc.values || []).map(val => h('button', { class: 'btn' + (val === v ? ' on' : ''), 'data-val': String(val), onclick: () => setValue(key, val) }, fmtValue(sc, val))));
    row = h('div', { class: 'row sr' }, h('span', { class: 'lbl' + (opts.dim ? ' d' : '') }, label), seg);
    items.push({ el: row, kind: 'edit', step });
  } else {
    const slider = opts.wide && (sc.type === 'number' || sc.type === 'int') && Number.isFinite(sc.min) && Number.isFinite(sc.max) && sc.max > sc.min && typeof v === 'number';
    row = h('div', { class: 'row' }, h('span', { class: 'lbl' + (opts.dim ? ' d' : '') }, label),
      h('span', { class: 'val' },
        h('button', { class: 'arr', 'aria-label': 'decrease', onclick: () => step(-1) }, '<'),
        slider ? numBar(key, sc, v) : h('span', { class: 'v' }, fmtValue(sc, v)),
        h('button', { class: 'arr', 'aria-label': 'increase', onclick: () => step(1) }, '>')));
    items.push({ el: row, kind: 'edit', step });
  }
  row.dataset.key = key;
  return sc.note ? h('div', { class: 'sitem' }, row, h('div', { class: 'note' }, t(String(sc.note)).toUpperCase())) : row;
}

// Segmented buttons for small enums (also bool).
export function segmented(key, items, labelOf = x => t(pretty(x))) {
  const sc = store.schemaFor(key); if (!sc) return null;
  const v = store.get(key);
  const wrap = h('div', { class: 'seg', 'data-key': key });
  const vals = sc.type === 'bool' ? [true, false] : sc.values || [];
  const name = sc.type === 'bool' ? x => (x ? t('ON') : t('OFF')) : x => (sc.value_labels?.[x] != null ? t(String(sc.value_labels[x])) : labelOf(x));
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
