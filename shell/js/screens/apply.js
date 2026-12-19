// The apply sub-menu: every setting with an apply level other than `live` (restart, install, reboot) opens this page instead of changing in place.
// Choosing a value here changes nothing; APPLY saves it and applies it (restart: the existing backend restart; install: update.install;
// reboot: the existing reboot), RETURN goes back without writing anything. The running value (state.audio.running) is marked.
import { store } from '../store.js';
import { focus } from '../focus.js';
import { h, fmtValue, labelFor, clamp } from '../dom.js';
import { subhead } from './dsp.js';
import { textProblem } from '../controls.js';
import { t, tr, N_ } from '../i18n.js';

let ctx = null;
// the SYS page an apply page was opened from: its crumb (SYS > UPDATE > OS), the same words as the SYS menu rows
const PARENT = { audio: N_('AUDIO SETTINGS'), display: N_('DISPLAY & IDLE'), update: N_('UPDATE'), outputs: N_('OUTPUTS'), network: N_('NETWORK'), room: N_('ROOM CORRECTION'), system: N_('SYSTEM INFO') };
let cur = null;                                   // { key, draft, origin: {tab, sub}, busy, installing, sawApplying, err }
let unsub = null;

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
export const isApply = sub => (sub || '').startsWith('apply:');
export const applyKey = sub => String(sub).slice(6);
export const needsApply = key => { const sc = store.schemaFor(key); return !!sc && !!sc.apply && sc.apply !== 'live'; };
const runningOf = key => { const r = store.state?.audio?.running; return r && key in r ? r[key] : store.get(key); };

export function openApply(key) {
  if (!ctx || !needsApply(key)) return;
  cur = { key, draft: store.get(key), origin: { tab: ctx.route.tab, sub: ctx.route.sub }, busy: false, installing: false, sawApplying: false, err: null };
  ctx.go('sys', 'apply:' + key);
}
function ret() { if (cur?.busy) return; const o = cur?.origin || { tab: 'sys', sub: null }; cur = null; ctx.go(o.tab, o.sub); }
function textFor(lv) {
  return lv === 'reboot' ? t('APPLYING SAVES THE CHOICE AND REBOOTS THE PI: THE PANEL IS BACK IN ABOUT A MINUTE')
    : lv === 'install' ? t('APPLYING SAVES THE RATE AND RESTARTS THE AUDIO: A SHORT DROPOUT, THEN THE PANEL RESTARTS')
      : t('APPLYING SAVES THE CHOICE AND RESTARTS AMBER: A SHORT DROPOUT, THEN THE PANEL RESTARTS');
}
function onState() {
  if (!cur?.busy) return;
  const u = store.state?.update;
  if (cur.installing) {
    if (u?.status === 'applying') cur.sawApplying = true;
    else if (cur.sawApplying && u?.status === 'failed') { cur.busy = cur.installing = false; cur.err = String(u.error || 'UNKNOWN ERROR'); store.setRestarting(false); ctx.refresh(); return; }
    else if (cur.sawApplying) { store.setRestarting(false); done(); return; }      // the install finished and this backend stayed up
  }
  if (!store.restarting && !cur.installing) done();                                // the new backend answered
  else if (!store.restarting && cur.installing && cur.sawApplying) done();
}
function done() { if (!cur) return; cur.busy = cur.installing = false; ret(); }

async function apply() {
  if (!cur || cur.busy) return;
  const { key } = cur, sc = store.schemaFor(key), lv = sc.apply, draft = cur.draft;
  cur.busy = true; cur.err = null; cur.sawApplying = false;
  store.setRestarting(true);
  try {
    if (!same(draft, store.get(key))) { await ctx.cmd('settings.set', { key, value: draft }); store.setLocal(key, draft); }
    if (lv === 'install') { cur.installing = true; await ctx.cmd('update.install'); }
    else await ctx.cmd(lv === 'reboot' ? 'system.reboot' : 'system.restart');
  } catch (e) { if (cur) { cur.busy = cur.installing = false; } store.setRestarting(false); ctx.fail?.(e); }
}

function choices(key, sc) {
  if (sc.type === 'bool') return [true, false];
  if (sc.type === 'enum') return sc.values || [];
  return null;
}
export function createApply(c) {
  ctx = c;
  return {
    sig: () => store.state ? JSON.stringify([cur?.key, store.state.audio?.running, cur?.busy, cur?.err, store.settings.values]) : '',
    leave() { unsub?.(); unsub = null; },
    parent: () => (cur?.origin?.tab === 'sys' ? cur.origin.sub : null),
    build(items) {
      unsub?.(); unsub = store.sub(k => { if (k === 'state') onState(); });
      const sub = ctx.route.sub, key = applyKey(sub), sc = store.schemaFor(key);
      if (!sc || !needsApply(key)) return h('div', {}, subhead(ctx, items, []));
      if (!cur || cur.key !== key) cur = { key, draft: store.get(key), origin: { tab: 'sys', sub: null }, busy: false, installing: false, sawApplying: false, err: null };
      const head = subhead(ctx, items, [...(PARENT[cur.origin.sub] ? [t(PARENT[cur.origin.sub])] : []), labelFor(key, sc)], ret);
      const run = runningOf(key), list = choices(key, sc);
      const nameOf = v => fmtValue(sc, v), dr = () => cur.draft;
      let body, paint;
      if (list) {
        const btns = list.map(v => h('button', { class: 'btn', 'data-val': String(v), onclick: () => pick(v) }, nameOf(v)));
        paint = () => btns.forEach((b, i) => b.classList.toggle('on', same(list[i], dr())));
        const seg = h('div', { class: 'seg' }, btns);
        body = h('div', { class: 'row sr', 'data-role': 'choices', 'aria-label': labelFor(key, sc) }, seg);       // the crumb names the setting: no repeated label here
        items.push({ el: body, kind: 'edit', step: d => { const i = list.findIndex(v => same(v, dr())); pick(list[clamp((i < 0 ? 0 : i) + Math.sign(d), 0, list.length - 1)]); } });
      } else if (sc.type === 'string') {                              // a text field: only the draft changes, nothing is written until APPLY
        const input = h('input', { class: 'sfield', type: 'text', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', 'aria-label': labelFor(key, sc), value: String(dr() ?? '') });
        if (sc.max_len) input.maxLength = sc.max_len;
        input.addEventListener('input', () => { if (!cur.busy) { cur.draft = input.value.trim(); cur.err = null; ok.classList.toggle('dis', !canApply()); } });
        paint = () => {};
        body = h('div', { class: 'row', 'data-role': 'choices' }, input);
        items.push({ el: body, kind: 'press', activate: () => input.focus() });
      } else {
        const step = sc.step || 1, lo = sc.min ?? -Infinity, hi = sc.max ?? Infinity, dec = (String(step).split('.')[1] || '').length;
        const val = h('span', { class: 'v' }, '');
        const nudge = d => typeof dr() === 'number' && pick(+clamp((dr() ?? 0) + Math.sign(d) * step, lo, hi).toFixed(dec));
        paint = () => { val.textContent = nameOf(dr()); };
        body = h('div', { class: 'row', 'data-role': 'choices' },
          h('span', { class: 'val' }, h('button', { class: 'arr', 'aria-label': 'decrease', onclick: () => nudge(-1) }, '<'), val, h('button', { class: 'arr', 'aria-label': 'increase', onclick: () => nudge(1) }, '>')));
        items.push({ el: body, kind: 'edit', step: nudge });
      }
      const runRow = h('div', { class: 'runnow', 'data-role': 'running' }, h('span', {}, t('RUNNING NOW')), h('span', { class: 'v' }, nameOf(run)));      // a flat info line, not a control
      const ret_ = h('button', { class: 'btn big sbtn', 'data-act': 'apply-return', onclick: ret }, t('RETURN'));
      const ok = h('button', { class: 'btn big sbtn btok', 'data-act': 'apply-go', onclick: () => canApply() && apply() }, t('APPLY'));
      const canApply = () => !cur.busy && !(sc.type === 'string' && textProblem(sc, dr() ?? '')) && (!same(dr(), run) || !same(dr(), store.get(key)));
      function pick(v) { if (cur.busy) return; cur.draft = v; cur.err = null; paint(); ok.classList.toggle('dis', !canApply()); }
      paint(); ok.classList.toggle('dis', !canApply());
      items.push({ el: ret_, kind: 'press', activate: ret }, { el: ok, kind: 'press', activate: () => canApply() && apply() });
      if (!cur.focused) { cur.focused = true; queueMicrotask(() => focus.setIndex(1)); }          // first focus: the current value (item 0 is BACK), not RETURN
      return h('div', { class: 'scroll applymenu' }, head, h('div', { class: 'stack' }, body), runRow,
        h('div', { class: 'note', 'data-role': 'apply-text' }, textFor(sc.apply)),
        cur.err ? h('div', { class: 'note bad', 'data-role': 'apply-error' }, t('INSTALL FAILED: {why}', { why: tr(cur.err).toUpperCase().slice(0, 90) })) : null,
        h('div', { class: 'sgrid' }, ret_, ok));
    },
  };
}
