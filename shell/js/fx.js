// Display effects (glow/scanlines/brightness/motion) and power states.
import { store } from './store.js';
import { clamp } from './dom.js';
import { setLang } from './i18n.js';

const root = document.documentElement, $ = id => document.getElementById(id);
const GLOW = { off: 0, low: .25, medium: .45, high: .7 }, SCAN = { off: 0, low: .12, medium: .22, high: .35 };
const reducedPref = matchMedia('(prefers-reduced-motion: reduce)');
let prevPower = null, driftTimer = 0;

export const motion = () => root.dataset.motion || 'full';

export function applySettings() {
  const lg = store.get('display.language'); if (lg) setLang(lg);       // unset until the settings arrive: keep the remembered language
  const g = store.get('display.glow') ?? 'medium', s = store.get('display.scanlines') ?? 'low';
  let m = store.get('display.motion') ?? 'full';
  if (reducedPref.matches && m === 'full') m = 'reduced';
  root.dataset.motion = m;
  root.dataset.glow = g;
  const hc = !!store.get('display.high_contrast');                       // HIGH CONTRAST: glow and scanlines off, brighter borders (css html[data-contrast=high])
  if (hc) root.dataset.contrast = 'high'; else delete root.dataset.contrast;
  let b = store.get('display.brightness') ?? 100; if (b <= 1) b *= 100;
  let dl = store.get('display.dim_level') ?? 35; if (dl <= 1) dl *= 100;
  const st = $('app').style;
  st.setProperty('--glow-a', hc ? 0 : GLOW[g] ?? .45);
  st.setProperty('--scan-a', hc ? 0 : SCAN[s] ?? .12);
  st.setProperty('--mask', 1 - clamp(b, 10, 100) / 100);      // software dim layer
  st.setProperty('--dimmask', 1 - clamp(dl, 5, 100) / 100);
}

export function applyPower() {
  const p = store.state?.display?.power || 'on';
  if (p === prevPower) return;
  const scr = $('screen'), was = prevPower; prevPower = p;
  document.body.dataset.power = p;
  scr.classList.remove('pon', 'poff');
  clearInterval(driftTimer); $('shift').style.transform = '';
  if (was !== null && motion() !== 'off') {
    if (was === 'off' && p !== 'off') { void scr.offsetWidth; scr.classList.add('pon'); setTimeout(() => scr.classList.remove('pon'), 600); }
    else if (p === 'off') { void scr.offsetWidth; scr.classList.add('poff'); }
  }
  if (p === 'off' && was === null) scr.classList.add('poff');
  if (p === 'dim') driftTimer = setInterval(() => {            // burn-in care: drift a few px
    $('shift').style.transform = `translate(${Math.round(Math.random() * 8 - 4)}px,${Math.round(Math.random() * 6 - 3)}px)`;
  }, 20000);
}
export const isOff = () => (store.state?.display?.power || 'on') === 'off';

// Fit the fixed 960x544 canvas into whatever viewport we have (1:1 on the real panel).
// Scale the 960x544 canvas to the window. A window shorter than 544 px (the on-screen keyboard's exclusive zone shrinks it)
// is never scaled down: the scale follows the width only, the canvas gets the real height and #view scrolls (html.short).
export function fit() {
  const short = innerHeight < 544;
  const s = short ? innerWidth / 960 : Math.min(innerWidth / 960, innerHeight / 544);
  const ch = short ? innerHeight / s : 544;
  $('stage').style.height = $('app').style.height = ch + 'px';
  $('stage').style.transform = `translate(${(innerWidth - 960 * s) / 2}px,${short ? 0 : (innerHeight - ch * s) / 2}px) scale(${s})`;
  root.classList.toggle('short', short);
  if (short) keepFocusVisible();
}
export function keepFocusVisible() {
  const el = document.activeElement;
  if (el && el !== document.body && el.matches?.('input,textarea,[contenteditable]') && root.classList.contains('short')) {
    el.scrollIntoView({ block: 'nearest' });
  }
}

// Pressed state: .pressed on the tappable under the finger from pointerdown until pointerup / pointercancel (css base.css; touch :active is unreliable in Chromium).
// A tappable is a button, a row, a tile, a tab, anything with data-act or cursor:pointer; bars and sliders (own drag feedback) are left out.
const TAPPABLE = 'button,[role=button],[data-act],[data-tab],.row,.brow,.srow,.orow,.dvrow,.tile,.stile,.nrow,.qrow,.chip,.schip,.sleeptag';
const NOT_TAPPABLE = '.pg,.nbar,.bandbar,.volbox,.sbar,.scrim,.sheetwrap,.sheet,.stack,.scroll';
let pressedEl = null;
const unpress = () => { if (pressedEl) { pressedEl.classList.remove('pressed'); pressedEl = null; } };
addEventListener('pointerdown', e => {
  unpress();
  let el = e.target?.closest?.(TAPPABLE);
  if (!el) for (let n = e.target; n && n.nodeType === 1 && !el; n = n.parentElement) if (getComputedStyle(n).cursor === 'pointer') el = n;
  if (!el || el.matches(NOT_TAPPABLE) || el.disabled) return;
  el.classList.add('pressed'); pressedEl = el;
}, true);
for (const t of ['pointerup', 'pointercancel']) addEventListener(t, unpress, true);

// Marquee ("wander"): text that does not fit its box scrolls slowly with a pause at each end (css .mq, a CSS transform animation on one span, no JS timers).
// marquee(box, span?) starts or stops it for one box: no overflow, or motion not full, or the display not fully on (dim) = nothing runs and the original ellipsis stays.
// Without `span` the box's children are wrapped in one while it runs and unwrapped again when it stops (screens re-render with textContent freely).
// Cost: one running animation per scrolling box. Lists: only the focused / last touched row wanders (watchRows below); NOW: its three lines (screens/now.js).
export function marquee(box, span, off = false) {
  if (!box) return;
  let sp = span || (box.dataset.mqw ? box.firstElementChild : null);
  box.classList.remove('go'); box.style.removeProperty('--dx');
  const stop = () => { if (!span && box.dataset.mqw) { sp.replaceWith(...sp.childNodes); delete box.dataset.mqw; box.classList.remove('mq'); } };
  const full = motion() === 'full' && (document.body.dataset.power || 'on') === 'on';
  if (off || !box.clientWidth) return stop();
  if (!sp) { if (box.scrollWidth - box.clientWidth <= 2) return; }
  else if (sp.scrollWidth - box.clientWidth <= 2) return stop();
  if (!full) return stop();
  if (!sp) { sp = document.createElement('span'); sp.append(...box.childNodes); box.append(sp); box.dataset.mqw = '1'; box.classList.add('mq'); }
  const over = sp.scrollWidth - box.clientWidth;
  if (over <= 2) return stop();
  box.style.setProperty('--dx', -(over + 8) + 'px'); box.style.setProperty('--dur', Math.max(8, over / 40 + 6) + 's');
  box.classList.add('go');
}

// List rows: the row with the encoder focus, or else the one touched last, wanders (its name and subtitle lines); the previous one goes back to its ellipsis.
const MQ_LINES = '.nm,.sb,.tn,.tl1,.tl2,.lbl,.rt,.qlab,.ds,.dn,.oinfo>div,.crumb,.line,.atx';
let wRow = null, touchRow = null;
const lines = row => [...row.querySelectorAll(MQ_LINES)].filter(e => !e.querySelector(':scope > .mq, :scope > span.mq') && getComputedStyle(e).textOverflow === 'ellipsis');
function setWRow(row) {
  if (row === wRow && row?.isConnected) return;
  if (wRow) for (const e of wRow.querySelectorAll('[data-mqw]')) marquee(e, null, true);
  wRow = row && row.isConnected ? row : null;
  if (wRow) for (const e of lines(wRow)) marquee(e);
}
const rowOf = el => el?.closest?.('.brow,.row,.tile,.stile,.srow,.orow,.dvrow,.btrow,.qrow,.netrow,.cliprow,.odev');
const pick = () => { const f = document.querySelector('#view .focus'); setWRow(rowOf(f) || (touchRow?.isConnected ? touchRow : null)); };
addEventListener('pointerdown', e => { if (e.target.closest?.('#view')) { touchRow = rowOf(e.target); pick(); } }, true);
export function watchRows() {
  new MutationObserver(() => { if (wRow && !wRow.isConnected) wRow = null; pick(); })
    .observe($('view'), { subtree: true, attributes: true, attributeFilter: ['class'], childList: true });
  // the display going dim/off: unwrap at once (ellipsis back); back on: wander again
  new MutationObserver(() => {
    if (!wRow) return;
    const row = wRow; wRow = null;
    for (const e of row.querySelectorAll('[data-mqw]')) marquee(e, null, true);
    setWRow(row);
  }).observe(document.body, { attributes: true, attributeFilter: ['data-power'] });
}
watchRows();
