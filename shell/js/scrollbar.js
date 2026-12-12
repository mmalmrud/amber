// Draggable scroll bar for every scrolling list. attachBars(root) finds the `.scroll` containers in a freshly built view and gives each a
// thumb (sized to the visible fraction, dragged with pointer events, track tap = jump). The bar lives next to the list, not inside it, because
// screens re-fill their lists with replaceChildren. It follows the list through scroll, resize and content changes (lazy loading), and is
// hidden while the list does not overflow. While dragging, a bubble shows the first letter of the row at the top.
import { h } from './dom.js';

const MIN_THUMB = 56;                                  // px: a finger-sized thumb however long the list is

export function attachBars(root) {
  const lists = [...root.querySelectorAll('.scroll')];
  if (root.classList.contains('scroll')) lists.unshift(root);
  lists.forEach(attachBar);
}

export function attachBar(el) {
  const parent = el.parentNode;
  if (!parent || el._bar?.isConnected) return;
  const blist = el.classList.contains('blist');
  const thumb = h('div', { class: 'sbthumb' }), bub = h('div', { class: 'sbbub' });
  const bar = h('div', { class: 'sbar' + (blist ? '' : ' thin'), hidden: true }, h('div', { class: 'sbtrack' }), thumb, bub);
  el._bar = bar; parent.classList.add('hasbar');
  el.after(bar);

  let drag = null;
  const ro = new ResizeObserver(() => sync()), mo = new MutationObserver(() => sync());
  const geom = () => {
    const room = el.scrollHeight - el.clientHeight, th = bar.clientHeight;
    const size = room > 0 ? Math.max(MIN_THUMB, Math.round(th * el.clientHeight / el.scrollHeight)) : 0;
    return { room, th, size, span: Math.max(1, th - size) };
  };
  function sync() {
    if (!el.isConnected) { bar.remove(); ro.disconnect(); mo.disconnect(); return; }
    bar.style.top = el.offsetTop + 'px'; bar.style.height = el.clientHeight + 'px';
    bar.style.left = (el.offsetLeft + el.offsetWidth - bar.offsetWidth ) + 'px';
    const g = geom();
    bar.hidden = g.room <= 1;
    if (bar.hidden) return;
    thumb.style.height = g.size + 'px';
    thumb.style.transform = `translateY(${Math.round(g.span * el.scrollTop / g.room)}px)`;
    if (drag) bubble();
  }
  function bubble() {
    let letter = '';
    for (const c of el.children) if (c.offsetTop + c.offsetHeight > el.scrollTop + 1) { letter = (c.querySelector('.nm')?.textContent || '').trim().charAt(0).toUpperCase(); break; }
    bub.textContent = letter; bub.style.transform = thumb.style.transform; bub.hidden = !letter;
  }
  const scrollTo = y => { const g = geom(); el.scrollTop = Math.min(1, Math.max(0, y / g.span)) * g.room; };
  bar.addEventListener('pointerdown', e => {
    e.preventDefault(); e.stopPropagation();
    const g = geom(), top = bar.getBoundingClientRect().top;
    const t = thumb.getBoundingClientRect();
    const onTrack = e.clientY < t.top || e.clientY > t.bottom;
    if (onTrack) scrollTo(e.clientY - top - g.size / 2);                                           // track tap: centre the thumb on the finger
    drag = { grab: onTrack ? g.size / 2 : e.clientY - t.top, top };
    bar.setPointerCapture(e.pointerId); bar.classList.add('drag'); sync();
  });
  bar.addEventListener('pointermove', e => { if (drag) scrollTo(e.clientY - drag.top - drag.grab); });
  const end = () => { if (!drag) return; drag = null; bar.classList.remove('drag'); };
  bar.addEventListener('pointerup', end); bar.addEventListener('pointercancel', end);
  el.addEventListener('scroll', sync, { passive: true });
  ro.observe(el); mo.observe(el, { childList: true });
  sync();
  requestAnimationFrame(sync);                         // first layout: sizes are known only after the view is attached
}
