// The one confirmation component (UX2-19): a centred page with a title, an optional text, and two buttons in a fixed order. The safe button
// (CANCEL, outlined) is on the left and holds the focus first; the action (the verb of what happens, solid) is on the right. Used as a route page
// (update / system confirms), as an overlay inside a view's sheet slot (FORGET, DELETE, network DISCONNECT ...) and by the BT passkey prompt.
import { h } from './dom.js';
import { t } from './i18n.js';

// The button pair. `noAct` / `okAct` are the data-act hooks; returns the two elements and the focus items in ring order (safe button first).
export function confirmButtons(noLabel, okLabel, onNo, onOk, noAct = 'cancel', okAct = 'confirm', sheet = false) {
  const x = sheet ? ' sbtn' : '';                     // the light pattern (a bottom sheet) sizes the same pair for the sheet grid
  const no = h('button', { class: 'btn big' + x, 'data-act': noAct, onclick: onNo }, noLabel);
  const ok = h('button', { class: 'btn big on' + x + (sheet ? ' btok' : ''), 'data-act': okAct, onclick: onOk }, okLabel);
  return { no, ok, items: [{ el: no, kind: 'press', activate: onNo }, { el: ok, kind: 'press', activate: onOk }] };
}

// opts: { title, text, label (the action verb), onCancel, onOk, cls (extra class), cancelLabel }. Returns { el, items }.
export function confirmBox(opts) {
  const { no, ok, items } = confirmButtons(opts.cancelLabel || t('CANCEL'), opts.label, opts.onCancel, opts.onOk, 'cancel', opts.okAct || 'confirm');
  const el = h('div', { class: 'confirm ' + (opts.cls || '') }, h('div', { class: 'box' }, h('div', {}, opts.title),
    opts.text ? h('div', { class: 'd', style: 'font-size:var(--fs-m)' }, opts.text) : null, h('div', { class: 'seg' }, no, ok)));
  return { el, items };
}
