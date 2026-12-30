// BROWSE + SEARCH: one browser for every source (Spotify now, NAS later). A stack of frames (page or search) lives here;
// the router only sees route.tab = 'browse' and route.sub = the frame id. Each source keeps its own queue, so the action
// sheet offers only what the source can do (CAPS).
import { store } from '../store.js';
import { h, mmss } from '../dom.js';
import { focus } from '../focus.js';
import { ditherCover, coverStyle } from '../dither.js';
import { authBanner, authState, netDown } from '../banner.js';
import { subhead } from './dsp.js';
import { setCrumb } from './subhead.js';
import { t, tr, errText, N_ } from '../i18n.js';

// What each source's queue supports. Spotify: one Connect queue shared with phones, no remove/reorder. NAS: the MPD queue, full editing.
export const CAPS = {
  spotify: { name: 'SPOTIFY', root: 'spotify:home', ready: true, now: true, next: true, queue: true, shuffle: true, fromHere: true, edit: false },
  youtube: { name: 'YOUTUBE', root: 'youtube:home', search: true, ready: true, now: true, next: true, queue: true, shuffle: false, fromHere: false, edit: true },
  nas: { name: 'NAS', root: 'nas:home', get ready() { return (store.state?.nas?.servers?.length || 0) > 0; }, now: true, next: true, queue: true, shuffle: true, fromHere: true, edit: true },
};
const HOME_ROWS = 5, LONG_MS = 500, DEBOUNCE_MS = 400, SEARCH_PAGE = 10, GROUPS = ['track', 'album', 'artist', 'playlist'];
const srcOf = uri => String(uri || '').split(':', 1)[0];
// The header SEARCH button names what it searches: SEARCH plus the source name (SPOTIFY, NAS ... proper nouns) on a second line. The name is drawn by CSS from data-s
// (like the home strip tiles), so screens and tests that look for a source by its text do not find the button. Plain SEARCH when no source is known.
export const searchBtn = (source, attrs) => {
  const nm = CAPS[source]?.name;
  return h('button', { ...attrs, 'aria-label': t('SEARCH') + (nm ? ' ' + nm : '') }, h('span', { class: 'sl1' }, t('SEARCH')), nm ? h('span', { class: 'sl2', 'data-s': nm }) : null);
};
const IN_CONTEXT = /^(spotify:(album|playlist):[A-Za-z0-9]+|nas:(album|dir|dlna):.+)$/;
const DETAIL = /^(spotify:(album|playlist|artist):|nas:(album|artist|dir|dlna):)/;
const SEE_ALL = { 'spotify:recent': N_('SEE ALL RECENT'), 'spotify:playlists': N_('SEE ALL PLAYLISTS'), 'spotify:saved_albums': N_('SEE ALL SAVED ALBUMS') };   // full strings: Swedish needs different words (VISA ALLA SENAST SPELADE)
const ALL = { 'spotify:recent': N_('RECENT'), 'spotify:playlists': N_('PLAYLISTS'), 'spotify:saved_albums': N_('SAVED ALBUMS') };   // home section -> full list (English; shown through t())
// Fixed texts of the browse tree (the roots and library shortcuts the backend makes: `label: true`, and the NAS server rows, "SAMBA · OFFLINE") are
// translated; names of music, artists, folders and servers are not.
const fixed = i => !!(i && (i.label || /^nas:server:/.test(i.uri || '')));
const nm = i => (i?.label ? tr(i.name) : i?.name) || ' ';
const sub = (s, i) => {
  const x = String(s || ' ').replace(/(\d+) tracks$/, (m, n) => t('{n} TRACKS', { n })).replace(/^(\d+) ITEMS$/, (m, n) => t('{n} ITEMS', { n }));      // a playlist's "N tracks" comes ready-made from the backend
  return fixed(i) ? x.split(' · ').map(tr).join(' · ') : x;
};
const MAX_REVERSE = 1000;                                   // rows: a longer list is not loaded whole to be reversed
// REVERSE is remembered per list kind ("spotify:playlist", "nas:dir", ...) in localStorage, not per list.
const revKey = path => String(path || '').split(':').slice(0, 2).join(':');
const revGet = path => { try { return !!JSON.parse(localStorage.getItem('amber.reverse') || '{}')[revKey(path)]; } catch { return false; } };
function revSet(path, on) {
  try { const m = JSON.parse(localStorage.getItem('amber.reverse') || '{}'); if (on) m[revKey(path)] = true; else delete m[revKey(path)]; localStorage.setItem('amber.reverse', JSON.stringify(m)); } catch { /* private mode */ }
}
const covers = new Map();                                   // "url|g" -> dithered canvas (so re-rendered lists do not reload)

export function createBrowse(ctx) {
  let stack = [], serial = 0, cur = null, focusItems = [], root = null, list = null, crumbEl = null, input = null, revBtn = null, headEls = [], headN = 0, sheet = null, obs = null, more = null, returnTo = null;
  let searchTimer = 0, searchToken = 0;
  const api = { build, update, sig, back, openRoot, openSearch, open, openFrom, search, sheetOpen: () => !!sheet, get stack() { return stack; } };
  ctx.browse = api;

  const frame = o => ({ id: String(++serial), items: [], sections: null, header: null, next: null, loading: false, error: null, signin: false,
    loaded: false, scroll: 0, idx: null, ...o });
  const signedIn = () => store.state?.spotify?.signed_in;
  const fail = e => (ctx.fail ? ctx.fail(e) : ctx.note(errText(e)));

  // a source that is not set up: no note, the tap leads to where it is set up (its SRC settings page; NAS: the SRC list with its ADD)   // impl-notes
  const setup = source => ctx.go('src', source === 'nas' ? null : source);
  // ------------------------------------------------------------------ navigation
  function show(f) { cur = f; ctx.go('browse', f.id); }
  function leave() { if (cur && list) { cur.scroll = list.scrollTop; cur.idx = focus.index(); } closeSheet(true); }
  function openRoot(source = 'spotify') {
    if (returnTo) { stack = []; returnTo = null; }          // impl-jump: a page opened from NOW is not resumed from SRC
    const caps = CAPS[source];
    if (!caps?.ready) return setup(source);
    if (stack.length && (stack[0].source || srcOf(stack[0].path)) === source) return show(stack.at(-1));          // resume where we left
    // YOUTUBE has no library to browse: its root is the search
    stack = [caps.search ? frame({ kind: 'search', source, q: '', groups: null, recent: [], label: 'SEARCH' }) : frame({ kind: 'page', path: caps.root, label: caps.name, rev: revGet(caps.root) })];       // labels: English, shown through tr()
    show(stack[0]);
  }
  // SRC header SEARCH: a fresh search frame (its BACK returns to SRC), whatever was browsed before
  function openSearch(source) {
    if (!CAPS[source]?.ready) return setup(source);
    leave(); returnTo = null;
    stack = [frame({ kind: 'search', source, q: '', groups: null, recent: [], label: 'SEARCH' })];
    show(stack[0]);
  }
  function open(item) {
    leave();
    const f = frame({ kind: 'page', path: item.uri, label: item.name, rev: revGet(item.uri) });
    stack.push(f); show(f);
  }
  // impl-jump: NOW > GO TO ALBUM / ARTIST. A fresh stack holding just that page; BACK (and the encoder long-press) from it returns to `tab`, not to SRC.
  function openFrom(item, tab) {
    leave();
    returnTo = tab || null;
    stack = [frame({ kind: 'page', path: item.uri, label: item.name, rev: revGet(item.uri) })];
    show(stack[0]);
  }
  function search(source = 'spotify') {
    leave();
    const f = frame({ kind: 'search', source, q: '', groups: null, recent: [], label: 'SEARCH' });
    stack.push(f); show(f);
  }
  // BACK button / Backspace: one level up, from the root to SRC. Encoder long-press (toRoot): same, but from the root go home.
  function back(fromEncoder) {
    if (sheet) return closeSheet();
    if (cur?.kind === 'search') input?.blur();
    leave();
    if (stack.length > 1) { stack.pop(); return show(stack.at(-1)); }
    stack = [];
    if (returnTo) { const r = returnTo; returnTo = null; return ctx.go(r); }          // impl-jump
    if (fromEncoder) ctx.home(); else ctx.go('src');
  }
  const crumbs = () => stack.map(f => tr(f.label || f.title || '')).filter(Boolean);

  // ------------------------------------------------------------------ view hooks
  function sig() { return `${cur?.id}/${signedIn()}/${authState()}/${cur?.error ? failPart(netDown(cur.error)) : ""}`; }      // impl-states: the cause line follows the network state
  function update() {
    if (cur?.signin && signedIn()) { cur.signin = false; cur.error = null; if (cur.kind === 'page') load(cur); else runSearch(cur.q, true); }
  }
  function build(items) {
    if (!cur) cur = stack.at(-1) || null;
    focusItems = items;
    obs?.disconnect(); more?.disconnect();
    list = h('div', { class: 'blist scroll' });
    let head;
    if (cur?.kind === 'search') {
      input = h('input', { class: 'sfield', type: 'text', placeholder: t('SEARCH'), autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', value: cur.q });
      input.addEventListener('input', () => { cur.q = input.value; clearTimeout(searchTimer); searchTimer = setTimeout(() => runSearch(cur.q), DEBOUNCE_MS); });
      input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); input.blur(); clearTimeout(searchTimer); runSearch(cur.q, true); remember(cur.q); } });
      const tog = ['spotify', 'nas', 'youtube'].map(s => {
        const ok = CAPS[s].ready;
        return h('button', { class: 'btn stog' + (cur.source === s ? ' on' : '') + (ok ? '' : ' d'), 'data-source': s,
          onclick: () => (ok ? (cur.source = s, runSearch(cur.q, true), head2()) : setup(s)) }, (ok ? '' : '+ ') + CAPS[s].name);
      });
      head = subhead(ctx, [], '', () => api.back(false), input, h('div', { class: 'stoggle' }, tog));
      head.querySelector('.crumb').remove();
      headEls = [head.querySelector('.bk'), ...head.querySelectorAll('.stog')];
      if (!cur.q && !cur.recentLoaded) loadRecent();
      if (!cur.q && !cur.autofocused) { cur.autofocused = true; setTimeout(() => input?.isConnected && input.focus(), 60); }
    } else {
      revBtn = h('button', { class: 'btn big brev', 'data-act': 'reverse', onclick: () => toggleRev(cur), hidden: true }, t('REVERSE'));
      head = subhead(ctx, [], crumbs(), () => api.back(false), revBtn,
        searchBtn(srcOf(cur.path), { class: 'btn big hsearch', 'data-act': 'search', onclick: () => { if (!cur?.error) api.search(srcOf(cur.path)); } }));
      crumbEl = head.querySelector('.crumb');
      headEls = [head.querySelector('.bk'), revBtn, head.lastElementChild];
    }
    root = h('div', { class: 'br' }, head, list);
    if (cur?.kind === 'page' && !cur.loaded && !cur.loading) load(cur);
    list.addEventListener('scroll', () => { if (cur) cur.scroll = list.scrollTop; }, { passive: true });
    renderBody(true);
    // Restore scroll and cursor once the router has attached this view and called focus.set(). A microtask runs right after that, before any
    // input event; a requestAnimationFrame here could fire after the first encoder turns and snap the cursor back (flaky encoder test).
    const f0 = cur;
    queueMicrotask(() => { if (cur === f0 && list.isConnected) { list.scrollTop = f0.scroll; focus.setIndex(f0.idx ?? headN); } });
    return root;
  }
  function head2() {                                           // search source toggle changed: repaint it
    root?.querySelectorAll('.stog').forEach(b => b.classList.toggle('on', b.dataset.source === cur.source)); }

  // ------------------------------------------------------------------ data
  async function load(f, append = false) {
    if (f.loading) return;
    if (srcOf(f.path) === 'spotify' && signedIn() === false) { f.signin = true; f.loaded = true; if (f === cur) renderBody(); return; }
    f.loading = true; f.error = null; f.signin = false;
    if (f === cur) renderBody();
    try {
      const p = await ctx.cmd('browse.open', { path: f.path, offset: append ? f.next : 0 });
      if (!append) { f.items = []; f.header = p.header || null; f.sections = p.sections || null; f.title = p.title; f.view = p.view || null; f.addPath = p.add_path || null; f.picker = !!p.picker; }
      f.items.push(...(p.items || []));
      f.next = p.next_offset ?? null; f.unavailable = p.unavailable || [];
      f.loaded = true;
    } catch (e) {
      f.error = String(e.message || e); f.signin = /not signed in/i.test(f.error); f.loaded = true;
    } finally {
      f.loading = false;
      if (f.rev && f.next != null && !f.error) {                        // REVERSE needs the whole list: keep loading pages (capped)
        if (f.items.length >= MAX_REVERSE) { f.rev = false; revSet(f.path, false); f.tooLong = true; }
        else queueMicrotask(() => load(f, true));
      }
      if (f === cur) { if (crumbEl && f.title) setCrumb(ctx, crumbEl, crumbs()); renderBody(); }
    }
  }
  // REVERSE: the order is flipped in the shell over the whole list. The backend pages (50 Spotify / 100 NAS rows) cannot be sorted from the end,
  // so the remaining pages are loaded first (up to MAX_REVERSE rows) and the list shows LOADING... meanwhile.
  function toggleRev(f) {
    f.rev = !f.rev; revSet(f.path, f.rev);
    if (list) { list.scrollTop = 0; f.scroll = 0; f.idx = null; }
    if (f.rev && f.next != null && !f.loading && !f.error) load(f, true);
    renderBody(); if (list) focus.setIndex(headN);
  }
  // impl-nasroot: REVERSE only where order matters: a list of more than REV_MIN rows, never an album (its tracks are in disc order).
  const REV_MIN = 8, ALBUM = /^(spotify:album:|nas:album:)/;
  const reversible = f => f.kind === 'page' && !f.sections && !f.signin && f.items.length > REV_MIN && !(ALBUM.test(f.path || '') || f.header?.type === 'album');
  // impl-nasroot: a category row (ARTISTS, ALBUMS, FOLDERS, a library root, a folder) with no picture of its own is a plain row: no repeated placeholder tile, no '...'
  const plain = i => !!i.browsable && !i.image && (!!i.label || i.type === 'folder');

  function runSearch(q, now) {
    const f = cur; if (!f || f.kind !== 'search') return;
    q = (q || '').trim(); const my = ++searchToken;
    f.error = null; f.signin = false;
    if (!q) { f.groups = null; f.loading = false; renderBody(false, true); return; }
    if (f.source === 'spotify' && signedIn() === false) { f.signin = true; f.groups = null; renderBody(false, true); return; }
    f.loading = true; renderBody(false, true);
    ctx.cmd('browse.search', { q, source: f.source, offset: 0 }).then(p => {
      if (my !== searchToken || f !== cur) return;
      f.groups = (p.sections || []).map(s => ({ title: s.title, type: s.title.slice(0, -1).toLowerCase(), items: s.items, offset: SEARCH_PAGE, more: s.items.length >= SEARCH_PAGE, loading: false }));
      f.notice = (p.sections || []).length ? '' : t('NO RESULTS');
    }).catch(e => { if (my === searchToken) { f.error = String(e.message || e); f.signin = /not signed in/i.test(f.error); } })
      .finally(() => { if (my === searchToken) { f.loading = false; if (f === cur) renderBody(); } });
  }
  async function moreGroup(g) {
    const f = cur; if (g.loading) return; g.loading = true; renderBody();
    try {
      const p = await ctx.cmd('browse.search', { q: f.q.trim(), source: f.source, types: [g.type], offset: g.offset });
      g.items.push(...(p.items || [])); g.offset = p.next_offset ?? g.offset; g.more = p.next_offset != null && (p.items || []).length > 0;
    } catch (e) { fail(e); } finally { g.loading = false; if (f === cur) renderBody(); }
  }
  // Last 8 queries: the backend keeps them (state.json); localStorage is the fallback.
  async function loadRecent() {
    const f = cur; f.recentLoaded = true;
    try { f.recent = await ctx.cmd('browse.recent_queries', f.source === 'youtube' ? { source: 'youtube' } : {}); }
    catch { try { f.recent = JSON.parse(localStorage.getItem('amber.recentQueries') || '[]'); } catch { f.recent = []; } }
    if (f === cur) renderBody();
  }
  function remember(q) {
    q = (q || '').trim(); if (!q) return;
    const f = cur;                                                  // the frame may have changed when the answer arrives
    ctx.cmd('browse.recent_queries', f?.source === 'youtube' ? { add: q, source: 'youtube' } : { add: q }).then(r => { if (f) f.recent = r; }).catch(() => {
      try { const l = [q, ...JSON.parse(localStorage.getItem('amber.recentQueries') || '[]').filter(x => x !== q)].slice(0, 8); localStorage.setItem('amber.recentQueries', JSON.stringify(l)); } catch { /* private mode */ }
    });
  }

  // ------------------------------------------------------------------ rendering
  function paintCover(cv) {
    const url = cv.dataset.url || '', g = +cv.dataset.g, key = coverStyle() + '|' + url + '|' + g;
    const draw = src => cv.getContext('2d').drawImage(src, 0, 0);
    if (covers.has(key)) return draw(covers.get(key));
    ditherCover(url, g).then(src => { if (covers.size > 400) covers.delete(covers.keys().next().value); if (!src.isPlaceholder) covers.set(key, src); draw(src); });
  }
  function cover(url, size) {
    const cv = h('canvas', { class: 'cv', width: size, height: size, 'data-url': url || '', 'data-g': size });
    obs.observe(cv); return cv;
  }

  function section(title, dim) { return h('div', { class: 'bsec' + (dim ? ' d' : '') }, title); }
  function note(text, cls = '') { return h('div', { class: 'bnote ' + cls }, text); }
  function pressRow(cls, label, fn, right) {
    const el = h('div', { class: 'brow util ' + cls, role: 'button', onclick: fn }, h('span', { class: 'nm' }, label), right ? h('span', { class: 'rt' }, right) : null);
    focusItems.push({ el, kind: 'press', activate: fn });
    return el;
  }

  // Tap = act; a long press (500 ms) opens the action sheet of a playable item. Shared by list rows and tiles.
  function bindPress(el, item, f, index, act, canSheet = item.playable) {
    let timer = 0, longed = false, sx = 0, sy = 0;
    el.addEventListener('pointerdown', e => {
      longed = false; sx = e.clientX; sy = e.clientY;
      if (!canSheet) return;
      timer = setTimeout(() => { longed = true; if (f === cur) openSheet(item, f, index); }, LONG_MS);
    });
    const cancel = () => clearTimeout(timer);
    el.addEventListener('pointermove', e => { if (Math.hypot(e.clientX - sx, e.clientY - sy) > 10) cancel(); });
    el.addEventListener('pointerup', cancel); el.addEventListener('pointercancel', cancel); el.addEventListener('pointerleave', cancel);
    el.addEventListener('click', () => { if (longed) { longed = false; return; } if (f.kind === 'search') remember(f.q); act(); });
    el.addEventListener('contextmenu', e => e.preventDefault());
  }

  // impl-sheet: two 64 x 64 buttons at the right edge of a playable row. '+' = ADD TO QUEUE straight away (tracks, videos); '...' = the full sheet (all playable
  // rows). Tap on a track row plays from there, a long press opens the sheet too. The encoder pushes a row to open the sheet (it reaches every action there).
  function plusBtn(item, f, index) {
    const b = h('button', { class: 'btn plus', 'data-act': 'queue', 'aria-label': t('ADD TO QUEUE'), onclick: e => { e.stopPropagation(); runAction({ args: { uri: item.uri, action: 'queue' } }, item); } }, '+');
    b.addEventListener('pointerdown', e => e.stopPropagation());              // not the start of a long press on the row
    return b;
  }
  function moreBtn(item, f, index) {
    const b = h('button', { class: 'btn more', 'data-act': 'actions', 'aria-label': t('MORE'), onclick: e => { e.stopPropagation(); openSheet(item, f, index); } }, '...');
    b.addEventListener('pointerdown', e => e.stopPropagation());
    return b;
  }
  // impl-rowplay (UX2-04): a 64 x 64 PLAY triangle on collection rows (album, playlist, artist), in place of the dead '>' chevron. Same command as the sheet's PLAY NOW.
  // The row still opens the detail. It is its own encoder stop, right after its row.
  const playNow = (item, f, index) => { const a = actionsFor(item, f, index)[0]; if (a) runAction(a, item); };
  function playBtn(item, f, index) {
    const b = h('button', { class: 'btn rplay', 'data-act': 'play', 'aria-label': t('PLAY'), onclick: e => { e.stopPropagation(); playNow(item, f, index); } }, h('span', { class: 'tri' }));
    b.addEventListener('pointerdown', e => e.stopPropagation());
    return b;
  }
  const directQueue = item => (item.type === 'track' || item.kind === 'video') && !!(CAPS[srcOf(item.uri)] || {}).queue;
  const loadingNote = () => h('div', { class: 'bnote d ldg' }, t('LOADING...'));

  // impl-notes: what was queued this session, per URI: {queue: n, next: n} taps. Persistent feedback for ADD TO QUEUE / PLAY NEXT: a tag on the row and the
  // sheet buttons turning into IN QUEUE (n). Cleared only by a reload; the real queue length is on NOW's QUEUE button.
  const queuedBy = new Map();
  const queuedN = uri => { const q = queuedBy.get(uri); return q ? q.queue + q.next : 0; };
  const qTagText = n => (n > 1 ? t('QUEUED x{n}', { n }) : t('QUEUED'));
  function paintQTag(el, uri) {
    const n = queuedN(uri); let tag = el.querySelector('.qdone');
    if (!n) { tag?.remove(); return; }
    if (!tag) { tag = h('span', { class: 'qdone' }); el.querySelector('.sb')?.append(tag); }
    tag.textContent = qTagText(n);
    el.querySelector('.plus')?.classList.add('done');
  }
  // one 72 px list row
  function rowEl(item, f, index) {
    const tap = () => { const a = actionsFor(item, f, index)[0]; if (a) runAction(a, item); };         // impl-sheet: a track row plays from here
    const act = () => (item.browsable ? open(item) : item.unplayable ? null : item.type === 'track' && !item.kind ? tap() : openSheet(item, f, index));
    const push = () => (item.browsable ? open(item) : item.unplayable ? null : openSheet(item, f, index));
    const pl = plain(item);
    const rp = item.browsable && item.playable && !item.unplayable && !item.label;              // impl-rowplay: collection rows get PLAY
    const el = h('div', { class: 'brow' + (item.browsable ? ' br-b' : ' br-t') + (item.unplayable ? ' dim' : '') + (pl ? ' plainrow' : ''), role: 'button', 'data-uri': item.uri },
      pl ? null : cover(item.image, 56),
      h('div', { class: 'tx' }, h('div', { class: 'nm' }, nm(item)), h('div', { class: 'sb d' }, [item.unplayable ? t('NOT PLAYABLE') : sub(item.subtitle, item).trim(), !item.browsable && item.duration_ms ? mmss(item.duration_ms / 1000) : ''].filter(Boolean).join(' · ') || ' ')),
      item.browsable && !rp ? h('div', { class: 'rt d' }, '>') : null,
      rp ? playBtn(item, f, index) : null,
      item.playable && !item.unplayable && directQueue(item) ? plusBtn(item, f, index) : null,
      item.playable && !item.unplayable && !(item.label && item.browsable) ? moreBtn(item, f, index) : null);
    paintQTag(el, item.uri);
    bindPress(el, item, f, index, act);
    focusItems.push({ el, kind: 'press', activate: push, uri: item.uri });
    if (rp) focusItems.push({ el: el.querySelector('.rplay'), kind: 'press', activate: () => playNow(item, f, index), uri: item.uri });
    return el;
  }

  // ---- favourite playlists: tiles (library PLAYLISTS) and the ADD picker (check rows)
  const favMeta = it => ({ name: it.name, subtitle: it.subtitle, image: it.image });
  function favChanged() {                         // pages that list favourites reload when we come back to them
    for (const f of stack) if (f.kind === 'page' && (f.path === 'spotify:playlists' || f.path === 'spotify:home')) f.loaded = false;
  }
  async function setFav(item, on) {
    try {
      await ctx.cmd('browse.favourite', { uri: item.uri, on, ...favMeta(item) });
      favChanged();
      return true;
    } catch (e) { fail(e); return false; }
  }
  function tileEl(item, f, index) {
    const act = () => open(item);
    const el = h('div', { class: 'tile', role: 'button', 'data-uri': item.uri },
      cover(item.image, 144), h('div', { class: 'tn' }, nm(item)));
    bindPress(el, item, f, index, act, true);
    focusItems.push({ el, kind: 'press', activate: act, uri: item.uri });
    return el;
  }
  function addTile(f) {
    const act = () => open({ uri: f.addPath, name: 'ADD PLAYLISTS' });          // the crumb is translated by tr()
    const el = h('div', { class: 'tile add', role: 'button', 'data-act': 'add', onclick: act }, h('div', { class: 'tplus' }, '+'), h('div', { class: 'tn' }, t('ADD')));
    focusItems.push({ el, kind: 'press', activate: act });
    return el;
  }
  function tilesBody(f, kids) {
    const n = f.items.length, wait = f.rev && f.next != null && !f.error;
    const cells = [];
    if (f.addPath) cells.push(addTile(f));
    if (!wait) f.items.forEach((it, i) => { const k = f.rev ? n - 1 - i : i; cells.push(tileEl(f.items[k], f, k)); });
    kids.push(h('div', { class: 'tgrid' }, cells));
    if (wait && !f.loading) kids.push(loadingNote());
    if (f.loaded && !n && !f.error && !f.loading) kids.push(note(t('NO FAVOURITE PLAYLISTS YET: TAP + TO CHOOSE SOME'), 'd'));
  }
  function pickerRow(item, f, index) {
    const chk = h('span', { class: 'chk' + (item.favourite ? ' on' : '') });
    const act = async () => {
      const on = !item.favourite;
      item.favourite = on; chk.classList.toggle('on', on);
      if (!(await setFav(item, on))) { item.favourite = !on; chk.classList.toggle('on', !on); }
    };
    const el = h('div', { class: 'brow pick br-t', role: 'button', 'data-uri': item.uri, 'aria-checked': String(!!item.favourite), onclick: act },
      cover(item.image, 56),
      h('div', { class: 'tx' }, h('div', { class: 'nm' }, nm(item)), h('div', { class: 'sb d' }, sub(item.subtitle, item))),
      h('div', { class: 'rt' }, chk));
    focusItems.push({ el, kind: 'press', activate: act, uri: item.uri });
    return el;
  }

  // Account banner at the top of a Spotify page (reauth / expired / refresh failed, with SIGN IN); true when one was added.
  function topBanner(f, kids) {
    if (f.signin || (f.kind === 'search' ? f.source : srcOf(f.path)) !== 'spotify') return false;
    const b = authBanner(ctx, focusItems);
    if (b) kids.push(b);
    return !!b;
  }
  // Which part failed, from what the store knows: our own link to the network, or the service behind it.
  function failPart(netErr) {
    const n = store.state?.network;
    const online = !n || n.ethernet?.connected || n.wifi?.state === 'connected';
    if (!online) return n.wifi?.connecting ? 'WI-FI IS CONNECTING, NOT ONLINE YET' : 'AMBER IS OFFLINE: CHECK WI-FI OR CABLE';
    return netErr ? 'AMBER IS ONLINE, THE SERVICE DID NOT ANSWER' : 'AMBER IS ONLINE, THE SERVICE REPORTED AN ERROR';
  }
  function status(f, empty, banner) {
    const out = [];
    if (f.reauth && !f.signin && !banner) {
      const go = () => ctx.cmd('spotify.login').catch(fail);
      out.push(pressRow('reauth', t('SIGN IN AGAIN (NEW PERMISSION)'), go));
    }
    if (f.signin) {
      const go = () => ctx.cmd('spotify.login').catch(fail);
      const what = authState() === 'expired' ? t('SPOTIFY SESSION EXPIRED') : t('NOT SIGNED IN');
      out.push(h('div', { class: 'bcenter' }, h('div', {}, what), h('button', { class: 'btn big signin', onclick: go }, t('SIGN IN TO SPOTIFY'))));
      focusItems.push({ el: out.at(-1).querySelector('button'), kind: 'press', activate: go });
    } else if (f.error) {
      const off = netDown(f.error), src = f.kind === 'search' ? f.source : srcOf(f.path), spot = off && src === 'spotify';
      const retry = () => (f.kind === 'search' ? runSearch(f.q, true) : load(f, f.items.length > 0 && f.next != null));
      const btn = h('button', { class: 'btn big retry', 'data-act': 'retry', onclick: retry }, t('RETRY'));
      out.push(h('div', { class: 'bcenter neterr' }, h('div', { class: 'em' }, spot ? t('NETWORK DOWN: CANNOT REACH SPOTIFY') : t('COULD NOT LOAD: {why}', { why: tr(f.error).toUpperCase().slice(0, 60) })),
        h('div', { class: 'd ec' }, t(failPart(off))), btn, h('div', { class: 'd es' }, t('SEARCH IS OFF UNTIL THIS WORKS'))));
      focusItems.push({ el: btn, kind: 'press', activate: retry });
    } else if (f.loading) out.push(loadingNote());
    else if (empty) out.push(note(empty, 'd'));
    return out;
  }

  function renderBody(initial, top) {
    if (!cur || !list || (!initial && !list.isConnected)) return;          // a late response for a screen we have left
    const f = cur, keep = top ? 0 : list.scrollTop, keepIdx = top ? null : focus.index();       // `top`: new content (a new search) starts at the top
    obs?.disconnect(); more?.disconnect();
    obs = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) { obs.unobserve(e.target); paintCover(e.target); } }), { root: list, rootMargin: '240px' });
    more = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting) && f === cur && !f.loading && f.next != null && !f.error) load(f, true); }, { root: list, rootMargin: '320px' });
    focusItems.length = 0;
    if (revBtn) revBtn.hidden = !reversible(f);
    const sb = headEls.find(el => el?.dataset?.act === 'search');
    if (sb) sb.classList.toggle('dis', !!f.error);           // impl-states: SEARCH cannot work while the page itself failed to load (the error block says so)
    for (const el of headEls) if (el && !el.hidden && !(el === sb && f.error)) focusItems.push({ el, kind: 'press', activate: () => el.click() });
    headN = focusItems.length;      // the header buttons, in reading order, before the rows
    const kids = [];
    if (f.kind === 'search') searchBody(f, kids); else pageBody(f, kids);
    list.replaceChildren(...kids);
    list.scrollTop = keep;
    if (revBtn) { revBtn.hidden = !reversible(f); revBtn.classList.toggle('is-on', !!f.rev); revBtn.textContent = (f.rev ? '[X] ' : '') + t('REVERSE'); }
    if (sheet) return;                                        // the action sheet owns the encoder until it closes (closeSheet restores)
    focus.set(focusItems); focus.setIndex(keepIdx ?? headN); ctx.syncInput?.();
  }

  function pageBody(f, kids) {
    const banner = topBanner(f, kids);
    if (f.header && DETAIL.test(f.path)) kids.push(detail(f));
    if (f.sections) {
      let shown = 0;
      for (const s of f.sections) {
        if ((s.notice || /NOT CONFIGURED/.test(s.title)) && !s.items.length) { kids.push(h('div', { class: 'bcenter' }, h('div', {}, tr(s.title)))); shown++; continue; }
        if (!s.items.length) continue;                       // unavailable / empty endpoint: hide the section
        shown++;
        kids.push(section(tr(s.title), true));
        const capped = s.path && s.items.length > HOME_ROWS;
        (capped ? s.items.slice(0, HOME_ROWS) : s.items).forEach((it, i) => kids.push(rowEl(it, f, i)));
        if (s.path) { const nm = ALL[s.path] || s.title; kids.push(pressRow('all', SEE_ALL[s.path] ? t(SEE_ALL[s.path]) : t('SEE ALL {name}', { name: tr(nm) }), () => open({ uri: s.path, name: nm }), '>')); }
      }
      if (f.loaded && !shown && !f.signin && !f.error) kids.push(note(t('NOTHING HERE YET'), 'd'));
    } else {
      const n = f.items.length, wait = f.rev && f.next != null && !f.error;       // reversed: only once the whole list is here
      const mk = f.picker ? pickerRow : rowEl;
      if (f.tooLong) kids.push(note(t('LIST TOO LONG TO REVERSE'), 'd toolong'));       // impl-notes: a permanent line at the top, was a timed note
      if (f.view === 'tiles') tilesBody(f, kids);
      else if (!wait) f.items.forEach((it, i) => { const k = f.rev ? n - 1 - i : i; kids.push(mk(f.items[k], f, k)); });
      else if (!f.loading) kids.push(loadingNote());
    }
    const unavail = f.loaded && !f.items.length && !f.sections && (f.unavailable || []).length && !f.error;
    kids.push(...status(f, f.loaded && !f.items.length && !f.sections && f.view !== 'tiles' ? (unavail ? t('NOT AVAILABLE FOR THIS ACCOUNT') : t('NOTHING HERE')) : null, banner));
    if (f.next != null && !f.error && !f.rev) { const s = h('div', { class: 'sentinel' }); kids.push(s); more.observe(s); }
  }

  function detail(f) {
    const hd = f.header, canPlay = CAPS[srcOf(hd.uri)]?.ready;
    const play = shuffle => () => runAction({ args: { uri: hd.uri, action: 'now', shuffle }, go: true }, hd);
    const pb = h('button', { class: 'btn big on', 'data-primary': '1', onclick: play(false) }, t('PLAY')), sb = h('button', { class: 'btn big', onclick: play(true) }, t('SHUFFLE'));
    const fav = hd.type === 'playlist' && typeof hd.favourite === 'boolean';
    const toggle = async () => { const on = !hd.favourite; if (await setFav(hd, on)) { hd.favourite = on; if (f === cur) renderBody(); } };
    const fb = fav ? h('button', { class: 'btn big favb st' + (hd.favourite ? ' is-on' : ''), 'data-act': 'favourite', onclick: toggle }, (hd.favourite ? '[X] ' : '[ ] ') + t('FAVOURITE')) : null;
    if (canPlay) { focusItems.push({ el: pb, kind: 'press', activate: play(false) }, { el: sb, kind: 'press', activate: play(true) }); }
    if (fb) focusItems.push({ el: fb, kind: 'press', activate: toggle });
    const cv = cover(hd.image, 128); cv.classList.add('big');
    return h('div', { class: 'bdetail' }, h('div', { class: 'cover' }, cv),
      h('div', { class: 'dinfo' }, h('div', { class: 'dn' }, nm(hd)), h('div', { class: 'ds d' }, sub(hd.subtitle, hd)),
        h('div', { class: 'spacer' }), canPlay ? h('div', { class: 'dbtn' }, pb, sb, fb) : null));
  }

  function searchBody(f, kids) {
    if (f.signin) return kids.push(...status(f));
    const banner = topBanner(f, kids);
    if (!f.q.trim()) {
      if (f.recent?.length) {
        kids.push(section(t('RECENT SEARCHES'), true));
        const chips = [];
        if (f.source === 'youtube') {                               // impl-lib (UX2-23): YouTube lists its last 20 searches as rows, one tap reruns it
          for (const q of f.recent) {
            const go = () => { f.q = q; input.value = q; clearTimeout(searchTimer); runSearch(q, true); remember(q); };
            const row = pressRow('recentq', q.toUpperCase(), go, '>');
            row.dataset.q = q;
            kids.push(row);
          }
          return;
        }
        for (const q of f.recent) {                                 // recent searches as chips: one tap runs it
          const go = () => { f.q = q; input.value = q; clearTimeout(searchTimer); runSearch(q, true); };
          const el = h('button', { class: 'btn schip', 'data-q': q, onclick: go }, q.toUpperCase());
          focusItems.push({ el, kind: 'press', activate: go });
          chips.push(el);
        }
        kids.push(h('div', { class: 'schips' }, chips));
      } else kids.push(note(t('TYPE TO SEARCH {name}', { name: CAPS[f.source].name }), 'd'));
      return;
    }
    for (const g of f.groups || []) {
      if (!g.items.length) continue;
      kids.push(section(tr(g.title), true));
      g.items.forEach((it, i) => kids.push(rowEl(it, f, i)));
      if (g.more) kids.push(pressRow('all', g.loading ? t('LOADING...') : t('MORE'), () => moreGroup(g), '>'));
    }
    kids.push(...status(f, null, banner));
    if (f.groups && !f.groups.length && !f.loading && !f.error) {        // an empty result is a block, not one thin line
      kids.push(h('div', { class: 'bcenter nores' }, h('div', {}, t('NO RESULTS')), h('div', { class: 'd' }, t('NOTHING FOUND IN {name} FOR "{q}"', { name: CAPS[f.source].name, q: f.q.trim().toUpperCase().slice(0, 30) })),
        h('div', { class: 'd' }, t('TRY ANOTHER SPELLING OR SOURCE'))));
    }
  }

  // ------------------------------------------------------------------ actions
  // The tracks shown AFTER row `index` (an index into f.items) in the order on screen (REVERSE flips it): what PLAY FROM HERE must play next.
  function followingUris(f, index) {
    const after = f.rev ? f.items.slice(0, index).reverse() : f.items.slice(index + 1);
    return after.filter(i => i.type === 'track' && i.uri && !i.unplayable && /^spotify:track:/.test(i.uri)).slice(0, 50).map(i => i.uri);
  }
  function actionsFor(item, f, index) {
    const caps = CAPS[srcOf(item.uri)] || {}, a = [];
    const add = (label, args, extra = {}) => a.push({ label, args, ...extra });
    if (item.kind === 'video') {                                    // YouTube: the video, or only its sound; the default mode is a setting
      add(t('PLAY'), { uri: item.uri, action: 'now', audio: false }, { go: true });
      add(t('PLAY AUDIO ONLY'), { uri: item.uri, action: 'now', audio: true }, { go: true });
      add(t('PLAY NEXT'), { uri: item.uri, action: 'next' });
      add(t('ADD TO QUEUE'), { uri: item.uri, action: 'queue' });
    } else if (item.type === 'track') {
      if (caps.fromHere && IN_CONTEXT.test(f.path || '') && f.kind === 'page') add(t('PLAY FROM HERE'), { path: f.path, action: 'from_here', from_item_id: item.uri, index, following: followingUris(f, index), ...(f.rev ? { order: 'reverse' } : {}) }, { go: true });
      add(t('ONLY THIS TRACK'), { uri: item.uri, action: 'now' }, { go: true });
      if (caps.next) add(t('PLAY NEXT'), { uri: item.uri, action: 'next' });
      if (caps.queue) add(t('ADD TO QUEUE'), { uri: item.uri, action: 'queue' });
    } else {
      add(t('PLAY NOW'), { uri: item.uri, action: 'now', shuffle: false }, { go: true });
      if (caps.shuffle) add(t('SHUFFLE'), { uri: item.uri, action: 'now', shuffle: true }, { go: true });
      if (item.type !== 'artist' && caps.next) add(t('PLAY NEXT'), { uri: item.uri, action: 'next' });
      if (item.type !== 'artist' && caps.queue) add(t('ADD TO QUEUE'), { uri: item.uri, action: 'queue' });
      if (item.type === 'playlist' && item.favourite) add(t('REMOVE FROM FAVOURITES'), null, { fav: item });
    }
    return a;
  }
  function needReauth() {                                          // only when a player action needed the new permission
    if (cur) { cur.reauth = true; if (!sheet) renderBody(); }
  }
  async function runAction(act, item, btn) {
    if (!(act.args && (act.args.action === 'next' || act.args.action === 'queue'))) closeSheet();
    if (act.fav) { if (await setFav(act.fav, false) && cur) load(cur); return; }
    try {
      const r = (await ctx.cmd('browse.play', act.args)) || {};
      const a = act.args.action;
      if (a === 'next' || a === 'queue') {
        if (r.needs_reauth) needReauth();
        // several tracks are added in the background (the backend reply is immediate). Persistent result, no timer and no auto-close: the pressed
        // sheet button reads IN QUEUE (n) (n = taps this session, so a double add shows), the row gets a QUEUED tag, NOW's QUEUE button the length.
        const uri = act.args.uri, q = queuedBy.get(uri) || { queue: 0, next: 0 };
        if (r.duplicate) { if (btn) btn.textContent = t('ALREADY ADDING'); }
        else if (r.added !== 0) {
          q[a]++; queuedBy.set(uri, q);
          if (btn) { btn.textContent = t('IN QUEUE ({n})', { n: q[a] }); btn.classList.add('done'); }
          list?.querySelectorAll('.brow').forEach(el => { if (el.dataset.uri === uri) paintQTag(el, uri); });
        }
        const src = srcOf(uri);
        ctx.cmd('queue.get', { source: src }).then(x => store.setQueue(x), () => {});          // the count on NOW follows at once, not at the next push
      } else {
        if (r.needs_reauth) needReauth();
        if (act.go) { cur.idx = focus.index(); ctx.go('now'); }
      }
    } catch (e) { closeSheet(); fail(e); }
  }
  function openSheet(item, f, index) {
    if (sheet) return;
    const acts = actionsFor(item, f, index);
    if (!acts.length) return;
    cur.scroll = list.scrollTop; cur.idx = focus.index();
    const items = [], close = () => closeSheet();
    const x = h('button', { class: 'btn sx', 'aria-label': 'close', onclick: close }, 'X');
    const btns = acts.map(a => {
      const qn = a.args && (a.args.action === 'next' || a.args.action === 'queue') ? queuedBy.get(item.uri)?.[a.args.action] || 0 : 0;
      const b = h('button', { class: 'btn big sbtn' + (qn ? ' done' : ''), onclick: () => runAction(a, item, b) }, qn ? t('IN QUEUE ({n})', { n: qn }) : a.label);
      items.push({ el: b, kind: 'press', activate: () => runAction(a, item, btns[acts.indexOf(a)]) });
      return b;
    });
    items.push({ el: x, kind: 'press', activate: close });
    const scrim = h('div', { class: 'scrim', onclick: close });
    const box = h('div', { class: 'sheet' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, item.name), x), h('div', { class: 'sgrid' }, btns));
    sheet = h('div', { class: 'sheetwrap' }, scrim, box);
    root.append(sheet);
    sheet.items = items; sheet.restore = focusItems.slice(); sheet.idx = focus.index();
    focus.set(items); focus.setIndex(0); focus.show();
    if (navigator.vibrate) try { navigator.vibrate(15); } catch { /* none */ }
  }
  function closeSheet(silent) {
    if (!sheet) return;
    const s = sheet; sheet = null; s.remove();
    if (silent) return;
    focus.set(focusItems); focus.setIndex(s.idx);
  }

  return api;
}
