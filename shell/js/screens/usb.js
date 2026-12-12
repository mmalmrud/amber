// SRC > USB: the analog inputs of connected USB capture cards (sub 'usb': the list; sub 'usb:edit': per-input trim / auto-switch and
// the shared signal threshold). Playing an input routes it through Amber's normal chain (backend/usbin.py); NOW shows the level.
import { store } from '../store.js';
import { h, clamp } from '../dom.js';
import { subhead } from './dsp.js';
import { settingRow } from '../controls.js';

export const NO_INPUTS = 'NO USB AUDIO INPUTS';
export const usbInputs = s => s?.usb?.inputs || [];
const STATE_TXT = { playing: 'PLAYING', available: 'AVAILABLE', busy: 'IN USE BY ROOM CORRECTION' };

// the SRC row's subtitle: why it is greyed, what plays, or how many inputs there are
export function usbSummary(s) {
  const n = usbInputs(s).length;
  if (!n) return NO_INPUTS;
  const p = usbInputs(s).find(i => i.state === 'playing');
  return p ? 'PLAYING: ' + String(p.name).toUpperCase() : n + (n === 1 ? ' INPUT' : ' INPUTS');
}
export const usbSig = s => JSON.stringify([usbInputs(s), s?.usb?.state, s?.usb?.error]);

const fail = (ctx, e) => ctx.note('ERR ' + String(e.message || e).toUpperCase().slice(0, 50));

// SRC / USB: one row per capture card input; tapping plays it (and shows NOW)
export function usbList(ctx, items) {
  const rows = usbInputs(store.state).map(i => {
    const busy = i.state === 'busy', on = i.state === 'playing';
    const pick = () => {
      if (busy) return ctx.note('ROOM CORRECTION HAS THIS INPUT · FINISH IT FIRST');
      ctx.cmd('usb.play', { device: i.id }).then(() => ctx.go('now')).catch(e => fail(ctx, e));
    };
    const row = h('button', { class: 'row' + (busy ? ' d' : ''), 'data-input': i.id, onclick: pick },
      h('span', {}, (on ? '> ' : '  ') + String(i.name).toUpperCase()), h('small', {}, STATE_TXT[i.state] || String(i.state).toUpperCase()));
    items.push({ el: row, kind: 'press', activate: pick });
    return h('div', { class: 'srow' + (on ? ' on' : '') }, row);
  });
  return h('div', {}, subhead(ctx, items, 'SRC / USB'),
    h('div', { class: 'src stack' }, ...(rows.length ? rows : [h('div', { class: 'note', 'data-row': 'none' }, NO_INPUTS)]),
      store.state?.usb?.error ? h('div', { class: 'errline' }, store.state.usb.error) : null));
}

// SRC / USB SETTINGS (EDIT): trim and auto-switch of every input, then the shared threshold and hold time
export function usbSettings(ctx, items, title = 'SRC / USB SETTINGS') {
  const set = (id, patch) => ctx.cmd('usb.set_input', { device: id, ...patch }).catch(e => fail(ctx, e));
  const blocks = [];
  usbInputs(store.state).forEach(i => {
    const step = d => set(i.id, { trim_db: clamp(+(i.trim_db + Math.sign(d) * 0.5).toFixed(1), -12, 12) });
    const trim = h('div', { class: 'row', 'data-row': 'trim:' + i.id }, h('span', { class: 'lbl' }, 'TRIM'),
      h('span', { class: 'val' },
        h('button', { class: 'arr', 'aria-label': 'decrease', onclick: () => step(-1) }, '<'),
        h('span', { class: 'v' }, (i.trim_db > 0 ? '+' : '') + i.trim_db + ' dB'),
        h('button', { class: 'arr', 'aria-label': 'increase', onclick: () => step(1) }, '>')));
    items.push({ el: trim, kind: 'edit', step });
    const tog = () => set(i.id, { auto_switch: !i.auto_switch });
    const auto = h('button', { class: 'row pad', 'data-row': 'auto:' + i.id, onclick: tog },
      h('span', { class: 'lbl' }, 'SWITCH TO IT ON SIGNAL'), h('span', { class: i.auto_switch ? '' : 'd' }, i.auto_switch ? '[X] ON' : '[ ] OFF'));
    items.push({ el: auto, kind: 'press', activate: tog });
    blocks.push(h('div', { class: 'row tall pad d', 'data-row': 'name:' + i.id }, String(i.name).toUpperCase()), trim, auto);
  });
  if (!blocks.length) blocks.push(h('div', { class: 'note', 'data-row': 'none' }, NO_INPUTS));
  return h('div', {}, subhead(ctx, items, title),
    h('div', { class: 'stack' }, ...blocks, settingRow('usb.auto_threshold_db', items), settingRow('usb.auto_hold_s', items),
      h('div', { class: 'note' }, 'TRIM IS A PLAYBACK GAIN (THE NOW LEVEL SHOWS IT) · SWITCH ON SIGNAL (OFF BY DEFAULT) LISTENS TO THE INPUT AND TAKES OVER WHEN THE RAW INPUT LEVEL, BEFORE TRIM, STAYS ABOVE THE THRESHOLD FOR THE HOLD TIME AND NOTHING ELSE IS PLAYING · ROOM CORRECTION AND A USB INPUT CANNOT USE ONE CARD AT THE SAME TIME')));
}
