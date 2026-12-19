// SRC / YOUTUBE SETTINGS (SRC > YOUTUBE > SETTINGS): default play mode and the resolution cap (the Pi 5 decodes video in software).
import { store } from '../store.js';
import { h } from '../dom.js';
import { subhead } from './dsp.js';
import { segmented } from '../controls.js';
import { t } from '../i18n.js';

const seg = (items, key, label, labelOf) => {
  const el = segmented(key, items, labelOf);
  return el ? h('div', { class: 'row tall pad', 'data-row': key }, h('span', {}, label), el) : null;
};
export function youtubeSettings(ctx, items, title = 'SRC / YOUTUBE SETTINGS') {
  const yt = store.state?.youtube || {};
  const status = h('div', { class: 'row tall pad', 'data-row': 'status' }, h('span', {}, t('STATUS')), h('span', { class: yt.available === false ? '' : 'd' }, yt.available === false ? t('YT-DLP OR MPV MISSING') : t('READY')));
  return h('div', { class: 'scroll' }, subhead(ctx, items, title === 'SRC / YOUTUBE SETTINGS' ? t('SRC / YOUTUBE SETTINGS') : title),
    h('div', { class: 'stack' }, status,
      seg(items, 'youtube.default_mode', t('DEFAULT MODE'), x => t(String(x).toUpperCase())),
      seg(items, 'youtube.max_height', t('MAX RESOLUTION'), x => x + 'P'),
      h('div', { class: 'note' }, t('VIDEO PLAYS FULL SCREEN, ENCODER LONG-PRESS RETURNS HERE (SOUND KEEPS PLAYING) · LOWER RESOLUTIONS DECODE EASIER ON THE PI 5 · APPLIES TO THE NEXT VIDEO'))));
}
