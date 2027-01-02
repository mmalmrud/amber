// Touch wake-swallowing, encoder (events + keyboard fallback) and input.grab handling.
import { store } from './store.js';
import { focus } from './focus.js';
import { isOff } from './fx.js';
import { listSteps, volumeSteps, makeTracker } from './accel.js';

export function setupInput(ctx) {
  let swallow = false, grabbed = false, lastWake = -1e9;

  // While the display is off the first touch only wakes it and never reaches buttons.
  const power = () => store.state?.display?.power || 'on';
  addEventListener('pointerdown', e => {
    if (power() === 'on') return;
    lastWake = performance.now();                     // dim/off: wake at once, never throttled
    ctx.cmd('display.wake').catch(() => {});
    if (isOff()) { swallow = true; e.stopPropagation(); e.preventDefault(); }
  }, true);
  for (const t of ['pointerup', 'click', 'pointermove', 'mousedown', 'mouseup', 'touchstart'])
    addEventListener(t, e => { if (swallow) { e.stopPropagation(); e.preventDefault(); if (t === 'click' || t === 'pointerup') swallow = false; } }, true);
  addEventListener('pointerdown', () => focus.hide());       // a touch ends NAV

  // Every interaction restarts the backend's dim/sleep timers (it only sees commands): at most one message a second.
  let pressed = false;
  const activity = () => {
    const now = performance.now();
    if (now - lastWake < 1000) return;
    lastWake = now;
    ctx.cmd('display.wake').catch(() => {});
  };
  addEventListener('pointerdown', () => { pressed = true; activity(); }, true);
  addEventListener('mousedown', () => { pressed = true; activity(); }, true);      // scroll bar drags
  for (const t of ['pointerup', 'pointercancel', 'mouseup', 'touchend']) addEventListener(t, () => { pressed = false; }, true);
  for (const t of ['wheel', 'keydown', 'touchstart', 'touchmove']) addEventListener(t, activity, { capture: true, passive: true });
  addEventListener('pointermove', () => { if (pressed) activity(); }, true);       // a drag
  addEventListener('scroll', () => { if (pressed) activity(); }, true);            // not content scrolling by itself

  // Knob model (docs/ARCHITECTURE.md "Encoder"): VOL = turn is volume, push is play/pause on NOW and enters NAV on any other screen with a list;
  // NAV (focus.nav()) = turn moves the cursor, push activates. On NOW itself a long-press (home would be a no-op there) enters NAV.
  const onNow = () => ctx.route.tab === 'now' && !ctx.route.sub;
  // UX2-44: display.encoder_nav off = the knob is a plain remote: turn = volume, push = play/pause, long push = standby; no NAV, cursor, letter jump or double push.
  const navOn = () => store.get('display.encoder_nav') !== false;
  focus.setAllowed(navOn);
  let wokeAt = -1e9;                                                  // input that only woke the panel (dim / off / standby) does nothing else
  const sleeping = () => power() !== 'on' || performance.now() - wokeAt < 600;
  const volume = d => ctx.cmd('volume.step', { steps: Math.sign(d) * Math.abs(Math.round(d)) }).catch(e => ctx.fail?.(e));
  const gap = makeTracker();
  const stepDb = () => Number(store.get('audio.volume_step_db')) || 1;
  // `fast`: a real encoder event (accelerated by turn speed); the keyboard fallback passes false and always moves one step.
  const onDelta = (d, fast = false) => {
    if (!Math.round(d)) return;
    lastPush = -1e9;
    const dt = fast ? gap(d) : 0;
    if (!navOn()) { if (focus.nav()) focus.hide(); volume(fast ? Math.sign(d) * volumeSteps(d, dt, stepDb()) : d); return; }
    if (focus.letter()) focus.letterStep(Math.sign(d));
    else if (focus.nav()) focus.delta(Math.sign(d), fast && focus.accelOk() ? listSteps(d, dt, focus.count()) : Math.abs(Math.round(d)));
    else volume(fast ? Math.sign(d) * volumeSteps(d, dt, stepDb()) : d);
  };
  // Double push (two pushes within DOUBLE_MS, only where a single push is not play/pause: in NAV or on a screen with items; not while editing) = BACK, one level up: the fast way out of a long path.
  const DOUBLE_MS = 250;
  let lastPush = -1e9;                                       // a turn or a hold between two pushes makes them two single pushes
  const onPush = () => {
    if (!navOn()) { if (focus.nav()) focus.hide(); if (!sleeping()) ctx.cmd('transport.toggle').catch(e => ctx.fail?.(e)); return; }
    const now = performance.now(), dbl = now - lastPush < DOUBLE_MS && (focus.nav() || (focus.has() && !onNow())) && !focus.editing() && !focus.letter();   // off where a single push is transport
    lastPush = dbl ? -1e9 : now;
    if (dbl) { ctx.back(); return; }
    if (focus.letter()) focus.endLetter();                   // push settles on the letter's row
    else if (focus.nav()) focus.push();
    else if (focus.has() && !onNow()) focus.enterNav();
    else ctx.cmd('transport.toggle').catch(e => ctx.fail?.(e));
  };
  const onLong = () => {
    lastPush = -1e9;
    if (!navOn()) { if (focus.nav()) focus.hide(); if (!sleeping()) ctx.cmd('display.standby').catch(e => ctx.fail?.(e)); return; }
    if (focus.startLetter()) return;                         // held push in a long list: jump by first letter (a second hold leaves it and goes back as usual)
    if (focus.letter()) focus.endLetter();
    if (onNow() && !focus.nav()) focus.enterNav();
    else { if (focus.nav() && onNow()) focus.exitNav(); ctx.longpress(); }
  };

  store.onEvent((name, data) => {
    if (/^encoder|^home$/.test(name) && ctx.wake?.skip()) return;       // impl-wake: the encoder skips the wake animation and does nothing else
    if (name === 'wake') wokeAt = performance.now();
    if (name === 'encoder') onDelta(data.delta, true);
    else if (name === 'encoder_push') onPush();
    else if (name === 'encoder_long') onLong();
    else if (name === 'home') ctx.home();
  });

  addEventListener('keydown', e => {
    if (e.target?.tagName === 'INPUT' || e.target?.tagName === 'TEXTAREA') return;   // typing (search field): keys are text
    const k = e.key;
    if (k === 'ArrowRight') onDelta(1);
    else if (k === 'ArrowLeft') onDelta(-1);
    else if (k === 'ArrowDown' || k === 'ArrowUp') {          // keyboard fallback: up/down move the cursor (the first press enters NAV), without a list they are volume
      const d = k === 'ArrowDown' ? 1 : -1;
      lastPush = -1e9;
      if (!navOn()) { volume(-d); e.preventDefault(); return; }
      if (focus.nav()) focus.delta(d); else if (focus.has()) focus.enterNav(); else volume(-d);
    }
    else if (k === 'Enter') onPush();
    else if (k === 'Escape') ctx.home();
    else if (k === 'Backspace') ctx.back();
    else return;
    e.preventDefault();
  });

  return {
    sync() {                         // the shell always holds the encoder: it has the tabs to reach, and does the volume itself
      if (!grabbed) ctx.cmd('input.grab', { on: true }).then(() => { grabbed = true; }, () => {});       // retried by the next render / on reconnect
    },
    resend() { ctx.cmd('input.grab', { on: true }).then(() => { grabbed = true; }, () => {}); },
  };
}
