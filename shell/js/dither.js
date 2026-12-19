// Cover art: one shared pipeline for NOW (showCover) and the lists (ditherCover). display.cover_style picks the look:
//   dither  - tone-mapped luminance, 5 amber levels, Floyd-Steinberg error diffusion (1:1 pixels, reads as a fine halftone)
//   duotone - the same tone mapping as a smooth black -> amber ramp, no dither
//   color   - the cover in full colour inside a thin amber frame (the one exception to the amber UI)
// Converted canvases are cached per style|size|url (LRU, pixel budget); the decoded square crop per url, so a style change never reloads.
import { store } from './store.js';

export const COVER_STYLES = ['dither', 'duotone', 'color'];
export const coverStyle = () => { const v = store.get('display.cover_style'); return COVER_STYLES.includes(v) ? v : 'dither'; };

// amber ramp, 256 entries: black -> deep amber -> amber -> pale amber highlight
const RAMP = (() => {
  const stops = [[0, 0, 0, 0], [.35, 92, 52, 0], [.75, 235, 160, 0], [1, 255, 196, 64]], out = new Uint8Array(256 * 3);
  for (let i = 0; i < 256; i++) {
    const t = i / 255; let k = 1; while (k < stops.length - 1 && t > stops[k][0]) k++;
    const a = stops[k - 1], b = stops[k], f = (t - a[0]) / (b[0] - a[0]);
    for (let c = 0; c < 3; c++) out[i * 3 + c] = Math.round(a[c + 1] + (b[c + 1] - a[c + 1]) * f);
  }
  return out;
})();
const DITHER_LEVELS = 5;
const LIN = Float32Array.from({ length: 256 }, (_, i) => { const c = i / 255; return c <= .04045 ? c / 12.92 : Math.pow((c + .055) / 1.055, 2.4); });

function phonePlaceholder() {                 // Bluetooth source: AVRCP carries no cover, so a phone with radio waves
  const c = document.createElement('canvas'); c.width = c.height = 140;
  const g = c.getContext('2d');
  g.fillStyle = '#222'; g.fillRect(0, 0, 140, 140);
  g.fillStyle = '#ddd'; g.fillRect(44, 22, 52, 96);                       // handset
  g.fillStyle = '#333'; g.fillRect(49, 32, 42, 68);                       // screen
  g.fillStyle = '#ddd'; g.fillRect(63, 106, 14, 6);                       // button
  g.strokeStyle = '#fff'; g.lineWidth = 4;
  for (const r of [14, 26, 38]) { g.beginPath(); g.arc(100, 40, r, -0.9, 0.9); g.stroke(); }   // radio waves
  g.beginPath(); g.arc(100, 40, 3, 0, 7); g.fillStyle = '#fff'; g.fill();
  return c;
}

// No-cover placeholder: the Amber logo (DEC style: AMBER in five square tiles, alternately filled and outlined, double rules above
// and below, no other marks). Drawn in greyscale on a 276 px canvas (the NOW size), flat and high contrast, so level() maps it
// onto the theme's amber ramp and the dither leaves it crisp. Grey values are chosen to land on dither levels: 0 / 92 / 144 / 255 (exact dither levels 1, 2).
const LOGO_LETTERS = ['M0 6V2L2 0L4 2V6M0 3.8H4', 'M0 6V0L2 3L4 0V6', 'M0 6V0H3L4 1V2L3 3H0M3 3L4 4V5L3 6H0', 'M4 0H0V6H4M0 3H3', 'M0 6V0H3L4 1V2L3 3H0M2 3L4 6'];
const grey = v => `rgb(${v},${v},${v})`;
function logoPlaceholder() {
  const c = document.createElement('canvas'); c.width = c.height = 276;
  const g = c.getContext('2d');
  g.fillStyle = '#000'; g.fillRect(0, 0, 276, 276);
  LOGO_LETTERS.forEach((d, i) => {
    const x = 16 + i * 50;
    g.fillStyle = i % 2 ? '#000' : grey(92); g.fillRect(x, 116, 44, 44);
    g.strokeStyle = '#fff'; g.lineWidth = 2; g.strokeRect(x + 1, 117, 42, 42);
    g.save(); g.translate(x + 10, 126); g.scale(6, 4); g.lineWidth = 1.1; g.lineJoin = 'miter'; g.stroke(new Path2D(d)); g.restore();
  });
  g.fillStyle = grey(144); g.fillRect(16, 99, 244, 2); g.fillRect(16, 175, 244, 2);
  g.fillStyle = grey(144); g.fillRect(16, 104, 244, 3); g.fillRect(16, 169, 244, 3);
  return c;
}

// The logo is a greyscale drawing meant for the amber mapping: the FULL COLOUR style would show it as plain grey/white, so it always
// uses the amber dither (or duotone) instead. The Bluetooth phone placeholder is left as it was.
const phStyle = (style, kind) => style === 'color' && kind !== 'phone' ? 'dither' : style;

function placeholder(kind) {                  // used when there is no cover
  if (kind === 'phone') return phonePlaceholder();
  return logoPlaceholder();
}

// Square centre crop of src, at most `max` px, drawn with the browser's best downscaler.
function squareCrop(src, max) {
  const sw = src.naturalWidth || src.width, sh = src.naturalHeight || src.height, s = Math.min(sw, sh), g = Math.max(1, Math.min(max, s));
  const t = document.createElement('canvas'); t.width = t.height = g;
  const tc = t.getContext('2d');
  tc.imageSmoothingQuality = 'high';
  tc.drawImage(src, (sw - s) / 2, (sh - s) / 2, s, s, 0, 0, g, g);
  return t;
}

// Luminance 0..1 (Rec.709 weights in linear light, re-encoded), auto-levels (1% / 99% percentiles), a mild S-curve and gamma.
function toneMap(d, n) {
  const l = new Float32Array(n), hist = new Uint32Array(256);
  for (let i = 0; i < n; i++) {
    const y = .2126 * LIN[d[i * 4]] + .7152 * LIN[d[i * 4 + 1]] + .0722 * LIN[d[i * 4 + 2]];
    const e = y <= .0031308 ? y * 12.92 : 1.055 * Math.pow(y, 1 / 2.4) - .055;
    l[i] = e; hist[Math.min(255, (e * 255) | 0)]++;
  }
  let lo = 0, hi = 255, acc = 0;
  for (let i = 0; i < 256; i++) { acc += hist[i]; if (acc > n * .01) { lo = i; break; } }
  acc = 0; for (let i = 255; i >= 0; i--) { acc += hist[i]; if (acc > n * .01) { hi = i; break; } }
  if (hi - lo < 24) { lo = Math.max(0, Math.min(lo, 255 - 24) - 0); hi = lo + 24; }      // flat image: do not blow noise up to full range
  const a = lo / 255, r = (hi - lo) / 255;
  for (let i = 0; i < n; i++) {
    const v = Math.min(1, Math.max(0, ((l[i] - a) / r - .05) / .95));      // .05: crush the deepest shadows to true black, so dark covers do not speckle
    l[i] = Math.pow(v * .65 + v * v * (3 - 2 * v) * .35, 1.15);     // mild contrast; amber on black reads brighter than the same grey, so pull the mids down
  }
  return l;
}

function ditherPlane(l, g) {                            // serpentine Floyd-Steinberg onto DITHER_LEVELS levels; returns level indexes
  const out = new Uint8Array(g * g), q = DITHER_LEVELS - 1;
  for (let y = 0; y < g; y++) {
    const dir = y & 1 ? -1 : 1;
    for (let k = 0, x = dir > 0 ? 0 : g - 1; k < g; k++, x += dir) {
      const i = y * g + x, o = l[i], idx = Math.min(q, Math.max(0, Math.round(o * q))), e = o - idx / q;
      out[i] = idx;
      if (x + dir >= 0 && x + dir < g) l[i + dir] += e * 7 / 16;
      if (y + 1 < g) {
        l[i + g] += e * 5 / 16;
        if (x - dir >= 0 && x - dir < g) l[i + g - dir] += e * 3 / 16;
        if (x + dir >= 0 && x + dir < g) l[i + g + dir] += e / 16;
      }
    }
  }
  return out;
}

// src (canvas/image) -> g x g pixels in `style`, painted into `canvas` (scaled with no smoothing, so coarse steps stay blocky).
function level(canvas, src, g, style = coverStyle()) {
  const t = document.createElement('canvas'); t.width = t.height = g;
  const tc = t.getContext('2d', { willReadFrequently: true });
  tc.imageSmoothingQuality = 'high';
  const sw = src.naturalWidth || src.width, sh = src.naturalHeight || src.height, s = Math.min(sw, sh);
  tc.drawImage(src, (sw - s) / 2, (sh - s) / 2, s, s, 0, 0, g, g);
  if (style === 'color') {
    if (g >= 40) { const w = g >= 100 ? 2 : 1; tc.strokeStyle = '#ffb000'; tc.lineWidth = w; tc.strokeRect(w / 2, w / 2, g - w, g - w); }
  } else {
    const img = tc.getImageData(0, 0, g, g), d = img.data, n = g * g, l = toneMap(d, n);
    let idx = null;
    if (style === 'dither') idx = ditherPlane(l, g);
    for (let i = 0; i < n; i++) {
      const r = (idx ? Math.round(idx[i] / (DITHER_LEVELS - 1) * 255) : Math.round(l[i] * 255)) * 3;
      d[i * 4] = RAMP[r]; d[i * 4 + 1] = RAMP[r + 1]; d[i * 4 + 2] = RAMP[r + 2]; d[i * 4 + 3] = 255;
    }
    tc.putImageData(img, 0, 0);
  }
  const cx = canvas.getContext('2d');
  cx.imageSmoothingEnabled = false;
  cx.drawImage(t, 0, 0, canvas.width, canvas.height);
}

// ---- caches: decoded square crop per url (<= 280 px), converted canvases per style|g|url (LRU by pixel budget)
const BASE = 280, BASE_MAX = 48, DONE_BUDGET = 6e6;
const bases = new Map();                                // url -> Promise<canvas | null>; failures are not kept
const done = new Map();                                 // key -> canvas
let donePx = 0;
export const coverCacheStats = () => ({ converted: done.size, bases: bases.size, pixels: donePx });
const keyOf = (style, g, url) => style + '|' + g + '|' + url;
function remember(key, c) {
  donePx += c.width * c.height; done.set(key, c);
  while (donePx > DONE_BUDGET && done.size > 1) { const k = done.keys().next().value; donePx -= done.get(k).width * done.get(k).height; done.delete(k); }
}
function touch(key) { const c = done.get(key); if (c) { done.delete(key); done.set(key, c); } return c; }

// Covers come from Spotify's CDN. Without a network (the browser says so, or the backend could not reach Spotify) a request would only
// fail and log an error, so the placeholder pattern is used straight away; a load error or a malformed url also ends in the placeholder.
function remote(url) { try { return /^https?:/i.test(url) && new URL(url).origin !== location.origin; } catch { return true; } }
const offline = () => navigator.onLine === false || store.state?.spotify?.online === false;
const unloadable = url => remote(url) && offline();

function loadBase(url) {                                // -> Promise<canvas | null> (null: unusable, show the placeholder)
  if (!url || unloadable(url)) return Promise.resolve(null);
  let p = bases.get(url);
  if (p) { bases.delete(url); bases.set(url, p); return p; }
  p = new Promise(res => {
    const img = new Image();
    if (remote(url)) img.crossOrigin = 'anonymous';     // e.g. Spotify's CDN: keep the canvas readable
    img.onload = () => { try { res(squareCrop(img, BASE)); } catch { res(null); } };
    img.onerror = () => res(null);
    img.src = url;
  }).then(c => { if (!c) bases.delete(url); return c; });
  bases.set(url, p);
  while (bases.size > BASE_MAX) bases.delete(bases.keys().next().value);
  return p;
}

let timer = 0, token = 0, shown = null;                 // shown: what NOW displays, so a style change can redraw it
// Render url (or placeholder) into canvas. progressive=true resolves coarse -> fine.
export function showCover(canvas, url, progressive, kind) {
  clearTimeout(timer); const my = ++token;
  const style = coverStyle(), full = canvas.width, steps = progressive ? [14, 28, 56, full] : [full];
  shown = { canvas, url, kind };
  const ph = placeholder(kind);
  const run = (src, real) => {
    let i = 0;
    const next = () => {
      if (my !== token) return;
      const g = steps[i], last = i === steps.length - 1, key = keyOf(style, g, url), hit = last && real ? touch(key) : null;
      try {
        if (hit) { const cx = canvas.getContext('2d'); cx.imageSmoothingEnabled = false; cx.drawImage(hit, 0, 0, canvas.width, canvas.height); }
        else {
          level(canvas, src, g, real ? style : phStyle(style, kind));
          if (last && real) { const c = document.createElement('canvas'); c.width = c.height = g; c.getContext('2d').drawImage(canvas, 0, 0, g, g); remember(key, c); }
        }
      } catch { if (src !== ph) return run(ph, false); }
      if (++i < steps.length) timer = setTimeout(next, 150);
    };
    next();
  };
  if (!url) return run(ph, false);
  loadBase(url).then(b => { if (my === token) b ? run(b, true) : run(ph, false); });
}

// Convert `url` (or the placeholder) into a g x g canvas in the current style; resolves with it (never rejects). For lists: no shared state.
// `canvas.isPlaceholder` tells the caller the real cover was not used (no url, offline, load error): do not cache it.
// Results are shared through the module cache: draw from them, never paint into them.
export async function ditherCover(url, g) {
  const style = coverStyle(), key = keyOf(style, g, url || '');
  if (url) { const hit = touch(key); if (hit) return hit; }
  const b = await loadBase(url), out = document.createElement('canvas'); out.width = out.height = g;
  try { level(out, b || placeholder(), g, b ? style : phStyle(style)); out.isPlaceholder = !b; } catch { level(out, placeholder(), g, phStyle(style)); out.isPlaceholder = true; }
  if (b && style === coverStyle()) remember(key, out);
  return out;
}

// Live: a style change redraws NOW and every list cover on screen (the lists tag their canvases class "cv" with data-url / data-g).
let seen = coverStyle();
store.sub(kind => {
  if (kind !== 'settings' || coverStyle() === seen) return;
  seen = coverStyle();
  if (shown) showCover(shown.canvas, shown.url, false, shown.kind);
  for (const cv of document.querySelectorAll('canvas.cv[data-g]')) {
    ditherCover(cv.dataset.url || '', +cv.dataset.g).then(src => cv.getContext('2d').drawImage(src, 0, 0));
  }
});
