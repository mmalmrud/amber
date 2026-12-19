// The one sub-screen header (browse, queue, Bluetooth and every SRC / SYS / DSP settings screen): a 76 px bar with the 124 x 64 BACK button at the
// left edge and the crumb after it; `right` are further header elements (buttons) placed after the crumb.
// The crumb is "<TAB> > PAGE > SUB-PAGE": the first crumb is always the tab label as the tab bar shows it (SRC, TON in Swedish ...), added here, so
// callers pass only the part after the tab. One separator (' > '), the last crumb is the bright one, and when it does not fit the left end is
// cut (crumbs dropped first, then the characters of the last one) so the page the user is on stays readable.
import { h } from '../dom.js';
import { t } from '../i18n.js';

const TAB_OF = { browse: 'src', bt: 'src', que: 'now' };             // the screens that live under another tab (see main.js)
export const SEP = ' > ';
export const tabLabel = ctx => t((TAB_OF[ctx.route.tab] || ctx.route.tab).toUpperCase());

function paint(el, parts, from, lastText) {
  const kids = [];
  const add = (txt, cls) => { if (kids.length) kids.push(h('span', { class: 'sep' }, SEP)); kids.push(h('span', { class: cls }, txt)); };
  if (from > 0) add('…', 'cp');
  parts.slice(from).forEach((p, i, a) => add(i === a.length - 1 && lastText != null ? lastText : p, i === a.length - 1 ? 'cp cl' : 'cp'));
  el.replaceChildren(...kids);
}
function fit(el) {
  const P = el._parts;
  if (!P || !el.isConnected || !el.clientWidth) return;
  const over = () => el.scrollWidth > el.clientWidth;
  let from = 0;
  paint(el, P, 0, null);
  while (over() && from < P.length - 1) paint(el, P, ++from, null);
  if (over()) {                                                       // the last crumb alone is too long: keep its tail
    const full = P.at(-1);
    let lo = 1, hi = full.length;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; paint(el, P, from, '…' + full.slice(-mid)); if (over()) hi = mid - 1; else lo = mid; }
    paint(el, P, from, '…' + full.slice(-lo));
  }
}
// Set (or change) the crumb of a header: `parts` are the crumbs after the tab label.
export function setCrumb(ctx, el, parts) {
  el._parts = [tabLabel(ctx), ...parts.map(String).filter(Boolean)];
  paint(el, el._parts, 0, null);
  if (!el._ro) { el._ro = new ResizeObserver(() => fit(el)); el._ro.observe(el); }
  fit(el);
}
export function crumb(ctx, parts) {
  const el = h('span', { class: 'crumb title' });
  setCrumb(ctx, el, [].concat(parts));
  return el;
}
export function subhead(ctx, items, title, back, ...right) {
  const go = back || ctx.back;
  const btn = h('button', { class: 'btn big bk', onclick: go }, t('< BACK'));
  items.push({ el: btn, kind: 'press', activate: go });
  return h('div', { class: 'bhead subhead' }, btn, crumb(ctx, title), ...right.filter(Boolean));
}
