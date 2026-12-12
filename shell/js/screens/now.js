// NOW: title/artist/album, interpolated progress, cover dither, typewriter on track change.
import { store } from '../store.js';
import { h, mmss, pct, fmtDb } from '../dom.js';
import { showCover } from '../dither.js';
import { motion } from '../fx.js';
import { spotifyHint } from './src.js';
import { btConnected } from './bluetooth.js';
import { t, tr, errText, lang } from '../i18n.js';

// Nothing loaded on SPOTIFY: say what is missing (engine down / not paired) or how to start.
const hintText = s => spotifyHint(s) || t('CAST TO {name} FROM THE SPOTIFY APP', { name: store.get('spotify.device_name') || 'Amber' });

// Nothing loaded on BLUETOOTH: the connected phone (it has no AVRCP player), else how to pair one.
const btHint = s => { const c = btConnected(s); return c ? t('CONNECTED: {name}', { name: String(c.name || c.addr) }) : t('PAIR A PHONE: SRC > BLUETOOTH'); };

export function createNow(ctx) {
  const canvas = h('canvas', { width: 276, height: 276 });
  const glyph = h('span', { class: 'glyph' }, '[>]'), srcLab = h('span'), nowTxt = document.createTextNode(' ' + t('NOW PLAYING') + ' · ');
  const titleTxt = h('span'), cursor = h('i', { class: 'cursor off' });
  const title = h('div', { class: 'title mq' }, titleTxt, cursor);
  const artist = mq('artist'), album = mq('album');
  const fill = h('i'), pg = h('div', { class: 'pg' }, fill);
  const tl = h('span'), td = h('span');
  const queueBtn = h('button', { class: 'btn big tb qbtn', onclick: () => ctx.openQueue() }, t('QUEUE'));
  const playBtn = h('button', { class: 'btn big tb on', 'aria-label': 'play/pause', onclick: () => ctx.cmd('transport.toggle').catch(() => {}) });
  const volTxt = h('div', { class: 'volbox' });
  // an error of this screen (STREAM STALLED from the YouTube player, a refused video command) sits under the title, in the layout
  const errLine = h('div', { class: 'errline', hidden: true }); let cmdErr = '', errT = 0;
  function showErr(msg) { cmdErr = msg; clearTimeout(errT); errT = setTimeout(() => { cmdErr = ''; paintErr(); }, 5000); paintErr(); }
  let lastState = null;
  function paintErr() { const msg = cmdErr || tr((lastState?.now?.source === 'usb' ? lastState?.usb?.error : '') || lastState?.youtube?.error || ''); errLine.textContent = msg; errLine.hidden = !msg; }
  // YouTube: HOME (encoder long-press) turned the video off but the sound goes on; this brings the video back
  const vidBtn = h('button', { class: 'btn big vidbtn', style: 'display:none', onclick: () => ctx.cmd('youtube.video').catch(e => showErr(errText(e))) }, t('SHOW VIDEO'));
  const el = h('div', { class: 'now' },
    h('div', { class: 'top' },
      h('div', { class: 'cover' }, canvas),
      h('div', { class: 'info' },
        h('div', { class: 'lbl' }, glyph, nowTxt, srcLab), title, artist.el, album.el, errLine, h('div', { class: 'spacer' }), pg,
        h('div', { class: 'times' }, tl, td), vidBtn)),
    // bottom control band, anchored to the bottom edge: prev/play/next | QUEUE | volume -/value/+ (every button >= 64 px high and wide)
    h('div', { class: 'transport' },
      h('button', { class: 'btn big tb', 'aria-label': 'previous', onclick: () => ctx.cmd('transport.prev').catch(() => {}) }, '<<'), playBtn,
      h('button', { class: 'btn big tb', 'aria-label': 'next', onclick: () => ctx.cmd('transport.next').catch(() => {}) }, '>>'),
      h('div', { class: 'sp' }),
      queueBtn,
      h('div', { class: 'sp' }),
      h('button', { class: 'btn big tb vb', 'aria-label': 'volume down', onclick: () => ctx.cmd('volume.step', { steps: -1 }).catch(() => {}) }, '-'), volTxt,
      h('button', { class: 'btn big tb vb', 'aria-label': 'volume up', onclick: () => ctx.cmd('volume.step', { steps: 1 }).catch(() => {}) }, '+')));

  function mq(cls) { const s = h('span'); return { el: h('div', { class: cls + ' mq' }, s), txt: s }; }
  // Long text scrolls with a pause at each end (full motion), otherwise ellipsis.
  function marquee(box, span) {
    box.classList.remove('go', 'clip'); span.style.removeProperty('--dx');
    if (!box.clientWidth) return;
    const over = span.scrollWidth - box.clientWidth;
    if (over <= 2) return;
    if (motion() !== 'full') return box.classList.add('clip');
    box.style.setProperty('--dx', -(over + 8) + 'px'); box.style.setProperty('--dur', Math.max(8, over / 40 + 6) + 's');
    box.classList.add('go');
  }
  const setMq = (m, text) => { if (m.txt.textContent !== text) { m.txt.textContent = text; requestAnimationFrame(() => marquee(m.el, m.txt)); } };

  let key = null, typeTimer = 0, coverUrl = undefined, duration = 0, lastClock = '';
  function typeTitle(text, animate) {
    clearTimeout(typeTimer); title.classList.remove('go', 'clip'); title.style.removeProperty('--dx');
    const done = () => { requestAnimationFrame(() => marquee(title, titleTxt)); setTimeout(() => cursor.classList.add('off'), 2500); };
    if (!animate || !text) { titleTxt.textContent = text; cursor.classList.add('off'); return done(); }
    cursor.classList.remove('off'); let i = 0;
    (function tick() { titleTxt.textContent = text.slice(0, ++i); if (i < text.length) typeTimer = setTimeout(tick, 38); else done(); })();
  }

  function position() {
    const n = store.state?.now; if (!n) return 0;
    let p = n.position || 0;
    if (n.playing) {
      const ua = n.updated_at > 1e11 ? n.updated_at / 1000 : n.updated_at;       // epoch s (or ms)
      p += Math.abs(Date.now() / 1000 - ua) < 60 && ua > 1e9 ? Date.now() / 1000 - ua : (performance.now() - store.stateAt) / 1000;
    }
    return duration ? Math.min(p, duration) : p;
  }
  function tick() {
    if (!store.state) return;
    const p = position(), c = mmss(p) + '|' + duration;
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

  let wasShown = false;
  function update() {
    const s = store.state; if (!s) return;
    const shown = el.isConnected;
    if (shown && !wasShown) requestAnimationFrame(() => { marquee(title, titleTxt); marquee(artist.el, artist.txt); marquee(album.el, album.txt); });
    wasShown = shown;
    const n = s.now, bt = n.source === 'bluetooth', hint = !n.title && (n.source === 'spotify' || bt), hintTxt = hint ? (bt ? btHint(s) : hintText(s)) : '';
    const base = [n.title, n.artist, n.album, n.source, hintTxt].join('\u0001'), k = base + '\u0001' + lang();
    const animate = key !== null && !key.startsWith(base + '\u0001') && motion() === 'full';      // a language change redraws the texts without the typewriter
    duration = n.duration || 0;
    if (k !== key) {
      key = k; typeTitle((n.title || t('NOTHING PLAYING')).toUpperCase(), animate);
      setMq(artist, (hint ? hintTxt : n.artist || '').toUpperCase());
      setMq(album, (n.album || '').toUpperCase());
      coverUrl = undefined; lastClock = '';       // force a cover redraw for the new track (and the clock texts, a language change)
    }
    if (n.cover_url !== coverUrl) { coverUrl = n.cover_url; showCover(canvas, coverUrl, animate, bt ? 'phone' : undefined); }
    el.classList.toggle('usb', n.source === 'usb'); el.classList.toggle('bt', bt); el.classList.toggle('nodur', !duration);        // Bluetooth: no queue, no cover, a progress bar only when AVRCP gave a duration
    nowTxt.textContent = ' ' + t('NOW PLAYING') + ' · '; queueBtn.textContent = t('QUEUE'); vidBtn.textContent = t('SHOW VIDEO');
    srcLab.textContent = (n.source || '--').toUpperCase();
    glyph.textContent = n.playing ? '[>]' : '[||]';
    glyph.className = 'glyph ' + (n.playing ? 'pulse' : 'paused');
    playBtn.textContent = n.playing ? '||' : '>';
    vidBtn.style.display = n.source === 'youtube' && s.youtube?.video_hidden ? '' : 'none';
    lastState = s; paintErr();
    const v = s.volume;
    volTxt.textContent = v.muted ? t('MUTE') : fmtDb(v.db);
    tick();
    schedule();
  }
  return { sig: () => 'now', build: () => el, update };
}
