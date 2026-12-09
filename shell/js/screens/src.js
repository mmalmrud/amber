// SRC: source picker.
import { store } from '../store.js';
import { h } from '../dom.js';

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
export function createSrc(ctx) {
  return {
    sig: () => (store.state?.now.source || '') + '|' + (spotifyHint(store.state) || ''),
    build(items) {
      const cur = store.state?.now.source, hint = spotifyHint(store.state);
      return h('div', { class: 'src stack' }, SOURCES.map(([id, name, sub0]) => {
        const nas = id === 'nas';                                    // NAS browsing is not built yet (docs/ARCHITECTURE.md "NAS design")
        const sub = id === 'spotify' && hint ? hint : sub0;
        const pick = () => {
          if (nas) return ctx.toast('NAS NOT CONFIGURED');
          ctx.cmd('source.select', { source: id }).catch(() => {});
          if (id === 'spotify') ctx.browse.openRoot('spotify');       // SPOTIFY: select the source and browse the library
        };
        const row = h('button', { class: 'row' + (nas ? ' d nas' : id === cur ? ' on' : '') + (id === 'spotify' && hint ? ' warn' : ''), onclick: pick },
          h('span', {}, (id === cur && !nas ? '> ' : '  ') + name), h('small', {}, nas ? 'NAS NOT CONFIGURED' : sub));
        items.push({ el: row, kind: 'press', activate: pick });
        return row;
      }));
    },
  };
}
