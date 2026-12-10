// SRC: source picker.
import { store } from '../store.js';
import { h } from '../dom.js';
import { btConnected, bluetoothSettings } from './bluetooth.js';
import { spotifySettings } from './spotify_settings.js';
import { youtubeSettings } from './youtube_settings.js';
import { createNas, nasSummary, nasServers } from './nas.js';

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
const EDIT = { nas: 'NAS', spotify: 'SPOTIFY', bluetooth: 'BLUETOOTH', youtube: 'YOUTUBE' };     // sources with their own settings: an EDIT button in the row opens SRC / <name> SETTINGS
const SETTINGS = { spotify: spotifySettings, bluetooth: bluetoothSettings, youtube: youtubeSettings };
export function createSrc(ctx, route) {
  const nasScreen = createNas(ctx, route);
  const isNas = () => route.sub === 'nas' || route.sub === 'nas:+';
  return {
    parent: sub => (sub === 'nas' || sub === 'nas:+' ? nasScreen.parent(sub) : null),
    leave: () => nasScreen.leave(),
    sheetOpen: () => nasScreen.sheetOpen(),
    // the settings sub-screens re-render live: they depend on the settings values, the Spotify account/engine, the services and Bluetooth
    sig: () => JSON.stringify([route.sub, store.state?.now.source, spotifyHint(store.state), store.state?.bluetooth?.available, store.state?.youtube?.available, store.state?.bluetooth?.pairing?.active, btConnected(store.state)?.name,
      route.sub && !isNas() ? [store.settings?.values, store.state?.spotify, store.state?.services, store.state?.bluetooth, store.state?.youtube] : null, store.state?.nas?.servers?.length, isNas() ? nasScreen.sig() : null, nasSummary(store.state)]),
    build(items) {
      if (isNas()) return nasScreen.build(items);
      if (SETTINGS[route.sub]) return SETTINGS[route.sub](ctx, items);
      const cur = store.state?.now.source, hint = spotifyHint(store.state);
      return h('div', { class: 'src stack' }, SOURCES.map(([id, name, sub0]) => {
        const nas = id === 'nas', nasOff = nas && !nasServers(store.state).length;      // NAS: enabled once a server is configured (EDIT adds one)
        const bt = store.state?.bluetooth;
        const sub = id === 'youtube' && store.state?.youtube?.available === false ? 'YT-DLP / MPV MISSING' : id === 'spotify' && hint ? hint : id === 'bluetooth' ? (!bt?.available ? 'NOT AVAILABLE' : btConnected(store.state) ? 'CONNECTED: ' + String(btConnected(store.state).name).toUpperCase() : bt.pairing?.active ? 'PAIRING...' : sub0) : sub0;
        const pick = () => {
          if (nasOff) return ctx.toast('NAS NOT CONFIGURED · TAP EDIT TO ADD A SERVER');
          ctx.cmd('source.select', { source: id }).catch(() => {});
          if (id === 'spotify') ctx.browse.openRoot('spotify');       // SPOTIFY: select the source and browse the library
          if (id === 'nas') ctx.browse.openRoot('nas');               // NAS: select the source and browse the servers
          if (id === 'youtube') ctx.browse.openRoot('youtube');       // YOUTUBE: select the source and open the search
          if (id === 'bluetooth') ctx.go('bt');                       // BLUETOOTH: select the source, then pair / manage phones
        };
        const active = id === cur && !nasOff;
        // .srow carries the row border (and the amber fill when active); the source button fills it, EDIT sits at its right edge
        const row = h('button', { class: 'row' + (nasOff ? ' d nas' : '') + (id === 'spotify' && hint ? ' warn' : ''), onclick: pick },
          h('span', {}, (active ? '> ' : '  ') + name), h('small', {}, nas ? nasSummary(store.state) : sub));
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
