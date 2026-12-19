// SRC / SPOTIFY SETTINGS (SRC > SPOTIFY > SETTINGS): the Web API account (browse data only; playback runs through Soloist) and the Spotify engine (the Soloist build).
import { store } from '../store.js';
import { h } from '../dom.js';
import { subhead } from './dsp.js';
import { AUTH_TEXT, authState } from '../banner.js';
import { t, errText } from '../i18n.js';

const ago = epoch => {
  if (epoch == null) return t('NEVER');
  const d = Math.floor((Date.now() / 1000 - epoch) / 86400);
  return d <= 0 ? t('TODAY') : d === 1 ? t('1 DAY AGO') : t('{n} DAYS AGO', { n: d });
};
function spotifyAccountRow(ctx, items) {
  const sp = store.state.spotify || { signed_in: false, display_name: null };
  const st = authState();
  const login = !sp.signed_in || st === 'reauth' || st === 'refresh_failed';     // reauth: the token lacks the playback permission
  const act = () => ctx.cmd(login ? 'spotify.login' : 'spotify.logout').catch(e => ctx.note(errText(e)));
  const b = h('button', { class: 'btn', onclick: act }, !sp.signed_in ? t('SIGN IN') : login ? t('SIGN IN AGAIN') : t('SIGN OUT'));
  items.push({ el: b, kind: 'press', activate: act });
  const problem = st !== 'ok' && st !== 'signed_out';
  const who = problem ? t(AUTH_TEXT[st]) : sp.signed_in ? (sp.display_name || t('SIGNED IN')).toUpperCase() : t('NOT SIGNED IN');
  return h('div', { class: 'row tall pad', 'data-row': 'account' }, h('span', {}, t('SPOTIFY ACCOUNT')), h('span', { class: problem ? '' : 'd' }, who), b);
}
function spotifyEngineRows(s) {
  const e = s.spotify?.engine || {}, rows = [];
  const line = (key, label, value, bright) => rows.push(h('div', { class: 'row tall pad', 'data-row': key }, h('span', {}, label), h('span', { class: bright ? '' : 'd' }, value)));
  if (!e.enabled) { line('engine', t('SPOTIFY ENGINE'), t('DISABLED')); return rows; }
  const link = s.services?.spotify === false ? 'OFFLINE' : s.services?.spotify_connecting ? 'CONNECTING' : s.services?.spotify_paired === false ? 'NOT PAIRED' : 'CONNECTED';       // codes: shown through t()
  const days = e.days_left == null ? '' : e.days_left < 0 ? ' · ' + t('EXPIRED') : ' · ' + t('{n} DAYS LEFT', { n: e.days_left });
  line('engine', t('SPOTIFY ENGINE'), !e.installed ? t('NOT INSTALLED') : (e.version ? `${String(e.version).toUpperCase()}${e.build_date ? ' (' + e.build_date + ')' : ''}` : t('UNKNOWN')) + days,
    e.warn === 'expiring');
  line('check', t('LAST UPDATE CHECK'), e.checked == null ? t('NEVER') : `${ago(e.checked)} · ${e.check_ok === false ? t('FAILED') : t('OK')}`, e.warn === 'check_failed');
  line('link', t('CONNECTION'), t(link), link !== 'CONNECTED');
  return rows;
}
export function spotifySettings(ctx, items, title = 'SRC / SPOTIFY SETTINGS') {
  const s = store.state;
  return h('div', { class: 'scroll' }, subhead(ctx, items, title === 'SRC / SPOTIFY SETTINGS' ? t('SRC / SPOTIFY SETTINGS') : title),
    h('div', { class: 'stack' }, spotifyAccountRow(ctx, items), ...spotifyEngineRows(s),
      h('div', { class: 'note' }, t('THE ACCOUNT ONLY FEEDS BROWSING · PLAYBACK RUNS THROUGH THE ENGINE (SOLOIST, UPDATED WEEKLY, BUILDS EXPIRE AFTER 90 DAYS)'))));
}
