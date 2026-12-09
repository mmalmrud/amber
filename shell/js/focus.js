// Encoder focus manager: rotate scrolls focus, push enters edit, rotate edits, push confirms.
import { clamp } from './dom.js';

let items = [], idx = 0, editing = false, visible = false;

function paint() {
  items.forEach((it, i) => {
    it.el.classList.toggle('focus', visible && i === idx);
    it.el.classList.toggle('editing', visible && i === idx && editing);
  });
  const el = items[idx]?.el;
  if (visible && el && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
}
export const focus = {
  set(list) { items = list; idx = clamp(idx, 0, Math.max(0, items.length - 1)); paint(); },
  index() { return idx; },
  setIndex(i) { idx = clamp(i, 0, Math.max(0, items.length - 1)); paint(); },
  show() { visible = true; paint(); },
  has() { return items.length > 0; },
  reset() { idx = 0; editing = false; visible = false; },
  hide() { if (visible) { visible = false; paint(); } },
  cancelEdit() { editing = false; paint(); },
  delta(d) {
    if (!items.length) return;
    if (!visible) { visible = true; paint(); return; }   // first turn only reveals the cursor
    if (editing) items[idx].step?.(d);
    else { idx = clamp(idx + Math.sign(d), 0, items.length - 1); paint(); }
  },
  push() {
    const it = items[idx]; if (!it) return;
    if (!visible) { visible = true; paint(); return; }
    if (editing) { editing = false; paint(); }
    else if (it.kind === 'edit') { editing = true; paint(); }
    else it.activate?.();
  },
};
