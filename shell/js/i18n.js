// Panel language (display.language: en | sv). The English text IS the key: t('FORGET {name}?', { name }) returns it unchanged in English and
// the entry of the Swedish table (js/lang_sv.js) in Swedish; a missing entry falls back to the English text, so a gap never breaks a screen.
// {name} placeholders are filled from params. Music metadata (titles, artists, playlists) and names the user typed never go through t().
// tr(text) translates a text that arrives ready-made from the backend (notice, error message, page title): exact entry, else an entry with
// {placeholders} matched like a pattern. Changing the language re-renders live: setLang() calls the onLang listeners (main.js re-renders).
import { SV } from './lang_sv.js';

let cur = 'en';
try { if (localStorage.getItem('amber.lang') === 'sv') cur = 'sv'; } catch { /* storage blocked */ }       // the last language, so a reload does not flash English before the settings arrive
const listeners = new Set();
let pats = null, upper = null;

export const N_ = s => s;                       // marks a text that is translated later (constant tables): the key extractor of the tests sees it
export const lang = () => cur;
export const misses = { t: new Set(), tr: new Set() };     // texts asked for in Swedish without an entry (the tests read this after walking the screens)
export const onLang = fn => { listeners.add(fn); };
export function setLang(l) {
  l = l === 'sv' ? 'sv' : 'en';
  if (l === cur) return;
  cur = l; document.documentElement.lang = l; applyStatic();
  try { localStorage.setItem('amber.lang', l); } catch { /* storage blocked */ }
  for (const f of listeners) f(l);
}

const fill = (s, p) => (p ? s.replace(/\{(\w+)\}/g, (m, k) => (p[k] == null ? m : p[k])) : s);
export function t(key, params) {
  if (cur === 'en') return fill(key, params);
  if (SV[key] == null && misses.t.size < 5000) misses.t.add(key);
  return fill(SV[key] ?? key, params);
}

// Backend text -> panel language: exact entry, then case-insensitive, then entries with {placeholders} as patterns.
export function tr(text) {
  text = String(text ?? '');
  if (cur === 'en' || !text) return text;
  if (SV[text] != null) return SV[text];
  if (!upper) { upper = new Map(); for (const k of Object.keys(SV)) if (!k.includes('{')) upper.set(k.toUpperCase(), SV[k]); }
  const u = upper.get(text.toUpperCase()); if (u != null) return u;
  if (!pats) {
    pats = Object.keys(SV).filter(k => k.includes('{')).map(k => {
      const names = [];
      const src = k.split(/\{(\w+)\}/).map((part, i) => { if (i % 2) { names.push(part); return '([\\s\\S]+?)'; } return part.replace(/[.*+?^$()|[\]\\{}]/g, '\\$&'); }).join('');
      return { re: new RegExp('^' + src + '$', 'i'), names, to: SV[k] };
    });
  }
  for (const p of pats) { const m = p.re.exec(text); if (m) return fill(p.to, Object.fromEntries(p.names.map((n, i) => [n, m[i + 1]]))); }
  const m = /^([^:]{1,40}): ([\s\S]+)$/.exec(text);          // "<setting or name>: <reason>" (settings validation, "PLAYBACK FAILED: ..."): both parts are translated
  if (m) { const a = tr(m[1]), r = tr(m[2]); if (a !== m[1] || r !== m[2]) return a + ': ' + r; }
  if (misses.tr.size < 5000) misses.tr.add(text);
  return text;
}
// The text of a refused command: the reply carries `key` (English template) + `params` when the message has a variable part, so it is translated
// with t(); otherwise (and for errors that never came from the backend) tr() matches the finished text against the table.
export const errMsg = e => (e?.key ? t(e.key, e.params) : tr(String(e?.message || e)));
// "ERR <backend message>", translated and cut to n characters
export const errText = (e, n = 50) => t('ERR') + ' ' + errMsg(e).toUpperCase().slice(0, n);

// Text of the elements that live in index.html (the tabs, the fixed top-bar chips, KBD).
const STATIC = { nolink: 'NO LINK TO AMBER · RETRYING', 'st-clip': 'CLIP', 'st-dsp': 'DSP OFFLINE', 'st-mute': 'MUTE', kbd: 'KBD' };
export function applyStatic() {
  const $ = id => document.getElementById(id);
  document.querySelectorAll('.tab').forEach(b => { b.textContent = t(b.dataset.tab.toUpperCase()); });
  for (const [id, key] of Object.entries(STATIC)) if ($(id)) $(id).textContent = t(key);
  if ($('kbd')) $('kbd').title = t('on-screen keyboard');
}
if (cur === 'sv') { document.documentElement.lang = 'sv'; applyStatic(); }
