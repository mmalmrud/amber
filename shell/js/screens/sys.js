// SYS: list menu and its sub-screens.
import { store } from '../store.js';
import { h } from '../dom.js';
import { settingRow, segmented } from '../controls.js';
import { subhead } from './dsp.js';
import { createOutputs, outputsSummary } from './outputs.js';
import { createUpdate, isUpdate } from './update.js';
import { createNetwork, networkSummary } from './network.js';
import { createRoom, isRoom, roomSummary } from './roomcorr.js';

const DISPLAY_KEYS = ['display.brightness', 'display.glow', 'display.scanlines', 'display.motion'];
const col = (title, rows) => h('div', {}, h('div', { class: 'lab' }, title), h('div', { class: 'stack' }, rows));

function menu(ctx, items) {
  const s = store.state;
  const entries = [
    ['ROOM CORRECTION', roomSummary(s), 'room'], ['OUTPUT MODE', s.output.label, 'output'], ['OUTPUTS', outputsSummary(), 'outputs'], ['AUDIO SETTINGS', 'FORMAT · LIMITS', 'audio'],
    ['DISPLAY & IDLE', 'GLOW · TIMERS', 'display'], ['NETWORK', networkSummary(), 'network'],
    ['UPDATE', updateSummary(s.update), 'update'],
    ['POWER DOWN', '', 'poweroff'],
  ];
  const rows = entries.map(([name, sub, to]) => {
    const go = () => ctx.go('sys', to);
    const r = h('button', { class: 'row tall pad', onclick: go }, h('span', {}, '> ' + name), h('span', { class: 'd' }, sub));
    items.push({ el: r, kind: 'press', activate: go }); return r;
  });
  return h('div', { class: 'stack scroll sysmenu' }, rows);
}
function updateSummary(u) {
  return { available: 'AVAILABLE', checking: 'CHECKING', applying: 'INSTALLING', failed: 'FAILED', up_to_date: 'UP TO DATE' }[u?.status] || 'VERSION · AUTO';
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

const isOut = sub => sub === 'outputs' || (sub || '').startsWith('out:') || (sub || '').startsWith('dev:');
export function createSys(ctx, route) {
  const outs = createOutputs(ctx, route), upd = createUpdate(ctx, route), net = createNetwork(ctx, route), room = createRoom(ctx, route);
  const isNet = () => route.sub === 'network';
  return {
    sig: () => store.state ? (isNet() ? net.sig() : isRoom(route.sub) ? room.sig() : isOut(route.sub) ? outs.sig() : isUpdate(route.sub) ? upd.sig() : JSON.stringify([route.sub, store.state.output, store.settings.values, Object.keys(store.settings.schema).length, route.sub ? 0 : [outputsSummary(), store.state.update?.status, networkSummary()]])) : '',
    keepScroll: () => isOut(route.sub) || route.sub === 'audio' || route.sub === 'display',      // plain list pages: a push keeps the scroll (wizards and scans start at the top)
    sheetOpen: () => outs.sheetOpen() || net.sheetOpen(), back: () => (net.sheetOpen() ? net.back() : outs.back()), leave: () => { outs.leave(); net.leave(); room.leave(); },
    onLong: () => isRoom(route.sub) && room.onLong(),            // encoder long-press: the wizard asks before it cancels a run
    parent: sub => (isRoom(sub) ? room.parent(sub) : isOut(sub) ? outs.parent(sub) : sub?.startsWith('update:') ? 'update' : null),          // BACK from OUTPUTS sub-screens goes one level up
    build(items) {
      if (!store.state) return h('div');
      if (isOut(route.sub)) return outs.build(items);
      if (isUpdate(route.sub)) return upd.build(items);
      if (isNet()) return net.build(items);
      if (isRoom(route.sub)) return room.build(items);
      switch (route.sub) {
        case 'output': return output(ctx, items);
        case 'audio': return audio(ctx, items);
        case 'display': return display(ctx, items);
        case 'poweroff': return poweroff(ctx, items);
        default: return menu(ctx, items);
      }
    },
  };
}
