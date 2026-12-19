// Tiny DOM + formatting helpers.
import { t } from './i18n.js';
export function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'style') e.style.cssText = v;
    else if (v !== false && v != null) e.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) e.append(c.nodeType ? c : String(c));
  return e;
}
export const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
export const pct = (v, lo, hi) => (hi > lo ? clamp(((v - lo) / (hi - lo)) * 100, 0, 100) : 0);
export const blocks = (p, n = 10) => '█'.repeat(Math.round(p / 100 * n)) + '░'.repeat(n - Math.round(p / 100 * n));
export const pretty = s => String(s).replace(/_/g, ' ').toUpperCase();
export const mmss = s => { s = Math.max(0, Math.floor(s)); return String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0'); };

export function labelFor(key, sc) {
  if (sc && sc.label) return t(String(sc.label)).toUpperCase();
  return t(pretty(key.split('.').pop().replace(/_(db|hz|ms|s|dbfs)$/i, '')));
}
export function fmtValue(sc, v) {
  if (v === undefined || v === null) return '--';
  if (sc.type === 'bool') return v ? t('ON') : t('OFF');
  if (sc.value_labels && sc.value_labels[v] != null) return t(String(sc.value_labels[v])).toUpperCase();
  const unit = sc.unit || '';
  if (typeof v === 'number') {
    if (unit === 's' || unit === 'min') {                      // timers: 0 = NEVER
      const s = unit === 'min' ? v * 60 : v;
      return s === 0 ? t('NEVER') : s < 60 ? s + ' ' + t('SEC') : (s / 60) + ' ' + t('MIN');
    }
    const n = Math.round(v * 100) / 100;
    if (unit === 'Hz' && n >= 1000) return (Math.round(n / 10) / 100) + ' kHz';      // 48000 Hz reads '48 kHz' everywhere
    return (unit.toLowerCase() === 'db' && n > 0 ? '+' : '') + n + (unit ? (unit === '%' ? '%' : ' ' + unit.toUpperCase().replace('DBFS', 'dBFS').replace('DB', 'dB')) : '');
  }
  return t(pretty(v));
}
// Volume is always shown in dB rounded to 0.5, e.g. "-36.5 dB".
export const fmtDb = db => `${Math.round(db * 2) / 2} dB`;
