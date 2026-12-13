// SYS: list menu and its sub-screens.
import { store } from '../store.js';
import { h } from '../dom.js';
import { settingRow, segmented } from '../controls.js';
import { fmtValue } from '../dom.js';
import { subhead } from './dsp.js';
import { createOutputs, outputsSummary } from './outputs.js';
import { createUpdate, isUpdate } from './update.js';
import { createNetwork, networkSummary } from './network.js';
import { createRoom, isRoom, roomSummary } from './roomcorr.js';
import { t, tr } from '../i18n.js';

const DISPLAY_KEYS = ['display.language', 'display.brightness', 'display.glow', 'display.scanlines', 'display.high_contrast', 'display.motion', 'display.cover_style'];
const col = (title, rows) => h('div', {}, h('div', { class: 'lab' }, title), h('div', { class: 'stack' }, rows));

// The menu rows show their current value (F35); POWER DOWN is a small outlined button top right, last in the encoder ring (it still confirms).
function valueOf(key) { const sc = store.schemaFor(key); return sc ? fmtValue(sc, store.get(key)) : ''; }
function audioSummary() {
  const sr = store.get('audio.sample_rate'), bits = store.get('audio.output_bits');
  return [sr ? (sr / 1000) + ' KHZ' : '', bits ? bits + ' ' + t('BIT') : ''].filter(Boolean).join(' · ') || t('FORMAT · LIMITS');
}
function menu(ctx, items) {
  const s = store.state;
  const entries = [
    [t('ROOM CORRECTION'), roomSummary(s), 'room'], [t('OUTPUT MODE'), tr(s.output.label), 'output'], [t('OUTPUTS'), outputsSummary(), 'outputs'], [t('AUDIO SETTINGS'), audioSummary(), 'audio'],
    [t('DISPLAY & IDLE'), t('LANGUAGE') + ' · ' + valueOf('display.language'), 'display'], [t('NETWORK'), networkSummary(), 'network'],
    [t('UPDATE'), updateSummary(s.update), 'update'],
  ];
  const rows = entries.map(([name, sub, to]) => {
    const go = () => ctx.go('sys', to);
    const r = h('button', { class: 'row menu pad', onclick: go }, h('span', {}, '> ' + name), h('span', { class: 'd' }, sub));
    items.push({ el: r, kind: 'press', activate: go }); return r;
  });
  const off = () => ctx.go('sys', 'poweroff');
  const pwr = h('button', { class: 'btn pwr', 'data-act': 'poweroff', onclick: off }, t('POWER DOWN'));
  items.push({ el: pwr, kind: 'press', activate: off });
  return h('div', { class: 'scroll sysmenu' }, h('div', { class: 'sysbar' }, pwr), h('div', { class: 'stack' }, rows));
}
function updateSummary(u) {
  return { available: t('AVAILABLE'), checking: t('CHECKING'), applying: t('INSTALLING'), failed: t('FAILED'), up_to_date: t('UP TO DATE') }[u?.status] || t('VERSION · AUTO');
}
function output(ctx, items) {
  const head = subhead(ctx, items, t('SYS / OUTPUT MODE'));          // built first: BACK is the first item of the ring
  const s = store.state, mapRow = (a, b) => h('div', { class: 'row' }, h('span', {}, a), h('span', { class: 'd', style: 'padding-right:16px' }, b));
  const mode = store.schemaFor('output.mode')
    ? segmented('output.mode', items)
    : h('div', { class: 'row' }, h('span', {}, t('MODE')), h('span', { class: 'd', style: 'padding-right:16px' }, tr(s.output.label)));
  const rest = store.keys(/^output\./).filter(k => k !== 'output.mode').map(k => settingRow(k, items));
  return h('div', {}, head,
    h('div', { class: 'cols' },
      h('div', {}, h('div', { class: 'lab' }, t('SUB')), mode, h('div', { class: 'stack', style: 'margin-top:12px' }, rest)),
      col(t('CHANNEL MAP'), [mapRow(t('1-2 MAINS'), t('FULL RANGE L/R')), mapRow(t('3-4 VU METERS'), t('METER FEED')), mapRow(t('5-6 SUB'), t('SUB OUT')), mapRow(t('7-8 PHONES'), t('FIXED'))])),
    h('div', { class: 'row', style: 'margin-top:12px' }, h('span', {}, t('HEADPHONES: {state}', { state: s.output.headphones ? t('PLUGGED') : t('UNPLUGGED') })), h('span', { class: 'd', style: 'padding-right:16px' }, t('PLUG IN MUTES OTHER OUTPUTS'))));
}
// One column of rows (56-64 px) with short labels; the schema's `note` sits under a row. A second group gets its own heading.
function oneCol(ctx, items, title, groups, note) {
  const rows = ks => ks.map(k => settingRow(k, items, { wide: true }));
  return h('div', { class: 'scroll' }, subhead(ctx, items, title),
    groups.filter(g => g[1].length).map(g => h('div', { class: 'grp' }, h('div', { class: 'lab' }, g[0]), h('div', { class: 'stack' }, rows(g[1])))),
    note ? h('div', { class: 'note' }, note) : null);
}
function audio(ctx, items) {
  const keys = store.keys(/^(audio|vu)\./), fmt = keys.filter(k => /sample_rate|resampler|dither|bits|limiter/.test(k));
  return oneCol(ctx, items, t('SYS / AUDIO SETTINGS'), [[t('FORMAT & LIMITS'), fmt], [t('LEVELS & METERS'), keys.filter(k => !fmt.includes(k))]], t('SAMPLE RATE ALSO NEEDS ./INSTALL.SH TO MATCH PIPEWIRE · BRIEF DROPOUT ON CHANGE'));
}
function display(ctx, items) {
  const dk = DISPLAY_KEYS.filter(k => store.schemaFor(k) && store.schemaFor(k).ui !== false);
  const idle = [...store.keys(/^(display|standby)\./)].filter(k => !DISPLAY_KEYS.includes(k));
  return oneCol(ctx, items, t('SYS / DISPLAY & IDLE'), [[t('DISPLAY'), dk], [t('IDLE & STANDBY'), idle]], t('CHANGES APPLY LIVE · ANY TOUCH OR ENCODER TURN WAKES THE SCREEN'));
}
function poweroff(ctx, items) {
  const cancel = () => ctx.go('sys'), ok = () => { ctx.cmd('system.poweroff', { confirm: true }).catch(e => ctx.fail?.(e)); ctx.go('sys'); };
  const b1 = h('button', { class: 'btn big', onclick: cancel }, t('CANCEL')), b2 = h('button', { class: 'btn big on', onclick: ok }, t('POWER OFF'));
  items.push({ el: b1, kind: 'press', activate: cancel }, { el: b2, kind: 'press', activate: ok });
  return h('div', { class: 'confirm' }, h('div', { class: 'box' }, h('div', {}, t('POWER DOWN?')), h('div', { class: 'd', style: 'font-size:var(--fs-m)' }, t('AUDIO STOPS AND THE STREAMER SHUTS DOWN')), h('div', { class: 'seg' }, b1, b2)));
}

const isOut = sub => sub === 'outputs' || (sub || '').startsWith('out:') || (sub || '').startsWith('dev:');
export function createSys(ctx, route) {
  const outs = createOutputs(ctx, route), upd = createUpdate(ctx, route), net = createNetwork(ctx, route), room = createRoom(ctx, route);
  const isNet = () => route.sub === 'network';
  return {
    sig: () => store.state ? (isNet() ? net.sig() : isRoom(route.sub) ? room.sig() : isOut(route.sub) ? outs.sig() : isUpdate(route.sub) ? upd.sig() : JSON.stringify([route.sub, store.state.output, store.settings.values, Object.keys(store.settings.schema).length, route.sub ? 0 : [outputsSummary(), store.state.update?.status, networkSummary()]])) : '',
    keepScroll: () => isOut(route.sub) || route.sub === 'audio' || route.sub === 'display',      // plain list pages: a push keeps the scroll (wizards and scans start at the top)
    sheetOpen: () => outs.sheetOpen() || net.sheetOpen(), back: () => (net.sheetOpen() ? net.back() : outs.back()), leave: () => { outs.leave(); net.leave(); room.leave(); },
    navSticky: () => isRoom(route.sub),                            // the room-correction wizard keeps NAV (the knob) until it ends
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
