// Canvas ordered-dither: image -> 3-level amber (black / dim / bright) with Bayer 8x8.
import { store } from './store.js';
const BAYER = (() => {
  const m = [[0]];
  let n = 1, cur = m;
  while (n < 8) {
    const next = [];
    for (let y = 0; y < n * 2; y++) { next.push([]); for (let x = 0; x < n * 2; x++) {
      const b = cur[y % n][x % n] * 4; next[y][x] = b + [[0, 2], [3, 1]][y >= n ? 1 : 0][x >= n ? 1 : 0]; } }
    cur = next; n *= 2;
  }
  return cur;
})();
const DIM = [184, 120, 0], BRIGHT = [255, 176, 0];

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

function placeholder(kind) {                  // vinyl-ish pattern used when no cover
  if (kind === 'phone') return phonePlaceholder();
  const c = document.createElement('canvas'); c.width = c.height = 140;
  const g = c.getContext('2d');
  const grad = g.createLinearGradient(0, 0, 140, 140); grad.addColorStop(0, '#555'); grad.addColorStop(1, '#111');
  g.fillStyle = grad; g.fillRect(0, 0, 140, 140);
  for (let r = 10; r < 70; r += 6) { g.strokeStyle = r % 12 ? '#ddd' : '#444'; g.lineWidth = 2; g.beginPath(); g.arc(70, 70, r, 0, 7); g.stroke(); }
  g.fillStyle = '#fff'; g.beginPath(); g.arc(70, 70, 9, 0, 7); g.fill();
  return c;
}

function level(canvas, src, g) {
  const t = document.createElement('canvas'); t.width = t.height = g;
  const tc = t.getContext('2d', { willReadFrequently: true });
  const sw = src.naturalWidth || src.width, sh = src.naturalHeight || src.height, s = Math.min(sw, sh);
  tc.drawImage(src, (sw - s) / 2, (sh - s) / 2, s, s, 0, 0, g, g);
  const img = tc.getImageData(0, 0, g, g), d = img.data;
  for (let y = 0; y < g; y++) for (let x = 0; x < g; x++) {
    const i = (y * g + x) * 4;
    let l = (0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2]) / 255;
    l = Math.pow(l, 0.9) * 2;                        // 0..2 -> three levels
    const base = Math.floor(l), q = base + ((l - base) > (BAYER[y % 8][x % 8] + 0.5) / 64 ? 1 : 0);
    const c = q >= 2 ? BRIGHT : q === 1 ? DIM : null;
    d[i] = c ? c[0] : 0; d[i + 1] = c ? c[1] : 0; d[i + 2] = c ? c[2] : 0; d[i + 3] = 255;
  }
  tc.putImageData(img, 0, 0);
  const cx = canvas.getContext('2d');
  cx.imageSmoothingEnabled = false;
  cx.drawImage(t, 0, 0, canvas.width, canvas.height);
}

// Covers come from Spotify's CDN. Without a network (the browser says so, or the backend could not reach Spotify) a request would only
// fail and log an error, so the placeholder pattern is used straight away; a load error or a malformed url also ends in the placeholder.
function remote(url) { try { return /^https?:/i.test(url) && new URL(url).origin !== location.origin; } catch { return true; } }
const offline = () => navigator.onLine === false || store.state?.spotify?.online === false;
const unloadable = url => remote(url) && offline();

let timer = 0, token = 0;
// Render url (or placeholder) into canvas. progressive=true resolves coarse -> fine.
export function showCover(canvas, url, progressive, kind) {
  clearTimeout(timer); const my = ++token;
  const steps = progressive ? [14, 28, 56, 140] : [140];
  const run = src => {
    let i = 0;
    const next = () => {
      if (my !== token) return;
      try { level(canvas, src, steps[i]); } catch { if (src !== ph) return run(ph); }
      if (++i < steps.length) timer = setTimeout(next, 150);
    };
    next();
  };
  const ph = placeholder(kind);
  if (!url || unloadable(url)) return run(ph);
  const img = new Image();
  if (remote(url)) img.crossOrigin = 'anonymous';   // e.g. Spotify's CDN: keep the canvas readable
  img.onload = () => my === token && run(img);
  img.onerror = () => my === token && run(ph);
  img.src = url;
}

// Dither `url` (or the placeholder) into a fresh g x g canvas; resolves with it (never rejects). For lists: no shared state.
// `canvas.isPlaceholder` tells the caller the real cover was not used (no url, offline, load error): do not cache it.
export function ditherCover(url, g) {
  return new Promise(res => {
    const out = document.createElement('canvas'); out.width = out.height = g;
    const done = (src, ph) => {
      try { level(out, src, g); out.isPlaceholder = !!ph; } catch { level(out, placeholder(), g); out.isPlaceholder = true; }
      res(out);
    };
    if (!url) return done(placeholder());
    if (unloadable(url)) return done(placeholder(), true);
    const img = new Image();
    if (remote(url)) img.crossOrigin = 'anonymous';
    img.onload = () => done(img); img.onerror = () => done(placeholder(), true);
    img.src = url;
  });
}
