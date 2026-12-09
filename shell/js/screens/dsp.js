// DSP tab: preset, bypass, tone, EQ bands, headroom/clip; crossover/sub sub-screen; headphones screen.
import { store } from '../store.js';
import { h, pct, blocks, labelFor, fmtDb } from '../dom.js';
import { settingRow, segmented, bandSlider, setValue } from '../controls.js';

const hz = f => (f >= 1000 ? +(f / 1000).toFixed(1) + 'K' : String(f));
export function subhead(ctx, items, title, back) {
  const btn = h('button', { class: 'btn', onclick: back || ctx.back }, '< BACK');
  items.push({ el: btn, kind: 'press', activate: back || ctx.back });
  return h('div', { class: 'subhead' }, btn, h('span', { class: 'title' }, title));
}

// Five parametric bands: dsp.bands = [{freq, gain_db, q}, ...]; the slider edits gain_db only.
function eqBands(items, ui) {
  const arr = store.get('dsp.bands') || [];
  if (!arr.length) return null;
  const bands = arr.map((b, i) => ({
    label: hz(b.freq), min: -12, max: 12, step: 0.5,
    get: () => store.get('dsp.bands')?.[i]?.gain_db ?? 0,
    set: v => setValue('dsp.bands', (store.get('dsp.bands') || []).map((x, j) => (j === i ? { ...x, gain_db: v } : x))),
  }));
  return h('div', { class: 'eq' }, bands.map(b => bandSlider({ ...b, items, ui })));
}

// Presets come from the dsp.presets definitions; 'custom' is shown when the bands were edited by hand.
function presetRow(ctx, items) {
  const cur = store.state.dsp.preset, list = Object.keys(store.get('dsp.presets') || {});
  const go = d => { const i = list.indexOf(store.state.dsp.preset); ctx.cmd('dsp.preset', { name: list[(i + d + list.length) % list.length] }).catch(() => {}); };
  const row = h('div', { class: 'row', style: 'padding:0' },
    h('button', { class: 'arr', style: 'border-right:2px solid var(--b)', onclick: () => go(-1) }, '<'),
    h('span', {}, 'PRESET: ' + String(cur).toUpperCase()),
    h('button', { class: 'arr', style: 'border-left:2px solid var(--b)', onclick: () => go(1) }, '>'));
  items.push({ el: row, kind: 'edit', step: go });
  return row;
}

function mainView(ctx, items, ui) {
  const s = store.state, d = s.dsp;
  const bypass = () => ctx.cmd('dsp.bypass', { on: !store.state.dsp.bypass }).catch(() => {});
  const bBtn = h('button', { class: 'btn' + (d.bypass ? '' : ' on'), onclick: bypass }, d.bypass ? 'DSP BYPASS' : 'DSP ON');
  const top = h('div', { class: 'top' }, presetRow(ctx, items), bBtn);
  items.push({ el: bBtn, kind: 'press', activate: bypass });
  const eq = eqBands(items, ui);
  const tone = ['dsp.bass_db', 'dsp.treble_db', 'dsp.balance_db'].filter(k => store.schemaFor(k));
  const right = h('div', { class: 'right stack' }, tone.map(k => settingRow(k, items)));
  right.append(h('div', { class: 'row' }, h('span', {}, 'HEADROOM'), h('span', { class: 'd', style: 'padding-right:16px' }, (d.headroom_db ?? 0).toFixed(1) + ' dB')));
  if (s.output.mode !== 'sub_off') {
    const open = () => ctx.go('dsp', 'crossover');
    const r = h('button', { class: 'row pad', onclick: open }, h('span', {}, 'CROSSOVER / SUB'), h('span', {}, '>'));
    items.push({ el: r, kind: 'press', activate: open }); right.append(r);
  }
  const status = d.state && d.state !== 'running' ? 'DSP: ' + String(d.state).toUpperCase() : 'BYPASS IS LEVEL-MATCHED';
  return h('div', { class: 'dsp' }, top, h('div', { class: 'body' }, eq, right),
    h('div', { class: 'note' }, status + ' · CLIP: ', d.clipped ? h('span', { class: 'on', style: 'padding:0 6px' }, 'CLIPPING') : 'OK'));
}

function crossoverView(ctx, items) {
  const keys = store.keys(/(^|\.)(sub|crossover)(\.|_)/);
  const mgmt = keys.filter(k => /management|mains/.test(k)), rest = keys.filter(k => !mgmt.includes(k));
  const label = x => String(x).replace(/highpassed/i, 'high-passed').replace(/_/g, ' ').toUpperCase();
  const m = store.state.output.mode;
  return h('div', {}, subhead(ctx, items, 'DSP / ' + store.state.output.label),
    h('div', { class: 'cols' },
      h('div', {}, h('div', { class: 'lab' }, 'SUB'), h('div', { class: 'stack' }, rest.map(k => settingRow(k, items)))),
      mgmt.length ? h('div', {}, h('div', { class: 'lab' }, 'BASS MANAGEMENT'), h('div', { class: 'stack' }, mgmt.map(k => segmented(k, items, label)))) : null),
    m === 'sub_off' ? h('div', { class: 'note' }, 'SUB OUTPUT IS OFF') : null);
}

function headphonesView(ctx, items) {
  const v = store.state.volume, p = pct(v.db, v.min_db, v.max_db);
  const step = d => ctx.cmd('volume.step', { steps: Math.sign(d) }).catch(() => {});
  const volRow = h('div', { class: 'row' }, h('span', { class: 'lbl' }, 'HEADPHONE VOLUME'),
    h('span', { class: 'val' }, h('button', { class: 'arr', onclick: () => step(-1) }, '-'),
      h('span', { class: 'v', style: 'min-width:240px' }, v.muted ? 'MUTE' : blocks(p, 12) + ' ' + fmtDb(v.db)),
      h('button', { class: 'arr', onclick: () => step(1) }, '+')));
  items.push({ el: volRow, kind: 'edit', step });
  const keys = store.keys(/^headphones?\./);
  const out = [volRow];
  keys.forEach(k => {
    const sc = store.schemaFor(k);
    if (sc.type === 'enum' && sc.values.length <= 4) { out.push(h('div', { class: 'lab', style: 'margin:6px 0 0' }, labelFor(k, sc)), segmented(k, items)); }
    else out.push(settingRow(k, items));
  });
  out.push(h('div', { class: 'note' }, 'SPEAKER OUTPUTS ARE MUTED WHILE HEADPHONES ARE PLUGGED IN'));
  return h('div', { class: 'stack', style: 'gap:8px' }, out);
}

export function createDsp(ctx, route, ui) {
  return {
    sig() {
      const s = store.state; if (!s) return '';
      return JSON.stringify([route.sub, s.dsp, s.output, s.output.headphones ? s.volume : 0, store.settings.values, Object.keys(store.settings.schema).length]);
    },
    build(items) {
      if (!store.state) return h('div');
      if (store.state.output.headphones && !route.sub) return h('div', { class: 'scroll' }, headphonesView(ctx, items));
      if (route.sub === 'crossover') return crossoverView(ctx, items);
      return mainView(ctx, items, ui);
    },
  };
}
