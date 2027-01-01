// UX2-35 wake animation: a cab pulls the five AMBER tiles in from the right, uncouples and drives off; the logo's rules (rails below, overhead
// wire above) run full width and then retract to logo width. Plays at shell boot and on wake from deep sleep (standby), never from dim or blank.
// ~5 s, covers the backend connecting; if the shell is not ready when it ends the final logo is held until it is. Touch / encoder / key skips it
// and that input does not reach the UI. Reduced motion: the final logo, still, for a moment. Drawn from .claude/screens/wake/f-delivery.dc.html.
import { LOGO_LETTERS } from './dither.js';
import { store } from './store.js';

const DUR = 5000, STILL_MS = 1200, HOLD_MS = 10000, SETTLE_MS = 3500, REVEAL_MAX_MS = 21000, GRACE_MS = 1500, E = 'cubic-bezier(.16,.8,.24,1)';
// Still logo only for the browser's prefers-reduced-motion or display.motion 'off': the user's decision (2026-12-31) is that display.motion
// 'reduced' (which trims UI movement) still gets the full wake animation, a once-per-wake function.
const reducedPref = matchMedia('(prefers-reduced-motion: reduce)');
const stillOnly = () => reducedPref.matches || store.get('display.motion') === 'off';
const $ = id => document.getElementById(id);

function svg() {
  const tiles = LOGO_LETTERS.map((d, i) => {
    const x = 16 + i * 50;
    return `<rect x="${x}" y="116" width="44" height="44" fill="${i % 2 ? '#000' : '#3D2900'}" stroke="#FFB000" stroke-width="2"/>`
      + `<g transform="translate(${x + 10} 126) scale(6 4.0)"><path d="${d}" fill="none" stroke="#FFB000" stroke-width="0.75" stroke-linejoin="miter"/></g>`;
  }).join('');
  const rails = (x0, x1, cls) => `<g class="${cls}"><path d="M${x0} 100H${x1}M${x0} 176H${x1}" stroke="#805500" stroke-width="2"/>`
    + `<rect x="${x0}" y="104" width="${x1 - x0}" height="3" fill="#B87800"/><rect x="${x0}" y="169" width="${x1 - x0}" height="3" fill="#B87800"/></g>`;
  return `<svg viewBox="-102 2 480 272" width="960" height="544" aria-hidden="true">`
    + rails(-102, 16, 'wk-extL') + rails(260, 378, 'wk-extR')
    + `<path d="M16 100H260M16 176H260" stroke="#805500" stroke-width="2"/><rect x="16" y="104" width="244" height="3" fill="#B87800"/><rect x="16" y="169" width="244" height="3" fill="#B87800"/>`
    + `<g class="wk-train"><g class="wk-streak"><rect x="266" y="120" width="190" height="1.5" fill="#FFB000"/><rect x="266" y="131" width="140" height="1" fill="#B87800"/>`
    + `<rect x="266" y="142" width="210" height="1.5" fill="#FFB000"/><rect x="266" y="153" width="110" height="1" fill="#805500"/></g>${tiles}`
    + `<g class="wk-cab"><path d="M10 116H-30Q-64 116 -64 150V160H10Z" fill="#000" stroke="#FFB000" stroke-width="2" stroke-linejoin="round"/>`
    + `<path d="M-52 137Q-52 124 -38 124H-24V137Z" fill="#3D2900" stroke="#FFB000" stroke-width="1.5"/>`
    + `<path d="M-36 116L-31 108.4L-26 116M-35 107.6H-27" fill="none" stroke="#FFB000" stroke-width="1"/>`
    + `<rect class="wk-head" x="-62" y="150" width="5" height="3" rx="1" fill="#FFB000"/><path d="M10 152H16" stroke="#B87800" stroke-width="1.5"/></g></g></svg>`;
}

// WHICH state changes play the animation (the one place to change it): wake from soft standby only. Screen off (blank) and dim do not.
// prev / now are state snapshots ({ standby, display: { power } }).
export const playsOn = (prev, now) => !!prev.standby && !now.standby;

const kf = (frames, easing) => frames.map(([offset, v, e]) => ({ offset, ...v, easing: e || easing }));
function timeline(el) {
  const q = s => el.querySelector(s), o = { duration: DUR, fill: 'both' };
  const tx = x => ({ transform: `translateX(${x}px)` }), sx = x => ({ transform: `scaleX(${x})` });
  return [
    q('.wk-train').animate(kf([[0, tx(480)], [.44, tx(-3)], [.5, tx(0)], [1, tx(0)]], E), o),
    q('.wk-cab').animate(kf([[0, tx(0), 'ease-out'], [.56, tx(0), 'ease-out'], [.6, tx(-5), 'cubic-bezier(.5,0,.9,.6)'], [.76, tx(-320)], [1, tx(-320)]]), o),
    q('.wk-streak').animate(kf([[0, { opacity: 1, ...sx(1) }], [.36, { opacity: 1, ...sx(1) }], [.5, { opacity: 0, ...sx(.2) }], [1, { opacity: 0, ...sx(.2) }]], 'ease-out'), o),
    q('.wk-head').animate(kf([[0, { opacity: 1 }], [.5, { opacity: 1 }], [.52, { opacity: .3 }], [.54, { opacity: 1 }], [1, { opacity: 1 }]], 'linear'), o),
    ...['.wk-extL', '.wk-extR'].map(c => q(c).animate(kf([[0, sx(1)], [.74, sx(1)], [.88, sx(0)], [1, sx(0)]], 'ease-in-out'), o)),
  ];
}

// opts: onSkip() (the skipping input counts as activity), enabled (false: never shown).
export function createWake({ onSkip = () => {}, enabled = true, holdMs = HOLD_MS, revealMs = REVEAL_MAX_MS, settleMs = SETTLE_MS, log = () => {} } = {}) {
  const el = $('wake');
  let endT = 0, t0 = 0, active = false, started = false, begun = 0, anims = [], still = 0, holdT = 0, ready = false, waiting = false, swallow = false, prev = null;
  if (el && !enabled) el.hidden = true;
  if (!el || !enabled) return { play() {}, ready() {}, revealed() {}, onState() {}, skip: () => false, settings() {}, active: () => false };
  el.innerHTML = svg();

  function finish(fade, why = '?') {
    log('finish', { why, started, waiting, after_ms: Math.round(performance.now() - t0) });
    active = waiting = started = false; clearTimeout(still); clearTimeout(holdT); clearTimeout(begun); clearTimeout(endT);
    document.body.dataset.wake = '';
    const stop = () => { if (!active) { el.hidden = true; anims.forEach(a => a.cancel()); anims = []; } };      // idempotent
    if (fade && !stillOnly()) {
      const f = el.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 200, easing: 'ease-out' }); f.onfinish = f.oncancel = stop;
      setTimeout(stop, 350);                       // the fade is frame driven: if frames stall it must not leave the overlay opaque over the UI
    } else stop();
  }
  // Not ready yet: the final logo stays, but at most holdMs (backend down: the shell's own NO LINK page must show).
  function hold() { waiting = true; document.body.dataset.wake = 'hold'; clearTimeout(holdT); holdT = setTimeout(() => finish(true, 'hold-cap'), holdMs); }
  function end() { if (ready) finish(true, 'end'); else hold(); }
  // The run is timed from the moment the picture can really be seen: the shell window is opacity 0 until `shell.ready` came back (boot) and
  // the HDMI output may still be waking (standby), so play() only shows the black overlay (the logo's parts hidden) and begin() starts the
  // clock after `delay` ms (boot: when revealed()). No visibility / requestAnimationFrame gate: on the kiosk they never fired after a
  // standby wake (DPMS off), the overlay stayed black and nothing played. The Web Animations clock is frame driven by itself (it starts at
  // the first frame after begin() and does not run ahead of what is shown), and a timer caps the whole run whatever the frames do.
  function play({ wait = false, delay = 0 } = {}) {
    if (active) return;
    active = true; started = false; waiting = false; el.hidden = false; el.classList.add('pre'); document.body.dataset.wake = 'play';
    anims.forEach(a => a.cancel()); anims = [];
    clearTimeout(begun); clearTimeout(endT);
    t0 = performance.now();
    begun = setTimeout(go, wait ? revealMs : delay);        // wait: go() is called by revealed(); the timer is only the safety net
    endT = setTimeout(() => { if (active) { log('cap', { why: 'run did not finish in time' }); finish(false, 'cap'); } }, (wait ? revealMs : delay) + DUR + GRACE_MS + HOLD_MS);
    log('play', { wait, delay, vis: document.visibilityState });
  }
  function go() {
    clearTimeout(begun);
    if (!active || started) return;
    begin();
  }
  function begin() {
    started = true; el.classList.remove('pre');
    log('begin', { after_ms: Math.round(performance.now() - t0), vis: document.visibilityState, still: stillOnly() });
    if (!stillOnly()) {
      anims = timeline(el); Promise.all(anims.map(a => a.finished)).then(() => active && end(), () => {});
      clearTimeout(endT); endT = setTimeout(() => { if (active && !waiting) { log('stalled', {}); end(); } }, DUR + GRACE_MS);      // replaces play()'s cap: end() finishes, or holds for at most holdMs, so the run stays bounded; frames stalled: the timer ends it
    } else still = setTimeout(end, STILL_MS);
  }
  // Touch / key / wheel while it runs: show the UI (the final logo until the shell is ready) and keep that input away from the UI.
  function skip() {
    if (!active) return false;
    if (!started) { log('input-ignored', {}); onSkip(); return true; }      // before the clock starts (settle / reveal) input is swallowed but never cancels the run: the panel is still waking and the user may tap again
    if (waiting) { finish(false, 'skip-hold'); onSkip(); return true; }               // during the hold a touch goes on to the UI (that touch itself is swallowed)
    anims.forEach(a => a.cancel()); anims = []; clearTimeout(still); started = true; el.classList.remove('pre');      // a skip before the start shows the final logo too
    if (ready) finish(false, 'skip'); else hold();
    onSkip();
    return true;
  }
  const kill = e => { e.stopImmediatePropagation(); e.preventDefault(); };
  addEventListener('pointerdown', e => { if (active) { kill(e); swallow = true; skip(); } else swallow = false; }, true);
  for (const t of ['pointerup', 'pointermove', 'click', 'mousedown', 'mouseup', 'touchstart', 'touchmove', 'touchend', 'keydown', 'wheel'])
    addEventListener(t, e => {
      if (active || (swallow && t !== 'keydown' && t !== 'wheel')) { kill(e); if (active && (t === 'keydown' || t === 'wheel')) skip(); if (t === 'click') swallow = false; }
    }, { capture: true, passive: false });

  return {
    play,
    skip,
    active: () => active,
    // First render done (or the backend answered): a held logo may go.
    ready() { ready = true; if (waiting) finish(true, 'ready'); },
    // Every state push: wake from standby plays it; a first state that is already standby / off cancels the boot run (the screen is dark).
    onState(s) {
      if (prev === null) { if (s.standby || s.display?.power === 'off') { ready = true; finish(false, 'boot-in-standby'); } }
      else if (playsOn(prev, s)) play({ delay: settleMs });
      if (prev === null || prev.standby !== !!s.standby || prev.display.power !== s.display?.power) log('state', { standby: !!s.standby, power: s.display?.power, first: prev === null });
      prev = { standby: !!s.standby, display: { power: s.display?.power } };
    },
    // `shell.ready` was answered: the window is visible now. A boot run waiting for it starts its clock.
    revealed() { if (active && !started) go(); },
    // Settings arrived late at boot: reduced motion turns a running animation into the still logo.
    settings() { if (active && anims.length && stillOnly()) { anims.forEach(a => a.cancel()); anims = []; still = setTimeout(end, STILL_MS); } },
  };
}
