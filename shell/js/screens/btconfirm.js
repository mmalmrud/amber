// Bluetooth pairing passkey (numeric comparison): when a phone pairs, the backend puts state.bluetooth.confirm = { addr, name, passkey, until }.
// A full-screen prompt on top of every screen (and the tab bar) shows the six digits with CONFIRM / REJECT; the user checks that the phone shows the
// same code. It clears itself when the backend drops the request (timeout, the phone cancels, answered elsewhere). No toast: the prompt is the message.
import { h, mmss } from '../dom.js';
import { focus } from '../focus.js';
import { t } from '../i18n.js';

let el = null, countEl = null, key = '', tick = 0, last = null, actx = null;

const left = c => Math.max(0, Math.ceil(c.until - Date.now() / 1000));
const fmt = pk => String(pk).replace(/^(\d{3})(\d{3})$/, '$1 $2');

function close() {
  clearInterval(tick); tick = 0;
  if (!el) return;
  el.remove(); el = countEl = null; key = '';
  focus.unlock(); focus.hide();
}

function open(c, ctx) {
  close(); actx = ctx;
  const answer = accept => { ctx.cmd('bt.pair_confirm', { accept }).catch(() => {}); close(); };       // a late tap (timed out / phone cancelled): the prompt is gone already, nothing to say (no toast)
  const no = h('button', { class: 'btn big', 'data-act': 'reject', onclick: () => answer(false) }, t('REJECT'));
  const ok = h('button', { class: 'btn big on', 'data-act': 'confirm', onclick: () => answer(true) }, t('CONFIRM'));
  countEl = h('div', { class: 'd btcount' });
  el = h('div', { class: 'confirm btconfirm', role: 'dialog' }, h('div', { class: 'box' },
    h('div', {}, t('PAIR WITH {name}?', { name: String(c.name || c.addr).toUpperCase() })),
    h('div', { class: 'btkey' }, fmt(c.passkey)),
    h('div', { class: 'd', style: 'font-size:var(--fs-m)' }, t('CONFIRM ONLY IF THE PHONE SHOWS THE SAME CODE')),
    countEl,
    h('div', { class: 'seg' }, no, ok)));
  document.getElementById('screen').append(el);
  key = c.passkey + '|' + c.addr;
  focus.lock([{ el: no, kind: 'press', activate: () => answer(false) }, { el: ok, kind: 'press', activate: () => answer(true) }]);
  focus.setIndex(0); focus.show();                 // the cursor starts on REJECT: accepting takes a deliberate turn and push
  const paint = () => { if (countEl && last) countEl.textContent = t('REFUSED IN {time} IF NOT ANSWERED', { time: mmss(left(last)) }); };
  paint(); tick = setInterval(paint, 1000);
}

export const btConfirm = {
  sync(s, ctx) {
    const c = s?.bluetooth?.confirm;
    last = c || null;
    if (!c) return close();
    if (!el || key !== c.passkey + '|' + c.addr) open(c, ctx);
  },
  relang() { if (el && last && actx) open(last, actx); },
};
