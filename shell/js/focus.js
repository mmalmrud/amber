// Encoder focus manager. Two modes: VOL (default: the knob turn is volume, the cursor is hidden) and NAV (a push on a screen with a list enters it:
// turn moves the cursor, push activates / enters edit, turn edits, push confirms). NAV ends after NAV_MS without a turn or push, on a touch, and
// never while a sheet or wizard is open (`sticky`). The ring is [tabs item, ...items]: the tabs item lives outside `items`, so the indexes
// screens keep (focus.index() / setIndex) stay theirs.
import { clamp } from './dom.js';

export const NAV_MS = 8000;                  // UX2-16: long enough to read a long list between turns
export const LETTER_MIN = 12;                // letter jump only in lists of at least this many rows
let letter = false, letterEl = null;
let items = [], idx = 0, held = null, editing = false, visible = false, onTabs = false, tabs = null, nav = false, navT = 0;
let sticky = () => false, allowed = () => true;      // UX2-44: allowed() false (display.encoder_nav off) = no NAV, no cursor at all
const modeSubs = new Set();

// impl-states: an item under the NO LINK banner is dimmed and inert (css pointer-events:none); the ring steps over it and a push on it does nothing.
const inert = it => !!it?.el?.isConnected && getComputedStyle(it.el).pointerEvents === 'none';
// Next live (not inert) item from `from` in direction `s`; if there is none that way, the nearest live one the other way; else stay.
function step(from, s) {
  for (let i = from + s; i >= 0 && i < items.length; i += s) if (!inert(items[i])) return i;
  if (!inert(items[from])) return from;
  for (let i = from - s; i >= 0 && i < items.length; i -= s) if (!inert(items[i])) return i;
  return from;
}
const cur = () => (onTabs ? tabs : items[idx]);
function paint() {
  document.querySelectorAll('.tab.focus, .tab.editing').forEach(e => e.classList.remove('focus', 'editing'));
  items.forEach((it, i) => {
    const on = visible && !onTabs && i === idx;
    it.el.classList.toggle('focus', on);
    it.el.classList.toggle('editing', on && editing);
  });
  if (tabs && onTabs && visible) { const el = tabs.el; if (el) { el.classList.add('focus'); el.classList.toggle('editing', editing); } }
  letterPaint();
  const el = onTabs ? null : items[idx]?.el;
  if (visible && el && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
}
function arm() {
  clearTimeout(navT);
  if (!nav) return;
  navT = setTimeout(() => { if (sticky()) arm(); else focus.exitNav(); }, NAV_MS);
}
// impl-enc2: letter jump (held push in a long list). The turn jumps between first letters of the row names; the letter shows in a box.
const isRow = it => !!it?.el?.classList?.contains('brow');
const letterOf = it => { const c = (it?.el?.querySelector?.('.nm')?.textContent || it?.el?.textContent || '').trim().charAt(0).toUpperCase(); return /[A-ZÅÄÖ]/.test(c) ? c : c ? '#' : ''; };
function letterPaint() {
  if (!letter) { if (letterEl) letterEl.hidden = true; return; }
  if (!letterEl) { letterEl = document.createElement('div'); letterEl.className = 'letterjump'; (document.getElementById('content') || document.body).appendChild(letterEl); }   // inside #screen: under #wake, #scan and #dim
  letterEl.textContent = letterOf(items[idx]) || '?'; letterEl.hidden = false;
}
function setNav(on) {
  if (on && !allowed()) return;
  if (on === nav) return;
  if (!on) { letter = false; letterPaint(); }
  nav = on; clearTimeout(navT);
  if (on) arm();
  for (const f of modeSubs) f(on ? 'nav' : 'vol');
}
export const focus = {
  // A full-screen prompt (the Bluetooth passkey) takes the ring: screens re-rendering underneath do not get it until unlock().
  lock(list) { if (!held) held = { items, idx }; items = list; idx = 0; paint(); },
  unlock() { if (!held) return; const h = held; held = null; items = h.items; idx = clamp(h.idx, 0, Math.max(0, items.length - 1)); paint(); },
  locked() { return !!held; },
  set(list) { if (held) { held.items = list; return; } items = list; idx = clamp(idx, 0, Math.max(0, items.length - 1)); paint(); },
  index() { return idx; },
  setIndex(i) { idx = clamp(i, 0, Math.max(0, items.length - 1)); paint(); },
  has() { return items.length > 0; },
  setTabs(item) { tabs = item; },
  onTabs() { return onTabs; },
  setSticky(fn) { sticky = fn; },
  onMode(fn) { modeSubs.add(fn); },
  nav() { return nav; },
  // Reveal the cursor and switch to NAV (also what a sheet does when it takes the ring: sheets are sticky, see main.js).
  setAllowed(fn) { allowed = fn; },
  show() { if (!allowed()) return; onTabs = false; visible = true; setNav(true); paint(); },
  enterNav() { if (!allowed()) return; visible = true; setNav(true); arm(); paint(); },
  exitNav() { editing = false; visible = false; setNav(false); paint(); },
  hide() { if (visible || nav) this.exitNav(); },
  // A new screen: the cursor goes back to its first item. NAV carries over (cursor visible), as does a tabs edit in progress (turn cycles the tabs).
  reset() { letter = false; letterPaint(); if (onTabs && nav) { idx = 0; return; } idx = 0; editing = false; onTabs = false; visible = nav; },
  cancelEdit() { editing = false; paint(); },
  count() { return items.length; },
  editing() { return editing; },
  // browse rows only (.brow: the albums / tracks / folders lists): the queue is in play order and the SYS / SRC menus are short, there a long-press stays BACK
  canLetter() { const rows = items.filter(isRow); return this.accelOk() && rows.length >= LETTER_MIN && new Set(rows.map(letterOf)).size > 1; },
  letter() { return letter; },
  startLetter() { if (letter || !this.canLetter()) return false; letter = true; arm(); paint(); return true; },
  endLetter() { letter = false; arm(); paint(); },
  // One group of equal first letters per step: forward = start of the next group, back = start of this group, or of the previous one if already there.
  letterStep(s) {
    if (!letter) return;
    arm();
    const R = items.map((it, k) => k).filter(k => isRow(items[k]));            // only browse rows take part (not PLAY / SHUFFLE and the like)
    if (!R.length) return;
    let p = R.findIndex(k => k >= idx); if (p < 0) p = R.length - 1;
    const L = letterOf(items[R[p]]), start = q => { while (q > 0 && letterOf(items[R[q - 1]]) === letterOf(items[R[q]])) q--; return q; };
    let q = p;
    if (s > 0) { while (q < R.length - 1 && letterOf(items[R[q]]) === L) q++; }
    else { q = start(p); if (R[q] === idx && q > 0) q = start(q - 1); }
    idx = R[q]; paint();
  },
  accelOk() { return nav && visible && !editing && !onTabs; },    // a turn may move several rows (UX2-16)
  delta(d, n = 1) {
    if (!nav) return;
    arm();
    if (!visible) { visible = true; paint(); return; }
    if (editing) { for (let i = 0; i < n; i++) cur()?.step?.(d); return; }
    const s = Math.sign(d);
    if (onTabs) { if (s > 0 && items.length) { onTabs = false; idx = 0; } }
    else if (idx === 0 && s < 0 && tabs) onTabs = true;
    else for (let i = 0; i < n; i++) idx = step(idx, s);
    paint();
  },
  push() {
    if (!nav) return;
    arm();
    const it = cur(); if (!it) return;
    if (!visible) { visible = true; paint(); return; }
    if (inert(it)) return;
    if (editing) { editing = false; paint(); }
    else if (it.kind === 'edit') { editing = true; paint(); }
    else it.activate?.();
  },
};
