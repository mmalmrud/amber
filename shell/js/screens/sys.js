// SYS: list menu and its sub-screens.
import { store } from '../store.js';
import { h } from '../dom.js';
import { settingRow, segmented } from '../controls.js';
import { subhead } from './dsp.js';
import { AUTH_TEXT, authState } from '../banner.js';
import { btStatus } from './bluetooth.js';

const DISPLAY_KEYS = ['display.brightness', 'display.glow', 'display.scanlines', 'display.motion'];
const col = (title, rows) => h('div', {}, h('div', { class: 'lab' }, title), h('div', { class: 'stack' }, rows));

function menu(ctx, items) {
  const s = store.state;
  const entries = [
    ['ROOM CORRECTION', 'WIZARD', 'room'], ['OUTPUT MODE', s.output.label, 'output'], ['AUDIO SETTINGS', 'FORMAT · LIMITS', 'audio'],
    ['DISPLAY & IDLE', 'GLOW · TIMERS', 'display'], ['NETWORK', 'WI-FI · NAS', 'network'], ['SPOTIFY', spotifySummary(s), 'spotify'],
    ['BLUETOOTH', store.get('bluetooth.enabled') === false ? 'OFF' : s.bluetooth?.available ? (s.bluetooth.connected ? 'CONNECTED' : 'READY') : 'NOT AVAILABLE', 'bluetooth'],
    ['POWER DOWN', '', 'poweroff'],
  ];
  const rows = entries.map(([name, sub, to]) => {
    const go = () => ctx.go('sys', to);
    const r = h('button', { class: 'row tall pad', onclick: go }, h('span', {}, '> ' + name), h('span', { class: 'd' }, sub));
    items.push({ el: r, kind: 'press', activate: go }); return r;
  });
  return h('div', { class: 'stack scroll' }, rows);          // eight rows: more than the view is high, so it scrolls (focus follows)
}
// ---- SPOTIFY: Web API account (browse data only; playback runs through Soloist) and the Spotify engine (the Soloist build).
const ago = epoch => {
  if (epoch == null) return 'NEVER';
  const d = Math.floor((Date.now() / 1000 - epoch) / 86400);
  return d <= 0 ? 'TODAY' : d === 1 ? '1 DAY AGO' : d + ' DAYS AGO';
};
// Engine problems in order of importance: [text, severity]; severity 'warn' = shown bright.
function engineIssue(s) {
  const e = s.spotify?.engine;
  if (!e || !e.enabled) return null;
  if (s.services?.spotify === false) return 'ENGINE OFFLINE';
  if (s.services?.spotify_paired === false) return 'NOT PAIRED';
  if (e.installed && e.days_left != null && e.days_left < 0) return 'ENGINE EXPIRED';
  if (e.warn === 'expiring') return `ENGINE ${e.days_left} DAYS LEFT`;
  if (e.warn === 'check_failed') return 'UPDATE CHECK FAILED';
  return null;
}
const SUMMARY = { signed_out: 'NOT SIGNED IN', expired: 'SESSION EXPIRED', reauth: 'NEW PERMISSION NEEDED', refresh_failed: 'TOKEN REFRESH FAILED' };
function spotifySummary(s) {
  const a = authState(s);
  if (a !== 'ok') return SUMMARY[a];
  const issue = engineIssue(s);
  if (issue) return issue;
  const e = s.spotify?.engine;
  return e?.enabled && e.days_left != null ? `ENGINE ${e.days_left} DAYS` : 'SIGNED IN';
}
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
function spotify(ctx, items) {
  const s = store.state;
  return h('div', {}, subhead(ctx, items, 'SYS / SPOTIFY'),
    h('div', { class: 'stack' }, spotifyAccountRow(ctx, items), ...spotifyEngineRows(s),
      h('div', { class: 'note' }, 'THE ACCOUNT ONLY FEEDS BROWSING · PLAYBACK RUNS THROUGH THE ENGINE (SOLOIST, UPDATED WEEKLY, BUILDS EXPIRE AFTER 90 DAYS)')));
}
// ---- BLUETOOTH settings (pairing itself is SRC > BLUETOOTH). The device name is shown, not edited here: the settings rows have no text entry.
function bluetooth(ctx, items) {
  const rows = ['bluetooth.enabled', 'bluetooth.pair_window_s', 'bluetooth.auto_source'].map(k => settingRow(k, items)).filter(Boolean);
  const name = h('div', { class: 'row tall pad', 'data-row': 'name' }, h('span', {}, 'DEVICE NAME'), h('span', { class: 'd' }, String(store.get('bluetooth.device_name') || 'Amber').toUpperCase()));
  const st = h('div', { class: 'row tall pad', 'data-row': 'status' }, h('span', {}, 'STATUS'), h('span', { class: 'd' }, btStatus(store.state)));
  return h('div', {}, subhead(ctx, items, 'SYS / BLUETOOTH'),
    h('div', { class: 'stack' }, st, name, ...rows,
      h('div', { class: 'note' }, 'ON/OFF NEEDS A BACKEND RESTART · AUTO SOURCE: A PHONE THAT STARTS PLAYING TAKES OVER (LAST STARTED WINS) · PAIR IN SRC > BLUETOOTH')));
}
function placeholder(ctx, items, title, msg) {
  return h('div', {}, subhead(ctx, items, title), h('div', { class: 'center' }, h('div', {}, msg), h('div', { class: 'd' }, 'NOT AVAILABLE YET')));
}
function output(ctx, items) {
  const s = store.state, mapRow = (a, b) => h('div', { class: 'row' }, h('span', {}, a), h('span', { class: 'd', style: 'padding-right:16px' }, b));
  const mode = store.schemaFor('output.mode')
    ? segmented('output.mode', items)
    : h('div', { class: 'row' }, h('span', {}, 'MODE'), h('span', { class: 'd', style: 'padding-right:16px' }, s.output.label));
  const rest = store.keys(/^output\./).filter(k => k !== 'output.mode').map(k => settingRow(k, items));
  return h('div', {}, subhead(ctx, items, 'SYS / OUTPUT MODE'),
    h('div', { class: 'cols' },
      h('div', {}, h('div', { class: 'lab' }, 'SUB'), mode, h('div', { class: 'stack', style: 'margin-top:12px' }, rest)),
      col('CHANNEL MAP', [mapRow('1-2 MAINS', 'FULL RANGE L/R'), mapRow('3-4 VU METERS', 'METER FEED'), mapRow('5-6 SUB', 'SUB OUT'), mapRow('7-8 PHONES', 'FIXED')])),
    h('div', { class: 'row', style: 'margin-top:12px' }, h('span', {}, 'HEADPHONES: ' + (s.output.headphones ? 'PLUGGED' : 'UNPLUGGED')), h('span', { class: 'd', style: 'padding-right:16px' }, 'PLUG IN MUTES OTHER OUTPUTS')));
}
function twoCols(ctx, items, title, a, b, note) {
  const rows = ks => ks.map(k => settingRow(k, items));
  return h('div', { class: 'scroll' }, subhead(ctx, items, title),
    h('div', { class: 'cols' }, col(a[0], rows(a[1])), b[1].length ? col(b[0], rows(b[1])) : null),
    note ? h('div', { class: 'note' }, note) : null);
}
function audio(ctx, items) {
  const keys = store.keys(/^(audio|vu)\./), fmt = keys.filter(k => /sample_rate|resampler|dither|bits|limiter/.test(k));
  return twoCols(ctx, items, 'SYS / AUDIO SETTINGS', ['FORMAT & LIMITS', fmt], ['LEVELS & METERS', keys.filter(k => !fmt.includes(k))], 'SAMPLE RATE ALSO NEEDS ./INSTALL.SH TO MATCH PIPEWIRE · BRIEF DROPOUT ON CHANGE');
}
function display(ctx, items) {
  const dk = DISPLAY_KEYS.filter(k => store.schemaFor(k) && store.schemaFor(k).ui !== false);
  const idle = [...store.keys(/^(display|standby)\./)].filter(k => !DISPLAY_KEYS.includes(k));
  return twoCols(ctx, items, 'SYS / DISPLAY & IDLE', ['DISPLAY', dk], ['IDLE & STANDBY', idle], 'CHANGES APPLY LIVE · ANY TOUCH OR ENCODER TURN WAKES THE SCREEN');
}
function poweroff(ctx, items) {
  const cancel = () => ctx.go('sys'), ok = () => { ctx.cmd('system.poweroff', { confirm: true }).catch(() => {}); ctx.toast('POWERING DOWN...'); ctx.go('sys'); };
  const b1 = h('button', { class: 'btn big', onclick: cancel }, 'CANCEL'), b2 = h('button', { class: 'btn big on', onclick: ok }, 'POWER OFF');
  items.push({ el: b1, kind: 'press', activate: cancel }, { el: b2, kind: 'press', activate: ok });
  return h('div', { class: 'confirm' }, h('div', { class: 'box' }, h('div', {}, 'POWER DOWN?'), h('div', { class: 'd', style: 'font-size:26px' }, 'AUDIO STOPS AND THE STREAMER SHUTS DOWN'), h('div', { class: 'seg' }, b1, b2)));
}

export function createSys(ctx, route) {
  return {
    sig: () => store.state ? JSON.stringify([route.sub, store.state.output, store.state.spotify, store.state.services, store.state.bluetooth?.available, store.state.bluetooth?.connected, store.state.bluetooth?.pairing?.active, store.settings.values, Object.keys(store.settings.schema).length]) : '',
    build(items) {
      if (!store.state) return h('div');
      switch (route.sub) {
        case 'room': return placeholder(ctx, items, 'SYS / ROOM CORRECTION', 'ROOM CORRECTION WIZARD · MILESTONE 5');
        case 'network': return placeholder(ctx, items, 'SYS / NETWORK', 'WI-FI AND NAS SETTINGS');
        case 'output': return output(ctx, items);
        case 'audio': return audio(ctx, items);
        case 'display': return display(ctx, items);
        case 'spotify': return spotify(ctx, items);
        case 'bluetooth': return bluetooth(ctx, items);
        case 'poweroff': return poweroff(ctx, items);
        default: return menu(ctx, items);
      }
    },
  };
}
