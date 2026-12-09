// Spotify Web API account banner (browse and queue screens): says what is wrong with the sign-in and offers SIGN IN.
import { store } from './store.js';
import { h } from './dom.js';

export const AUTH_TEXT = {
  signed_out: 'NOT SIGNED IN TO SPOTIFY', expired: 'SPOTIFY SESSION EXPIRED',
  reauth: 'NEW SPOTIFY PERMISSION NEEDED', refresh_failed: 'SPOTIFY TOKEN REFRESH FAILED',
};
// ok | signed_out | expired | reauth | refresh_failed (state.spotify.auth; older backends only send signed_in / needs_reauth)
export function authState(s = store.state) {
  const sp = s?.spotify;
  if (!sp) return 'ok';
  return sp.auth || (sp.signed_in ? (sp.needs_reauth ? 'reauth' : 'ok') : 'signed_out');
}
export const netDown = msg => /unreachable|timed? ?out|no link/i.test(String(msg || ''));

// A 72 px bar: the problem on the left, a 64 px SIGN IN button on the right. Returns null when the account is fine (or `skip` lists its state).
export function authBanner(ctx, items, skip = []) {
  const st = authState();
  if (st === 'ok' || skip.includes(st)) return null;
  const go = () => ctx.cmd('spotify.login').catch(e => ctx.toast('ERR ' + String(e.message || e).toUpperCase().slice(0, 50)));
  const b = h('button', { class: 'btn big abtn', onclick: go }, 'SIGN IN');
  items.push({ el: b, kind: 'press', activate: go });
  return h('div', { class: 'abanner', 'data-auth': st }, h('span', { class: 'atx' }, AUTH_TEXT[st] || 'SPOTIFY ACCOUNT PROBLEM'), b);
}
