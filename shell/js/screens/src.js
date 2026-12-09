// SRC: source picker.
import { store } from '../store.js';
import { h } from '../dom.js';

const SOURCES = [
  ['nas', 'NAS LIBRARY', 'MPD'], ['spotify', 'SPOTIFY', 'WEB PLAYER'],
  ['bluetooth', 'BLUETOOTH', 'A2DP SINK'], ['youtube', 'YOUTUBE', 'MPV · COLOR VIDEO'],
];
export function createSrc(ctx) {
  return {
    sig: () => store.state?.now.source || '',
    build(items) {
      const cur = store.state?.now.source;
      return h('div', { class: 'src stack' }, SOURCES.map(([id, name, sub]) => {
        const pick = () => {
          ctx.cmd('source.select', { source: id }).catch(() => {});
          if (id === 'spotify' || id === 'youtube') ctx.cmd('app.launch', { app: id }).catch(() => {});
        };
        const row = h('button', { class: 'row' + (id === cur ? ' on' : ''), onclick: pick },
          h('span', {}, (id === cur ? '> ' : '  ') + name), h('small', {}, sub));
        items.push({ el: row, kind: 'press', activate: pick });
        return row;
      }));
    },
  };
}
