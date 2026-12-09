// SRC / SPOTIFY SETTINGS (SRC > SPOTIFY > EDIT): the Web API account (browse data only; playback runs through Soloist) and the Spotify engine (the Soloist build).
import { store } from '../store.js';
import { h } from '../dom.js';
import { subhead } from './dsp.js';
import { AUTH_TEXT, authState } from '../banner.js';

const ago = epoch => {
  if (epoch == null) return 'NEVER';
  const d = Math.floor((Date.now() / 1000 - epoch) / 86400);
  return d <= 0 ? 'TODAY' : d === 1 ? '1 DAY AGO' : d + ' DAYS AGO';
};
function spotifyAccountRow(ctx, items) {
  const sp = store.state.spotify || { signed_in: false, display_name: null };
  const st = authState();
  const login = !sp.signed_in || st === 'reauth' || st === 'refresh_failed';     // reauth: the token lacks the playback permission
  const act = () => ctx.cmd(login ? 'spotify.login' : 'spotify.logout').catch(e => ctx.toast('ERR ' + e.message));
  const b = h('button', { class: 'btn', onclick: act }, !sp.signed_in ? 'SIGN IN' : login ? 'SIGN IN AGAIN' : 'SIGN OUT');
  items.push({ el: b, kind: 'press', activate: act });
  const problem = st !== 'ok' && st !== 'signed_out';
  const who = problem ? AUTH_TEXT[st] : sp.signed_in ? (sp.display_name || 'SIGNED IN').toUpperCase() : 'NOT SIGNED IN';
  return h('div', { class: 'row tall pad', 'data-row': 'account' }, h('span', {}, 'SPOTIFY ACCOUNT'), h('span', { class: problem ? '' : 'd' }, who), b);
}
function spotifyEngineRows(s) {
  const e = s.spotify?.engine || {}, rows = [];
  const line = (key, label, value, bright) => rows.push(h('div', { class: 'row tall pad', 'data-row': key }, h('span', {}, label), h('span', { class: bright ? '' : 'd' }, value)));
  if (!e.enabled) { line('engine', 'SPOTIFY ENGINE', 'DISABLED'); return rows; }
  const link = s.services?.spotify === false ? 'OFFLINE' : s.services?.spotify_paired === false ? 'NOT PAIRED' : 'CONNECTED';
  const days = e.days_left == null ? '' : e.days_left < 0 ? ' · EXPIRED' : ` · ${e.days_left} DAYS LEFT`;
  line('engine', 'SPOTIFY ENGINE', !e.installed ? 'NOT INSTALLED' : (e.version ? `${String(e.version).toUpperCase()}${e.build_date ? ' (' + e.build_date + ')' : ''}` : 'UNKNOWN') + days,
    e.warn === 'expiring');
  line('check', 'LAST UPDATE CHECK', e.checked == null ? 'NEVER' : `${ago(e.checked)} · ${e.check_ok === false ? 'FAILED' : 'OK'}`, e.warn === 'check_failed');
  line('link', 'CONNECTION', link, link !== 'CONNECTED');
  return rows;
}
export function spotifySettings(ctx, items, title = 'SRC / SPOTIFY SETTINGS') {
  const s = store.state;
  return h('div', {}, subhead(ctx, items, title),
    h('div', { class: 'stack' }, spotifyAccountRow(ctx, items), ...spotifyEngineRows(s),
      h('div', { class: 'note' }, 'THE ACCOUNT ONLY FEEDS BROWSING · PLAYBACK RUNS THROUGH THE ENGINE (SOLOIST, UPDATED WEEKLY, BUILDS EXPIRE AFTER 90 DAYS)')));
}
