// QUEUE: the queue of the current source, same UI for every source (Spotify: its own Connect queue shared with phones; NAS: the MPD
// queue, later). The backend sends {"type":"queue"} on every change (store.queues[source]) and answers `queue.get`; what a source can
// do comes from the payload's `capabilities` (and the per-item `jumpable`), so the action sheet only lists supported actions.
import { store } from '../store.js';
import { h, mmss } from '../dom.js';
import { focus } from '../focus.js';
import { ditherCover, coverStyle } from '../dither.js';
import { authBanner, authState } from '../banner.js';
import { subhead } from './dsp.js';
import { t, tr, errText, N_ } from '../i18n.js';

const LABELS = {
  spotify: N_('SPOTIFY QUEUE'), nas: N_('NAS QUEUE'), bluetooth: N_('BLUETOOTH'), youtube: N_('YOUTUBE'), usb: N_('USB INPUT'),
};
const HINT = { spotify: N_('CHANGE QUEUED TRACKS IN THE SPOTIFY APP') };       // tapping a row that has no action
const covers = new Map();                                                   // "url|g" -> dithered canvas

// Route 'que': a sub-screen of NOW (the NOW tab stays highlighted). BACK / encoder long-press return to where it was opened from.
export function createQueue(ctx) {
  let root = null, list = null, head = null, items = null, sheet = null, obs = null;
  let shownKey = null, fetching = {}, idx = 0, headN = 0, placed = false;
  const api = { build, update, sig: () => 'que', back, sheetOpen: () => !!sheet };

  const source = () => store.state?.now?.source || 'nas';
  const fail = e => (ctx.fail ? ctx.fail(e) : ctx.note(errText(e)));

  const mode = (cmd, args) => ctx.cmd(cmd, args).catch(fail);

  function back() {
    if (sheet) return closeSheet();
    const from = ctx.queueFrom || { tab: 'now', sub: null };
    ctx.go(from.tab === 'que' ? 'now' : from.tab, from.sub);
  }

  async function fetchQueue(src) {
    if (fetching[src]) return;
    fetching[src] = true;
    try { store.setQueue(await ctx.cmd('queue.get', { source: src })); }
    catch (e) { fetching[src] = 'err'; setTimeout(() => { fetching[src] = false; update(); }, 4000); return; }      // retry, even if nothing else changes
    fetching[src] = false;
  }

  function build(its) {
    items = its;
    obs?.disconnect();
    head = h('div', { class: 'qhead' });
    list = h('div', { class: 'blist scroll qlist' });
    root = h('div', { class: 'br qscreen' }, head, list);
    shownKey = null; placed = false;
    repaint(true);
    return root;
  }

  function update() {
    if (!list || !list.isConnected) return;
    const src = source();
    if (!store.queues[src] && !fetching[src]) fetchQueue(src);
    if (key() !== shownKey) repaint();
  }
  const key = () => { const q = store.queues[source()]; return source() + '|' + authState() + '|' + (q ? JSON.stringify([q.current?.uri, q.current?.name, q.upcoming.map(i => i.id + i.origin), q.context, q.note, q.modes]) : '-'); };

  // ---------------------------------------------------------------- rendering
  function cover(url, size) {
    const cv = h('canvas', { class: 'cv', width: size, height: size, 'data-url': url || '', 'data-g': size });
    obs.observe(cv); return cv;
  }
  function paintCover(cv) {
    const url = cv.dataset.url || '', g = +cv.dataset.g, k = coverStyle() + '|' + url + '|' + g;
    const draw = src => cv.getContext('2d').drawImage(src, 0, 0);
    if (covers.has(k)) return draw(covers.get(k));
    ditherCover(url, g).then(src => { if (covers.size > 400) covers.delete(covers.keys().next().value); if (!src.isPlaceholder) covers.set(k, src); draw(src); });
  }

  function groups(q) {
    const up = q.upcoming || [], caps = q.capabilities || {};
    if (caps.remove || caps.move) return up.length ? [{ title: t('UP NEXT'), rows: up }] : [];            // an editable queue is one list
    const ctxName = q.context?.name ? q.context.name.toUpperCase() : null;
    return [
      { title: t('QUEUED BY YOU'), rows: up.filter(i => i.origin === 'queue') },
      { title: ctxName ? t('NEXT FROM {name}', { name: ctxName }) : t('NEXT IN THE LIST'), rows: up.filter(i => i.origin === 'context') },
      { title: t('AUTOPLAY'), rows: up.filter(i => i.origin === 'autoplay') },
    ].filter(g => g.rows.length);
  }

  function repaint(initial) {
    if (!root || (!initial && !list.isConnected)) return;
    const src = source(), q = store.queues[src], keepScroll = list.scrollTop, keepIdx = focus.index();
    shownKey = key();
    obs?.disconnect();
    obs = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) { obs.unobserve(e.target); paintCover(e.target); } }), { root: null, rootMargin: '240px' });
    items.length = 0;
    const caps = q?.capabilities || {};

    // current track
    const cur = q?.current;
    const now = h('div', { class: 'qcur' },
      cover(cur?.image, 64),
      h('div', { class: 'tx' },
        h('div', { class: 'nm' }, h('span', { class: 'qtag' }, t('NOW')), cur?.name || (store.state?.now?.title ? store.state.now.title : t('NOTHING PLAYING'))),
        h('div', { class: 'sb d' }, cur?.subtitle || ' ')));
    const clear = caps.clear && q.upcoming?.length ? h('button', { class: 'btn big qclear', onclick: () => confirmClear() }, t('CLEAR')) : null;
    // MPD's play modes (NAS only: the payload carries `modes`): SHUFFLE on/off, REPEAT off > all > one
    const modes = [];
    if (q?.modes) {
      const rep = q.modes.repeat || 'off', nextRep = { off: 'all', all: 'one', one: 'off' }[rep];
      const sh = h('button', { class: 'btn big qmode st' + (q.modes.random ? ' is-on' : ''), 'data-act': 'shuffle', onclick: () => mode('queue.shuffle', { source: src, on: !q.modes.random }) }, (q.modes.random ? '[X] ' : '[ ] ') + t('SHUFFLE'));
      const rp = h('button', { class: 'btn big qmode st' + (rep !== 'off' ? ' is-on' : ''), 'data-act': 'repeat', onclick: () => mode('queue.repeat', { source: src, mode: nextRep }) }, (rep === 'off' ? '[ ] ' : '[X] ') + (rep === 'off' ? t('REPEAT') : rep === 'all' ? t('REPEAT ALL') : t('REPEAT ONE')));
      modes.push(sh, rp);
    }
    const lab = subhead(ctx, items, LABELS[src] ? t(LABELS[src]) : src.toUpperCase(), () => api.back(), ...modes, clear);
    for (const m of modes) items.push({ el: m, kind: 'press', activate: () => m.click() });
    if (clear) items.push({ el: clear, kind: 'press', activate: confirmClear });
    headN = items.length;
    if (cur && albumOf(cur, q)) {          // impl-jump: the playing row opens its sheet (GO TO ALBUM); the cursor still starts on the first up-next row
      const act = () => openSheet(cur, q);
      now.setAttribute('role', 'button'); now.classList.add('jumpable'); now.addEventListener('click', act);
      items.push({ el: now, kind: 'press', activate: act }); headN++;
    }
    lab.classList.add('qsrc'); lab.querySelector('.bk').classList.add('qback'); lab.querySelector('.crumb').classList.add('qlab');
    head.replaceChildren(lab, ...(src === 'spotify' ? [h('div', { class: 'qshare d' }, t('SHARED WITH YOUR PHONE'))] : []), now);

    // up next
    const kids = [];
    if (src === 'spotify') { const banner = authBanner(ctx, items); if (banner) kids.push(banner); }       // sign-in problems: JUMP and the fallback need the Web API
    if (q && q.upcoming.length && HINT[src]) kids.push(h('div', { class: 'bnote d qhint' }, t(HINT[src])));        // impl-notes: was a note on tapping a row
    if (!q) kids.push(h('div', { class: 'bnote d ldg' }, t('LOADING...')));
    else if (!(caps.jump || caps.add || caps.remove) && !q.upcoming.length) kids.push(h('div', { class: 'bcenter qempty' }, h('div', {}, q.note ? tr(q.note) : t('NO QUEUE FOR THIS SOURCE'))));
    else if (!q.upcoming.length) {
      const go = () => browse(src);
      const b = h('button', { class: 'btn big qbrowse', onclick: go }, t('BROWSE'));
      items.push({ el: b, kind: 'press', activate: go });
      kids.push(h('div', { class: 'bcenter qempty' }, h('div', {}, t('QUEUE IS EMPTY —'), h('br'), t('BROWSE TO ADD MUSIC')), b,
        q.note && src !== 'spotify' ? h('div', { class: 'qnote d' }, tr(q.note)) : null));
    } else {
      for (const g of groups(q)) {
        kids.push(h('div', { class: 'bsec d' }, g.title));
        for (const it of g.rows) kids.push(rowEl(it, q));
      }
    }
    list.replaceChildren(...kids);
    list.scrollTop = keepScroll;
    if (sheet) return;
    const firstData = !placed && !!q; if (firstData) placed = true;      // the cursor starts on the first row, not on BACK
    focus.set(items); focus.setIndex(firstData ? headN : keepIdx); ctx.syncInput?.();
  }

  function rowEl(it, q) {
    const act = () => openSheet(it, q);
    const el = h('div', { class: 'brow br-t qrow', role: 'button', 'data-id': it.id, 'data-origin': it.origin },
      cover(it.image, 56),
      h('div', { class: 'tx' }, h('div', { class: 'nm' }, it.name || ' '), h('div', { class: 'sb d' }, it.subtitle || ' ')),
      h('div', { class: 'rt d' }, it.duration_ms ? mmss(it.duration_ms / 1000) : ''));
    el.addEventListener('click', act);
    items.push({ el, kind: 'press', activate: act });
    return el;
  }

  function browse(src) {
    if (src === 'spotify') ctx.browse.openRoot('spotify'); else ctx.go('src');
  }

  // ---------------------------------------------------------------- actions
  function actionsFor(it, q) {
    const caps = q.capabilities || {}, a = [], last = q.upcoming.length - 1;
    if (caps.jump && it.jumpable !== false) a.push({ label: t('JUMP HERE'), cmd: 'queue.jump', args: { id: it.id, index: it.index }, go: true });
    if (caps.move && it.index > 0) a.push({ label: t('MOVE UP'), cmd: 'queue.move', args: { from: it.index, to: it.index - 1 } });
    if (caps.move && it.index < last) a.push({ label: t('MOVE DOWN'), cmd: 'queue.move', args: { from: it.index, to: it.index + 1 } });
    if (caps.remove) a.push({ label: t('REMOVE'), cmd: 'queue.remove', args: { id: it.id, index: it.index } });
    const alb = albumOf(it, q); if (alb) a.push({ label: t('GO TO ALBUM'), jump: alb });          // impl-jump
    for (const x of a) x.title = it.name;
    return a;
  }
  // impl-jump: GO TO ALBUM for a row whose album page is known: the playing row of Spotify (the now fragment's album_uri), and NAS rows (the server id in the
  // nas:file uri and the "artist · album" subtitle). YouTube has no album page: not offered.
  function albumOf(it, q) {
    const src = source();
    if (src === 'spotify') {
      const n = store.state?.now;
      return q.current && it.id === q.current.id && n?.source === 'spotify' && n.album_uri ? { uri: n.album_uri, name: n.album || '' } : null;
    }
    const m = src === 'nas' && /^nas:file:([^:]+):/.exec(it.uri || ''), p = String(it.subtitle || '').split(' · ');
    return m && p.length === 2 && p[0] && p[1] ? { uri: `nas:album:${m[1]}:${encodeURIComponent(p[0])}:${encodeURIComponent(p[1])}`, name: p[1] } : null;
  }
  async function run(act) {
    closeSheet();
    if (act.jump) return ctx.browse.openFrom(act.jump, 'now');
    try {
      await ctx.cmd(act.cmd, { source: source(), ...act.args });
      if (act.go) ctx.go('now');
    } catch (e) { fail(e); }
  }
  function openSheet(it, q) {
    if (sheet) return;
    const acts = actionsFor(it, q);
    if (!acts.length) return;                                    // the screen's own note line says why (impl-notes)
    showSheet(it.name, acts);
  }
  function confirmClear() { if (!sheet) showSheet(t('CLEAR THE WHOLE QUEUE?'), [{ label: t('CLEAR QUEUE'), cmd: 'queue.clear', args: {} }]); }

  function showSheet(title, acts) {
    idx = focus.index();
    const its = [], close = () => closeSheet();
    const x = h('button', { class: 'btn sx', 'aria-label': 'close', onclick: close }, 'X');
    const btns = acts.map(a => {
      const b = h('button', { class: 'btn big sbtn', onclick: () => run(a) }, a.label);
      its.push({ el: b, kind: 'press', activate: () => run(a) });
      return b;
    });
    its.push({ el: x, kind: 'press', activate: close });
    const scrim = h('div', { class: 'scrim', onclick: close });
    const box = h('div', { class: 'sheet' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, title), x), h('div', { class: 'sgrid' }, btns));
    sheet = h('div', { class: 'sheetwrap' }, scrim, box);
    root.append(sheet);
    sheet.idx = idx;
    focus.set(its); focus.setIndex(0); focus.show();
    if (navigator.vibrate) try { navigator.vibrate(15); } catch { /* none */ }
  }
  function closeSheet() {
    if (!sheet) return;
    const s = sheet; sheet = null; s.remove();
    focus.set(items); focus.setIndex(s.idx);
  }

  return api;
}
