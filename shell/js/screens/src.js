// SRC: source picker.
import { store } from '../store.js';
import { h } from '../dom.js';
import { btConnected, bluetoothSettings } from './bluetooth.js';
import { spotifySettings } from './spotify_settings.js';
import { youtubeSettings } from './youtube_settings.js';
import { createNas, nasServers } from './nas.js';
import { usbList, usbSettings, usbSummary, usbSig, usbInputs, NO_INPUTS } from './usb.js';
import { CAPS } from './browse.js';
import { t, tr, N_ } from '../i18n.js';
import { createStrip, stripSig } from './strip.js';

const SOURCES = [
  ['nas', N_('NAS LIBRARY'), 'MPD'], ['spotify', 'SPOTIFY', N_('READY')],
  ['bluetooth', 'BLUETOOTH', N_('A2DP SINK')], ['youtube', 'YOUTUBE', N_('MPV · COLOR VIDEO')], ['usb', 'USB', N_('CAPTURE CARDS')],
];
// What is wrong with the Spotify engine (Soloist), if anything: shown instead of "CONNECT" on the SPOTIFY row.
export function spotifyHint(s, engine = true) {       // engine: also report the engine connection being down (Now screen); SRC rows leave that to browse/play
  const name = store.get('spotify.device_name') || 'Amber';
  if (engine && s?.services?.spotify === false) return t('SPOTIFY ENGINE NOT RUNNING');
  if (s?.services?.spotify_connecting) return t('SPOTIFY CONNECTING...');
  if (s?.services?.spotify_paired === false) return t("PAIR: CHOOSE '{name}' IN A SPOTIFY APP ONCE", { name: String(name).toUpperCase() });
  return null;
}
// Live state of a source row: [css class, English label]. One word each, shown at the row's right edge before EDIT.
export function sourceStatus(id, o) {
  const st = store.state;
  if (id === 'nas') {
    if (o.nasOff) return ['off', 'NOT SET UP'];
    // no reachability here: a server that cannot be reached shows when it is browsed or played
  } else if (id === 'usb') { if (o.usbOff) return ['off', 'NOT CONNECTED']; }
  else if (id === 'spotify') {
    if (st?.services?.spotify_connecting || st?.services?.spotify_paired === false) return ['off', 'NOT CONNECTED'];
  } else if (id === 'bluetooth') {
    if (!o.bt?.available) return ['bad', 'UNAVAILABLE'];
    if (!btConnected(st)) return ['off', 'NOT CONNECTED'];
  } else if (id === 'youtube' && st?.youtube?.available === false) return ['bad', 'UNAVAILABLE'];
  return o.playing ? ['play', 'PLAYING'] : ['ok', 'READY'];
}
// "2 SERVERS": the NAS row's count only; the per-server OFFLINE note of nasSummary belongs to the NAS screen, not to this row.
const nasCount = s => { const n = nasServers(s).length; return n === 1 ? t('{n} SERVER', { n }) : t('{n} SERVERS', { n }); };
// The source the SRC header's SEARCH opens: the active one if it can search, else the first ready one.
const searchSource = () => [store.state?.now?.source, 'spotify', 'nas', 'youtube'].find(x => CAPS[x]?.ready) || null;
const EDIT = { nas: 'NAS', spotify: 'SPOTIFY', bluetooth: 'BLUETOOTH', youtube: 'YOUTUBE', usb: 'USB' };     // sources with their own settings: an EDIT button in the row opens SRC / <name> SETTINGS
const SETTINGS = { spotify: spotifySettings, bluetooth: bluetoothSettings, youtube: youtubeSettings, usb: usbList, 'usb:edit': usbSettings };
const EDIT_SUB = { usb: 'usb:edit' };               // the USB row opens the input list; its EDIT button the per-input settings
export function createSrc(ctx, route) {
  const nasScreen = createNas(ctx, route);
  const isNas = () => route.sub === 'nas' || route.sub === 'nas:+';
  return {
    parent: sub => (sub === 'nas' || sub === 'nas:+' ? nasScreen.parent(sub) : null),
    leave: () => nasScreen.leave(),
    sheetOpen: () => nasScreen.sheetOpen(),
    // the settings sub-screens re-render live: they depend on the settings values, the Spotify account/engine, the services and Bluetooth
    sig: () => JSON.stringify([stripSig(), route.sub, store.state?.now.source, spotifyHint(store.state, false), store.state?.bluetooth?.available, store.state?.youtube?.available, store.state?.bluetooth?.pairing?.active, btConnected(store.state)?.name,
      route.sub && !isNas() ? [store.settings?.values, store.state?.spotify, store.state?.services, store.state?.bluetooth, store.state?.youtube] : null, store.state?.nas?.servers?.length, isNas() ? nasScreen.sig() : null, nasCount(store.state), route.sub && route.sub.startsWith('usb') ? store.settings?.values?.usb : null, usbSig(store.state)]),
    build(items) {
      if (isNas()) return nasScreen.build(items);
      if (SETTINGS[route.sub]) return SETTINGS[route.sub](ctx, items);
      const cur = store.state?.now.source, hint = spotifyHint(store.state, false);
      const searchSrc = searchSource();
      const go = () => (searchSrc ? ctx.browse.openSearch(searchSrc) : ctx.note(t('NOTHING TO SEARCH: SET UP A SOURCE FIRST')));
      const sb = h('button', { class: 'btn big srch', onclick: go }, t('SEARCH'));
      items.push({ el: sb, kind: 'press', activate: go });
      // SEARCH and the F28 (ui-home) recents/favourites strip share one 64 px line: ui-home's strip mounts inside `.shead` after SEARCH, so the line plus five 72 px rows fit the view.
      return h('div', { class: 'src stack scroll' }, h('div', { class: 'shead' }, sb, createStrip(ctx, items)), SOURCES.map(([id, name, sub0]) => {
        const nas = id === 'nas', nasOff = nas && !nasServers(store.state).length;      // NAS: enabled once a server is configured (EDIT adds one)
        const usb = id === 'usb', usbOff = usb && !usbInputs(store.state).length;        // USB: greyed while no capture card is connected
        const bt = store.state?.bluetooth;
        const sub = usb ? usbSummary(store.state) : id === 'youtube' && store.state?.youtube?.available === false ? t('YT-DLP / MPV MISSING') : id === 'spotify' && hint ? hint : id === 'bluetooth' ? (!bt?.available ? t('NOT AVAILABLE') : btConnected(store.state) ? t('CONNECTED: {name}', { name: String(btConnected(store.state).name).toUpperCase() }) : bt.pairing?.active ? t('PAIRING...') : t(sub0)) : id === 'spotify' ? '' : t(sub0);
        const st = sourceStatus(id, { nasOff, usbOff, hint, bt, playing: id === cur && !!store.state?.now?.playing });
        const pick = () => {
          if (nasOff) return nasScreen.add();                       // NAS not configured: the tap opens the ADD NAS wizard
          if (usbOff) return ctx.note(NO_INPUTS);
          if (usb) return ctx.go('src', 'usb');                       // USB: pick the input in the list (it selects the source when played)
          // Spotify, NAS and YouTube only browse: the source switches when playback starts (the backend selects it then), so looking
          // around never cuts what is playing. Bluetooth is the exception: the phone drives it, so selecting it is the point of the row.
          if (id === 'spotify') ctx.browse.openRoot('spotify');
          if (id === 'nas') ctx.browse.openRoot('nas');
          if (id === 'youtube') ctx.browse.openRoot('youtube');
          if (id === 'bluetooth') { ctx.cmd('source.select', { source: id }).then(() => ctx.toast(t('SOURCE: {name}', { name: t(name) })), e => (ctx.fail || (() => {}))(e)); ctx.go('bt'); }
        };
        const active = id === cur && !nasOff && !usbOff;
        // .srow carries the row border (and the amber fill when active); the source button fills it, EDIT sits at its right edge
        const row = h('button', { class: 'row' + (nasOff || usbOff ? ' d nas' : '') + (id === 'spotify' && hint ? ' warn' : ''), onclick: pick },
          h('span', {}, (active ? '> ' : '  ') + t(name)), h('span', { class: 'rt' }, nasOff ? null : h('small', {}, nas ? nasCount(store.state) : sub), h('b', { class: 'st st-' + st[0] }, t(st[1]))));
        items.push({ el: row, kind: 'press', activate: pick });
        const box = h('div', { class: 'srow' + (active ? ' on' : '') }, row);
        if (EDIT[id]) {
          const edit = () => ctx.go('src', EDIT_SUB[id] || id);
          const eb = h('button', { class: 'edit', onclick: edit, 'aria-label': EDIT[id] + ' SETTINGS' }, t('SETTINGS'));
          items.push({ el: eb, kind: 'press', activate: edit });
          box.append(eb);
        }
        return box;
      }));
    },
  };
}
