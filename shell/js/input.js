// Touch wake-swallowing, encoder (events + keyboard fallback) and input.grab handling.
import { store } from './store.js';
import { focus } from './focus.js';
import { isOff } from './fx.js';

export function setupInput(ctx) {
  let swallow = false, grabbed = false;

  // While the display is off the first touch only wakes it and never reaches buttons.
  const power = () => store.state?.display?.power || 'on';
  addEventListener('pointerdown', e => {
    if (power() === 'on') return;
    ctx.cmd('display.wake').catch(() => {});
    if (isOff()) { swallow = true; e.stopPropagation(); e.preventDefault(); }
  }, true);
  for (const t of ['pointerup', 'click', 'pointermove', 'mousedown', 'mouseup', 'touchstart'])
    addEventListener(t, e => { if (swallow) { e.stopPropagation(); e.preventDefault(); if (t === 'click' || t === 'pointerup') swallow = false; } }, true);
  addEventListener('pointerdown', () => focus.hide());

  const onDelta = d => {
    if (!Math.round(d)) return;
    if (grabbed && focus.has()) { for (let i = 0; i < Math.abs(d); i++) focus.delta(Math.sign(d)); }
    else ctx.cmd('volume.step', { steps: Math.sign(d) * Math.abs(Math.round(d)) }).catch(() => {});
  };
  const onPush = () => { if (grabbed && focus.has()) focus.push(); else ctx.cmd('transport.toggle').catch(() => {}); };

  store.onEvent((name, data) => {
    if (name === 'encoder') onDelta(data.delta);
    else if (name === 'encoder_push') onPush();
    else if (name === 'encoder_long') ctx.longpress();
    else if (name === 'home') ctx.home();
  });

  addEventListener('keydown', e => {
    if (e.target?.tagName === 'INPUT' || e.target?.tagName === 'TEXTAREA') return;   // typing (search field): keys are text
    const k = e.key;
    if (k === 'ArrowRight') onDelta(1);
    else if (k === 'ArrowLeft') onDelta(-1);
    else if (k === 'ArrowDown') onDelta(grabbed ? 1 : -1);
    else if (k === 'ArrowUp') onDelta(grabbed ? -1 : 1);
    else if (k === 'Enter') onPush();
    else if (k === 'Escape') ctx.home();
    else if (k === 'Backspace') ctx.back();
    else return;
    e.preventDefault();
  });

  return {
    sync() {                         // grab the encoder whenever the screen has focusable items
      const want = focus.has();
      if (want !== grabbed) { grabbed = want; ctx.cmd('input.grab', { on: want }).catch(() => {}); }
    },
    resend() { if (grabbed) ctx.cmd('input.grab', { on: true }).catch(() => {}); },
  };
}
