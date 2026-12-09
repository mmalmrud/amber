// SRC: source picker.
import { store } from '../store.js';
import { h } from '../dom.js';

const SOURCES = [
  ['nas', 'NAS LIBRARY', 'MPD'], ['spotify', 'SPOTIFY', 'CONNECT'],
  ['bluetooth', 'BLUETOOTH', 'A2DP SINK'], ['youtube', 'YOUTUBE', 'MPV · COLOR VIDEO'],
];
export function createSrc(ctx) {
  return {
    sig: () => (store.state?.now.source || '') + (store.get('apps.spotify.mode') || ''),
    build(items) {
      const cur = store.state?.now.source;
      return h('div', { class: 'src stack' }, SOURCES.map(([id, name, sub0]) => {
        const sub = id === 'spotify' && store.get('apps.spotify.mode') === 'webplayer' ? 'WEB PLAYER' : sub0;
        const nas = id === 'nas';                                    // NAS browsing is not built yet (docs/ARCHITECTURE.md "NAS design")
        const pick = () => {
          if (nas) return ctx.toast('NAS NOT CONFIGURED');
          ctx.cmd('source.select', { source: id }).catch(() => {});
          // Spotify plays through Soloist (cast from the Spotify app) unless apps.spotify.mode is 'webplayer'
          const web = id === 'youtube' || (id === 'spotify' && store.get('apps.spotify.mode') === 'webplayer');
          if (web) ctx.cmd('app.launch', { app: id }).catch(() => {});
          else if (id === 'spotify') ctx.browse.openRoot('spotify');       // SPOTIFY: select the source and browse the library
        };
        const row = h('button', { class: 'row' + (nas ? ' d nas' : id === cur ? ' on' : ''), onclick: pick },
          h('span', {}, (id === cur && !nas ? '> ' : '  ') + name), h('small', {}, nas ? 'NAS NOT CONFIGURED' : sub));
        items.push({ el: row, kind: 'press', activate: pick });
        return row;
      }));
    },
  };
}
