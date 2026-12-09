// SRC: source picker.
import { store } from '../store.js';
import { h } from '../dom.js';
import { btConnected, bluetoothSettings } from './bluetooth.js';
import { spotifySettings } from './spotify_settings.js';
import { subhead } from './dsp.js';

const SOURCES = [
  ['nas', 'NAS LIBRARY', 'MPD'], ['spotify', 'SPOTIFY', 'CONNECT'],
  ['bluetooth', 'BLUETOOTH', 'A2DP SINK'], ['youtube', 'YOUTUBE', 'MPV · COLOR VIDEO'],
];
// What is wrong with the Spotify engine (Soloist), if anything: shown instead of "CONNECT" on the SPOTIFY row.
export function spotifyHint(s) {
  const name = store.get('spotify.device_name') || 'Amber';
  if (s?.services?.spotify === false) return 'SPOTIFY ENGINE OFFLINE';
  if (s?.services?.spotify_paired === false) return `PAIR: CHOOSE '${String(name).toUpperCase()}' IN A SPOTIFY APP ONCE`;
  return null;
}
const EDIT = { nas: 'NAS', spotify: 'SPOTIFY', bluetooth: 'BLUETOOTH' };     // sources with their own settings: an EDIT button in the row opens SRC / <name> SETTINGS
// NAS settings are a placeholder until NAS browsing is built (docs/ARCHITECTURE.md "NAS design").
function nasSettings(ctx, items) {
  const line = (a, b) => h('div', { class: 'row tall pad' }, h('span', {}, a), h('span', { class: 'd' }, b));
  return h('div', {}, subhead(ctx, items, 'SRC / NAS SETTINGS'), h('div', { class: 'stack' },
    line('SHARE TYPE', 'SMB · NFS · DLNA'), line('SERVER', 'NOT SET'), line('LIBRARY', 'NOT SCANNED'),
    h('div', { class: 'note' }, 'NAS BROWSING IS NOT BUILT YET · THIS SCREEN WILL HOLD THE SHARE AND SCAN SETTINGS')));
}
const SETTINGS = { spotify: spotifySettings, bluetooth: bluetoothSettings, nas: nasSettings };
export function createSrc(ctx, route) {
  return {
    // the settings sub-screens re-render live: they depend on the settings values, the Spotify account/engine, the services and Bluetooth
    sig: () => JSON.stringify([route.sub, store.state?.now.source, spotifyHint(store.state), store.state?.bluetooth?.available, store.state?.bluetooth?.pairing?.active, btConnected(store.state)?.name,
      route.sub ? [store.settings?.values, store.state?.spotify, store.state?.services, store.state?.bluetooth] : null]),
    build(items) {
      if (SETTINGS[route.sub]) return SETTINGS[route.sub](ctx, items);
      const cur = store.state?.now.source, hint = spotifyHint(store.state);
      return h('div', { class: 'src stack' }, SOURCES.map(([id, name, sub0]) => {
        const nas = id === 'nas';                                    // NAS browsing is not built yet (docs/ARCHITECTURE.md "NAS design")
        const bt = store.state?.bluetooth;
        const sub = id === 'spotify' && hint ? hint : id === 'bluetooth' ? (!bt?.available ? 'NOT AVAILABLE' : btConnected(store.state) ? 'CONNECTED: ' + String(btConnected(store.state).name).toUpperCase() : bt.pairing?.active ? 'PAIRING...' : sub0) : sub0;
        const pick = () => {
          if (nas) return ctx.toast('NAS NOT CONFIGURED · SEE EDIT');
          ctx.cmd('source.select', { source: id }).catch(() => {});
          if (id === 'spotify') ctx.browse.openRoot('spotify');       // SPOTIFY: select the source and browse the library
          if (id === 'bluetooth') ctx.go('bt');                       // BLUETOOTH: select the source, then pair / manage phones
        };
        const active = id === cur && !nas;
        // .srow carries the row border (and the amber fill when active); the source button fills it, EDIT sits at its right edge
        const row = h('button', { class: 'row' + (nas ? ' d nas' : '') + (id === 'spotify' && hint ? ' warn' : ''), onclick: pick },
          h('span', {}, (active ? '> ' : '  ') + name), h('small', {}, nas ? 'NAS NOT CONFIGURED' : sub));
        items.push({ el: row, kind: 'press', activate: pick });
        const box = h('div', { class: 'srow' + (active ? ' on' : '') }, row);
        if (EDIT[id]) {
          const edit = () => ctx.go('src', id);
          const eb = h('button', { class: 'edit', onclick: edit, 'aria-label': EDIT[id] + ' SETTINGS' }, 'EDIT');
          items.push({ el: eb, kind: 'press', activate: edit });
          box.append(eb);
        }
        return box;
      }));
    },
  };
}
