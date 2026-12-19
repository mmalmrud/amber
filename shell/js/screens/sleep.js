// NOW > SLEEP TIMER (impl-sleep): a sub-screen of NOW (route now/sleep). Five choices OFF / 15 / 30 / 60 / 90 MIN, the running one marked,
// the time left shown inline; BACK returns to NOW. The timer itself lives in the backend (state.sleep, command sleep.set).
import { store } from '../store.js';
import { h } from '../dom.js';
import { subhead } from './dsp.js';
import { t } from '../i18n.js';
import { sleepStatus } from './strip.js';

export const SLEEP_STEPS = [0, 15, 30, 60, 90];      // minutes; 0 = off

export function createSleep(ctx, items) {
  const fail = e => (ctx.fail || (() => {}))(e);
  const status = h('div', { class: 'sleepstat' }), head = subhead(ctx, items, t('SLEEP TIMER'));      // BACK first in the encoder order
  const btns = SLEEP_STEPS.map(m => {
    const go = () => ctx.cmd('sleep.set', { minutes: m }).catch(fail);
    const b = h('button', { class: 'btn big', 'data-min': String(m), onclick: go }, m ? t('{n} MIN', { n: m }) : t('OFF'));
    items.push({ el: b, kind: 'press', activate: go });
    return [m, b];
  });
  const el = h('div', { class: 'sleeppage' }, head, h('div', { class: 'stack' }, status,
    h('div', { class: 'seg sleepseg' }, ...btns.map(x => x[1])),
    h('div', { class: 'note' }, t('PLAYBACK PAUSES WHEN THE TIMER RUNS OUT · OFF CANCELS IT'))));
  function paint() {
    const m = store.state?.sleep?.minutes || 0;
    status.textContent = sleepStatus();
    for (const [v, b] of btns) { const on = v === m; b.classList.toggle('on', on); b.setAttribute('aria-pressed', on ? 'true' : 'false'); }
  }
  paint();
  const tm = setInterval(() => { if (!el.isConnected) return clearInterval(tm); paint(); }, 1000);
  el.paint = paint;
  return el;
}
