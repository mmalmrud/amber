// NOW: title/artist/album, interpolated progress, cover dither, typewriter on track change.
import { store } from '../store.js';
import { focus } from '../focus.js';
import { h, mmss, pct, fmtDb } from '../dom.js';
import { showCover, ditherCover } from '../dither.js';
import { motion, marquee } from '../fx.js';
import { spotifyHint } from './src.js';
import { btConnected } from './bluetooth.js';
import { t, tr, errText, lang } from '../i18n.js';
import { sleepLeft, recordRecent } from './strip.js';      // impl-sleep (sleepLeft)
import { createSleep } from './sleep.js';          // impl-sleep
import { queueLabel } from '../qcount.js';          // impl-notes

// Nothing loaded on SPOTIFY: say what is missing (engine down / not paired) or how to start.
const hintText = s => spotifyHint(s) || t('CAST TO {name} FROM THE SPOTIFY APP', { name: store.get('spotify.device_name') || 'Amber' });

// Nothing loaded on BLUETOOTH: the connected phone (it has no AVRCP player), else how to pair one.
const btHint = s => { const c = btConnected(s); return c ? t('CONNECTED: {name}', { name: String(c.name || c.addr) }) : t('PAIR A PHONE: SRC > BLUETOOTH'); };

// A new track is announced when the player LOADS it, before its first sound. Measured on the Pi (NAS via MPD, quiet skip, capture RMS at
// CamillaDSP): the new title arrived 1.7-4.8 s after the skip, the sound only 10-15 s after it (DLNA fetch); MPD reports position 0.0 for
// the whole gap and the position starts counting when the sound does. So a track change that starts from position 0 while playing keeps the
// old title/cover/progress until the player reports progress (position >= PLAYED_S) or pauses, and until the new cover is loaded and converted
// in the current cover style (at most coverMaxMs). Fallbacks if no progress report comes: Soloist's lag is not measured (no phone to cast
// from during development), so Spotify uses a short guess, spotifyFallbackMs; other sources hold at most maxHoldMs (20 s, above the 15 s measured).
// only sources whose position restarts at 0 and then counts with the sound; USB, Bluetooth and YouTube have no such signal and update at once
const HOLD_SOURCES = ['spotify', 'nas'];
export const TIMING = { spotifyFallbackMs: 1500, maxHoldMs: 20000, coverMaxMs: 1500, playedS: 0.3, loadingMs: 1500 };

export function createNow(ctx) {
  const canvas = h('canvas', { width: 276, height: 276 });
  const glyph = h('span', { class: 'glyph' }, '[>]'), srcLab = h('span', { class: 'srcbadge' }), nowTxt = document.createTextNode(' ' + t('NOW PLAYING') + ' · ');
  const titleTxt = h('span'), cursor = h('i', { class: 'cursor off' });
  const title = h('div', { class: 'title mq' }, titleTxt, cursor);
  const artist = h('div', { class: 'artist' }), album = h('div', { class: 'album' });       // the title and the artist scroll; the album line wraps
  // impl-jump: the artist and album lines open that page in the source's browse (BACK there returns to NOW); no target = a plain line
  let jumpA = null, jumpB = null, lastFocus = [false, false, false, false];
  for (const [box, kind] of [[artist, 'artist'], [album, 'album']]) box.addEventListener('click', () => { const j = kind === 'artist' ? jumpA : jumpB; if (j) ctx.browse.openFrom(j, 'now'); });
  const fill = h('i'), pg = h('div', { class: 'pg' }, fill);
  const fail = e => (ctx.fail || (() => {}))(e);
  const tl = h('span'), td = h('span');
  const queueBtn = h('button', { class: 'btn big tb qbtn', onclick: () => ctx.openQueue() }, queueLabel(store.state?.now?.source));
  const playBtn = h('button', { class: 'btn big tb on', 'data-primary': '1', 'aria-label': 'play/pause', onclick: () => ctx.cmd('transport.toggle').catch(fail) });
  const volTxt = h('span'), volFill = h('i'), volBar = h('div', { class: 'volbox', role: 'slider', 'aria-label': 'volume' }, volFill, volTxt);
  const muteBtn = h('button', { class: 'btn big tb mutebtn', 'aria-label': 'mute', onclick: () => ctx.cmd('volume.mute', { on: !store.state?.volume?.muted }).catch(fail) }, t('MUTE'));
  const modes = h('span', { class: 'modes' });
  // impl-sleep: SLEEP button next to QUEUE/MUTE: opens NOW > SLEEP TIMER (OFF/15/30/60/90); while the timer runs it shows the time left
  const sleepTop = h('span'), sleepTime = h('small', { hidden: true });
  const sleepBtn = h('button', { class: 'btn big sleepbtn', 'aria-label': 'sleep timer', onclick: () => ctx.go('now', 'sleep') }, sleepTop, sleepTime);
  let sleepEl = null;
  function paintSleep() {
    const l = sleepLeft(), x = l == null ? '' : mmss(l);
    sleepBtn.classList.toggle('run', l != null); sleepTime.hidden = !x;
    if (sleepTime.textContent !== x) sleepTime.textContent = x;
    if (sleepTop.textContent !== t('SLEEP')) sleepTop.textContent = t('SLEEP');
  }
  // CHOOSE A SOURCE: the empty NOW screen has no live transport; this goes to SRC
  const chooseBtn = h('button', { class: 'btn big choose', onclick: () => ctx.go('src') }, t('CHOOSE A SOURCE'));
  // an error of this screen (STREAM STALLED from the YouTube player, a refused video command) takes the place of the album line
  const errLine = h('div', { class: 'errline', hidden: true }); let cmdErr = '', errT = 0;
  function showErr(msg) { cmdErr = msg; clearTimeout(errT); errT = setTimeout(() => { cmdErr = ''; paintErr(); }, 5000); paintErr(); }
  let lastState = null;
  function paintErr() { const msg = cmdErr || tr((lastState?.now?.source === 'usb' ? lastState?.usb?.error : '') || lastState?.youtube?.error || ''); errLine.textContent = msg; errLine.hidden = !msg; album.hidden = !!msg; if (!msg) wanderLines(); syncFocus(...lastFocus); }
  // YouTube: HOME (encoder long-press) turned the video off but the sound goes on; this brings the video back
  const vidBtn = h('button', { class: 'btn big tb vidbtn', style: 'display:none', onclick: () => ctx.cmd('youtube.video').catch(e => showErr(errText(e))) }, t('SHOW VIDEO'));
  const prevBtn = h('button', { class: 'btn big tb', 'aria-label': 'previous', onclick: () => ctx.cmd('transport.prev').catch(fail) }, '<<');
  const nextBtn = h('button', { class: 'btn big tb', 'aria-label': 'next', onclick: () => ctx.cmd('transport.next').catch(fail) }, '>>');
  const volDown = holdBtn('-', -1, 'volume down'), volUp = holdBtn('+', 1, 'volume up');
  const el = h('div', { class: 'now' },
    h('div', { class: 'top' },
      h('div', { class: 'cover' }, canvas),
      h('div', { class: 'info' },
        h('div', { class: 'lbl' }, glyph, nowTxt, srcLab, modes), title, artist, album, errLine, h('div', { class: 'spacer' }), chooseBtn, pg,      // impl-sleep: no sleep tag in .lbl any more
        h('div', { class: 'times' }, tl, td))),
    // bottom control band, anchored to the bottom edge: prev/play/next | QUEUE (SHOW VIDEO) | MUTE, volume -/bar/+ (every button >= 64 px high and wide)
    h('div', { class: 'transport' },
      prevBtn, playBtn, nextBtn,
      queueBtn, vidBtn, sleepBtn,      // impl-sleep
      muteBtn,
      volDown, volBar, volUp));

  // Volume - / +: a press steps at once, holding repeats and speeds up (every 280 ms, down to 70 ms; a bigger step after 1.5 s).
  // One command in flight at a time. A click without a preceding pointer press (the push button, a key) steps once.
  function holdBtn(label, dir, aria) {
    let timer = 0, t0 = 0, last = 0, busy = false, count = 0;
    const stop = () => { clearTimeout(timer); timer = 0; last = performance.now(); };
    const step = async () => {
      const held = performance.now() - t0, n = held > 1500 ? 2 : 1, first = count++ === 0;
      if (!busy) { busy = true; try { await ctx.cmd('volume.step', { steps: dir * n }); } catch (e) { fail(e); stop(); } finally { busy = false; } }
      if (timer) timer = setTimeout(step, first ? 450 : Math.max(70, 280 - held / 8));
    };
    const b = h('button', { class: 'btn big tb vb', 'aria-label': aria, onclick: () => { if (performance.now() - last > 400) ctx.cmd('volume.step', { steps: dir }).catch(fail); } }, label);
    b.addEventListener('pointerdown', () => { t0 = performance.now(); count = 0; timer = 1; step(); });
    for (const ev of ['pointerup', 'pointercancel', 'pointerleave']) b.addEventListener(ev, () => { if (timer) stop(); });
    return b;
  }
  // a tap or drag on a bar: x position -> 0..1
  function barDrag(bar, onMove, onEnd) {
    const frac = e => { const r = bar.getBoundingClientRect(); return Math.max(0, Math.min(1, (e.clientX - r.left) / (r.width || 1))); };
    bar.addEventListener('pointerdown', e => { if (bar.classList.contains('ro')) return; bar.setPointerCapture?.(e.pointerId); bar.dataset.drag = '1'; onMove(frac(e)); });
    bar.addEventListener('pointermove', e => { if (bar.dataset.drag) onMove(frac(e)); });
    bar.addEventListener('pointerup', e => { if (!bar.dataset.drag) return; delete bar.dataset.drag; onEnd(frac(e)); });
    bar.addEventListener('pointercancel', () => { if (!bar.dataset.drag) return; delete bar.dataset.drag; onEnd(null); });
  }
  // volume bar: the fill is the position between the minimum and the maximum volume; at most one command at a time, the last value wins
  let volBusy = false, volNext = null;
  async function sendVol(db) {
    if (volBusy) { volNext = db; return; }
    volBusy = true;
    try { await ctx.cmd('volume.set', { db }); } catch (e) { fail(e); } finally { volBusy = false; }
    if (volNext != null) { const d = volNext; volNext = null; sendVol(d); }
  }
  // the pressed box is the volume box itself (its children do not take pointer events, see .volbox i / span in screens.css)
  volBar.addEventListener('pointerdown', () => volBar.classList.add('pressed'));
  for (const ev of ['pointerup', 'pointercancel']) volBar.addEventListener(ev, () => volBar.classList.remove('pressed'));
  barDrag(volBar, f => {
    const v = store.state?.volume; if (!v) return;
    const db = Math.round((v.min_db + f * (v.max_db - v.min_db)) * 2) / 2;
    volFill.style.clipPath = `inset(0 ${100 - f * 100}% 0 0)`; volTxt.textContent = fmtDb(db); sendVol(db);
  }, () => update());
  // progress bar (Spotify, YouTube, NAS): tap or drag, the seek is sent on release
  let seekDrag = null;
  barDrag(pg, f => { seekDrag = f * duration; fill.style.clipPath = `inset(0 ${100 - f * 100}% 0 0)`; tl.textContent = mmss(seekDrag); },
    f => { const p = seekDrag; seekDrag = null; if (f != null && p != null) ctx.cmd('transport.seek', { position: Math.round(p) }).catch(fail); });

  // Long text scrolls with a pause at each end (shared marquee() in fx.js; ellipsis when dim or motion is reduced).
  // impl-nowpol: the album / label / year line wraps (never a marquee or an ellipsis); one that needs more than two lines drops to fs-m, then fs-s (3 lines for about 200 characters); nothing longer is cut or scrolled, it keeps wrapping
  const fitAlbum = () => {
    album.classList.remove('sm', 'xs');
    if (!album.clientHeight) return;
    for (const c of ['sm', 'xs']) { if (album.scrollHeight <= (c === 'sm' ? 72 : 78)) return; album.classList.add(c); album.classList.remove(c === 'sm' ? 'xs' : 'sm'); }
  };
  const wanderLines = () => requestAnimationFrame(() => { marquee(title, titleTxt); marquee(artist); fitAlbum(); });

  let key = null, typeTimer = 0, coverUrl = undefined, duration = 0, lastClock = '', pend = null;       // pend: a track change waiting for its sound / cover
  function typeTitle(text, animate) {
    clearTimeout(typeTimer); marquee(title, titleTxt, true);
    const done = () => { wanderLines(); setTimeout(() => cursor.classList.add('off'), 2500); };
    if (!animate || !text) { titleTxt.textContent = text; cursor.classList.add('off'); return done(); }
    cursor.classList.remove('off'); let i = 0;
    (function tick() { titleTxt.textContent = text.slice(0, ++i); if (i < text.length) typeTimer = setTimeout(tick, 38); else done(); })();
  }

  // a track change that starts from the top while playing, after another track was on screen (not a seek, a pause, a source or language change)
  function holdable(n, base) {
    return HOLD_SOURCES.includes(n.source) && key !== null && n.playing && n.title && titleTxt.textContent && (n.position || 0) < 3 && key.split('\u0001')[3] === n.source;
  }

  // The backend sends an anchor (position at updated_at); the count runs from it. How old the anchor already is when it arrives is worked out
  // once per anchor (a later push carrying the same anchor must not restart the count from it): from the wall clock when the backend's clock
  // agrees with ours (it is the same machine on the panel), else the anchor counts as measured when its push arrived.
  let anchorKey = '', anchorAt = 0;
  function anchorMono(n) {
    const k = n.position + '|' + n.updated_at;
    if (k !== anchorKey) {
      anchorKey = k;
      const ua = n.updated_at > 1e11 ? n.updated_at / 1000 : n.updated_at;       // epoch s (or ms)
      const age = Date.now() / 1000 - ua;
      anchorAt = ua > 1e9 && age > -5 && age <= (n.duration ? n.duration + 60 : 21600) ? performance.now() - Math.max(0, age) * 1000 : store.stateAt;
    }
    return anchorAt;
  }
  function position() {
    const n = store.state?.now; if (!n) return 0;
    let p = n.position || 0;
    if (n.playing) p += (performance.now() - anchorMono(n)) / 1000;
    return duration ? Math.min(p, duration) : p;
  }
  function tick() {
    if (!store.state) return;
    paintSleep();
    const p = position(), c = mmss(p) + '|' + duration;
    if (seekDrag != null || pend) return;                     // a held track change keeps the old progress on screen
    if (store.state.now.source === 'usb') {                       // a USB input: the progress bar is the input level (peak dBFS, -60..0)
      const db = store.state.usb?.level_db, lc = 'usb|' + db;
      fill.style.clipPath = `inset(0 ${100 - (db == null ? 0 : pct(db, -60, 0))}% 0 0)`;
      if (lc !== lastClock) { lastClock = lc; tl.textContent = t('LEVEL'); td.textContent = db == null ? '-- dBFS' : db.toFixed(1) + ' dBFS'; }
      return;
    }
    fill.style.clipPath = `inset(0 ${100 - (duration ? pct(p, 0, duration) : 0)}% 0 0)`;
    if (c !== lastClock) { lastClock = c; tl.textContent = mmss(p); td.textContent = duration ? mmss(duration) : '--:--'; }
  }
  // 200 ms only when the display is fully on with full motion; 1 Hz when dim or motion is reduced/off (the clock
  // only changes once a second); stopped when off or hidden. update() restarts it after any state/settings change.
  let timer = 0;
  function schedule() {
    clearTimeout(timer); timer = 0;
    const power = document.body.dataset.power || 'on';
    if (power === 'off' || !el.isConnected) return;
    timer = setTimeout(() => { tick(); schedule(); }, power === 'on' && motion() === 'full' ? 200 : 1000);
  }

  let lastPw = null, wasShown = false, asked = new Set(), QSRC = ['spotify', 'nas', 'youtube'];
  function update() {
    const s = store.state; if (!s) return;
    if (ctx.route?.sub === 'sleep') { sleepEl?.paint?.(); return; }       // impl-sleep: the picker is shown, not NOW
    const shown = el.isConnected;
    const pw = document.body.dataset.power || 'on';
    if (shown && (!wasShown || pw !== lastPw)) wanderLines();
    lastPw = pw;
    wasShown = shown;
    const n = s.now, bt = n.source === 'bluetooth', hint = !n.title && (n.source === 'spotify' || bt), hintTxt = hint ? (bt ? btHint(s) : hintText(s)) : '';
    const base = [n.title, n.artist, n.album, n.source, hintTxt].join('\u0001'), k = base + '\u0001' + lang();
    const animate = key !== null && !key.startsWith(base + '\u0001') && motion() === 'full';      // a language change redraws the texts without the typewriter
    recordRecent(n);
    if (pend && pend.k !== k) { clearTimeout(pend.t); clearTimeout(pend.slowT); pend = null; }          // the state moved on (or back): the held change is moot
    if (k !== key && !pend && holdable(n, base)) {
      const my = pend = { k, sound: false, cover: !n.cover_url, t: 0, slowT: 0, slow: false };
      my.slowT = setTimeout(() => { if (pend === my) { my.slow = true; update(); } }, TIMING.loadingMs);       // a long wait: show it on the old track
      my.t = setTimeout(() => { if (pend === my) { my.sound = my.cover = true; update(); } }, n.source === 'spotify' ? TIMING.spotifyFallbackMs : TIMING.maxHoldMs);
      if (n.cover_url) Promise.race([ditherCover(n.cover_url, canvas.width), new Promise(r => setTimeout(r, TIMING.coverMaxMs))]).catch(() => {})
        .then(() => { if (pend === my) { my.cover = true; update(); } });
    }
    if (pend && pend.k === k && (!n.playing || (n.position || 0) >= TIMING.playedS)) pend.sound = true;     // the player reports progress (or paused): the audio has started
    let swapped = false;
    const holding = !!pend && !(pend.sound && pend.cover) && k !== key;
    if (!holding) duration = n.duration || 0;
    if (k !== key && !holding) {                                              // (while holding, the old track stays on screen)
      if (pend) { clearTimeout(pend.t); clearTimeout(pend.slowT); pend = null; swapped = true; }
      key = k; typeTitle((n.title || t('NOTHING PLAYING')).toUpperCase(), animate);
      marquee(artist, null, true);
      artist.textContent = (hint ? hintTxt : n.artist || '').toUpperCase();
      album.textContent = (n.album || '').toUpperCase();
      wanderLines();
      coverUrl = undefined; lastClock = '';       // force a cover redraw for the new track (and the clock texts, a language change)
    }
    if (!holding && n.cover_url !== coverUrl) { coverUrl = n.cover_url; showCover(canvas, coverUrl, animate && !swapped, bt ? 'phone' : undefined); }
    const seekable = (n.source === 'spotify' || n.source === 'youtube' || n.source === 'nas') && duration > 0, empty = !n.title && n.source !== 'usb';
    pg.classList.toggle('ro', !seekable); pg.setAttribute('role', seekable ? 'slider' : 'progressbar');       // transport.seek: Spotify, YouTube and NAS (not Bluetooth, not USB)
    el.classList.toggle('empty', empty); chooseBtn.textContent = t('CHOOSE A SOURCE'); muteBtn.textContent = t('MUTE');
    if (QSRC.includes(n.source) && !store.queues[n.source] && !asked.has(n.source)) { asked.add(n.source); ctx.cmd('queue.get', { source: n.source }).then(q => store.setQueue(q), () => {}); }       // impl-notes: every queue source, for the QUEUE n count
    const qm = store.queues[n.source]?.modes;                                         // shuffle / repeat state where the source reports it (NAS)
    modes.textContent = qm && !empty ? [qm.random ? t('SHUFFLE') : '', qm.repeat === 'all' ? t('REPEAT ALL') : qm.repeat === 'one' ? t('REPEAT ONE') : ''].filter(Boolean).map(x => ' · ' + x).join('') : '';
    el.classList.toggle('usb', n.source === 'usb'); el.classList.toggle('bt', bt); el.classList.toggle('nodur', !duration);        // Bluetooth: no queue, no cover, a progress bar only when AVRCP gave a duration
    nowTxt.textContent = ' ' + t('NOW PLAYING') + ' · '; queueBtn.textContent = queueLabel(n.source); vidBtn.textContent = t('SHOW VIDEO');
    srcLab.textContent = (n.source || '--').toUpperCase();
    glyph.textContent = n.playing ? '[>]' : '[||]';
    const loading = holding && pend.slow && n.playing;                              // the new track is announced but not audible yet: LOADING on the old one
    glyph.className = 'glyph ' + (n.playing ? 'pulse' : 'paused'); if (loading) glyph.textContent = '[..]';
    el.classList.toggle('loading', loading); srcLab.textContent = (n.source || '--').toUpperCase() + (loading ? ' · ' + t('LOADING...') : '');
    playBtn.textContent = n.playing ? '||' : '>';
    vidBtn.style.display = n.source === 'youtube' && s.youtube?.video_hidden ? '' : 'none';
    paintJump(n);
    lastFocus = [empty, n.source === 'usb', bt, n.source === 'youtube' && !!s.youtube?.video_hidden]; syncFocus(...lastFocus);
    lastState = s; paintErr();
    const v = s.volume;
    if (!volBar.dataset.drag) {
      volTxt.textContent = v.muted ? t('MUTE') : fmtDb(v.db);
      volFill.style.clipPath = `inset(0 ${100 - pct(v.db, v.min_db, v.max_db)}% 0 0)`;
    }
    muteBtn.classList.toggle('is-on', !!v.muted); muteBtn.textContent = (v.muted ? '[X] ' : '') + t('MUTE'); muteBtn.setAttribute('aria-pressed', v.muted ? 'true' : 'false');
    tick();
    schedule();
  }
  // impl-jump: where the artist / album of what plays can be opened. Spotify: the uris of the now fragment. NAS: built from the library tags and the server id of
  // the playing file (nas:file:<sid>:..., the queue's current item). YouTube has no channel pages and DLNA items no tag pages: no target, no affordance.
  const nasT = (n, q) => {
    const m = /^nas:file:([^:]+):/.exec(q?.current?.uri || '');
    if (!m || !n.title) return {};
    const e = encodeURIComponent;
    return { artist: n.artist && { uri: `nas:artist:${m[1]}:${e(n.artist)}`, name: n.artist },
      album: n.album && { uri: `nas:album:${m[1]}:${e(n.artist || '')}:${e(n.album)}`, name: n.album } };
  };
  function jumpTargets(n) {
    if (n.source === 'spotify' && n.title) return { artist: n.artist_uri && { uri: n.artist_uri, name: String(n.artist || '').split(', ')[0] }, album: n.album_uri && { uri: n.album_uri, name: n.album } };
    if (n.source === 'nas') return nasT(n, store.queues.nas);
    return {};
  }
  function paintJump(n) {
    const j = jumpTargets(n);
    jumpA = j.artist || null; jumpB = j.album || null;
    for (const [box, tgt, aria] of [[artist, jumpA, 'GO TO ARTIST'], [album, jumpB, 'GO TO ALBUM']]) {
      box.classList.toggle('jump', !!tgt);
      if (tgt) { box.setAttribute('role', 'button'); box.setAttribute('aria-label', t(aria)); } else { box.removeAttribute('role'); box.removeAttribute('aria-label'); }
    }
  }
  // encoder / push button focus: the buttons that are shown, in reading order (the array is the one the router handed to focus)
  let focusItems = null;
  function syncFocus(empty, usb, bt, vid) {
    if (!focusItems) return;
    // impl-sleep: sleepBtn is in all three lists (every source can have a sleep timer)
    const jl = [jumpA && !artist.hidden ? artist : null, jumpB && !album.hidden ? album : null].filter(Boolean);
    const btns = empty ? [chooseBtn, sleepBtn, muteBtn, volDown, volUp] : usb ? [sleepBtn, muteBtn, volDown, volUp]
      : [...jl, prevBtn, playBtn, nextBtn, ...(bt ? [] : [queueBtn]), ...(vid ? [vidBtn] : []), sleepBtn, muteBtn, volDown, volUp];
    if (focusItems.length === btns.length && focusItems.every((it, i) => it.el === btns[i])) return;
    focusItems.length = 0; focusItems.push(...btns.map(b => ({ el: b, kind: 'press', activate: () => b.click() })));
    if (el.isConnected) focus.set(focusItems);
  }
  return { sig: () => 'now' + (ctx.route?.sub || ''),      // impl-sleep
   build: its => { if (ctx.route?.sub === 'sleep') { sleepEl = createSleep(ctx, its); return sleepEl; } focusItems = its;      // impl-sleep
       syncFocus(...lastFocus); return el; }, update };
}
