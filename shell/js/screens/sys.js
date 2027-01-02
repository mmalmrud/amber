// SYS: list menu and its sub-screens.
import { idleGroup } from './idle.js';
import { store } from '../store.js';
import { h } from '../dom.js';
import { settingRow, segmented } from '../controls.js';
import { fmtValue } from '../dom.js';
import { subhead } from './dsp.js';
import { createOutputs, outputsSummary } from './outputs.js';
import { createUpdate, isUpdate, osOf } from './update.js';
import { createSystem, isSystem } from './system.js';
import { createNetwork, networkSummary } from './network.js';
import { createApply, isApply } from './apply.js';
import { createRoom, isRoom, roomSummary } from './roomcorr.js';
import { t, tr } from '../i18n.js';

const DISPLAY_KEYS = ['display.language', 'display.brightness', 'display.glow', 'display.scanlines', 'display.high_contrast', 'display.motion', 'display.cover_style', 'display.encoder_nav'];
const col = (title, rows) => h('div', {}, h('div', { class: 'lab' }, title), h('div', { class: 'stack' }, rows));

// The menu rows show their current value (F35); POWER DOWN and REBOOT live on the SYSTEM INFO page.
function valueOf(key) { const sc = store.schemaFor(key); return sc ? fmtValue(sc, store.get(key)) : ''; }
function audioSummary() {
  const sr = store.get('audio.sample_rate'), bits = store.get('audio.output_bits');
  return [sr ? fmtValue(store.schemaFor('audio.sample_rate') || { unit: 'Hz' }, sr) : '', bits ? bits + ' ' + t('BIT') : ''].filter(Boolean).join(' · ') || t('FORMAT · LIMITS');
}
function menu(ctx, items) {
  const s = store.state;
  const entries = [
    [t('AUDIO SETTINGS'), audioSummary(), 'audio'], [t('OUTPUTS'), outputsSummary(), 'outputs'],            // by frequency of use; OUTPUT MODE lives under OUTPUTS only
    [t('DISPLAY & IDLE'), t('LANGUAGE') + ' · ' + valueOf('display.language'), 'display'], [t('NETWORK'), networkSummary(), 'network'],
    [t('UPDATE'), updateSummary(s.update), 'update'], [t('ROOM CORRECTION'), roomSummary(s), 'room'], [t('SYSTEM INFO'), t('CPU · RAM · STORAGE'), 'system'],
  ];
  const rows = entries.map(([name, sub, to]) => {
    const go = () => ctx.go('sys', to);
    const r = h('button', { class: 'row menu pad', onclick: go }, h('span', {}, '> ' + name), h('span', { class: 'd' }, sub));
    items.push({ el: r, kind: 'press', activate: go }); return r;
  });
  return h('div', { class: 'scroll sysmenu' }, h('div', { class: 'stack' }, rows));
}
function updateSummary(u) {
  const o = osOf(u), v = u?.current ? String(u.current).toUpperCase() : '';
  const st = u?.status === 'available' ? t('UPDATE AVAILABLE') : u?.status === 'checking' || o.status === 'checking' ? t('CHECKING')
    : u?.status === 'applying' || o.status === 'applying' ? t('INSTALLING') : u?.status === 'failed' || o.status === 'failed' ? t('FAILED')
    : o.reboot_required ? t('REBOOT NEEDED') : o.total ? t('{n} OS UPDATES WAITING', { n: o.total }) : u?.status === 'up_to_date' || u?.last_checked || o.checked_at ? t('UP TO DATE') : t('NOT CHECKED YET');
  return [v, st].filter(Boolean).join(' · ');
}
function output(ctx, items) {
  const head = subhead(ctx, items, [t('OUTPUTS'), t('OUTPUT MODE')]);          // built first: BACK is the first item of the ring
  const s = store.state, mapRow = (a, b) => h('div', { class: 'row ro' }, h('span', {}, a), h('span', { class: 'd' }, b));
  const mode = store.schemaFor('output.mode')
    ? segmented('output.mode', items)
    : h('div', { class: 'row ro' }, h('span', {}, t('MODE')), h('span', { class: 'd' }, tr(s.output.label)));
  const rest = store.keys(/^output\./).filter(k => k !== 'output.mode').map(k => settingRow(k, items));
  return h('div', {}, head,
    h('div', { class: 'cols' },
      h('div', {}, h('div', { class: 'lab' }, t('SUB')), mode, h('div', { class: 'stack', style: 'margin-top:12px' }, rest)),
      col(t('CHANNEL MAP'), [mapRow(t('1-2 MAINS'), t('FULL RANGE L/R')), mapRow(t('3-4 VU METERS'), t('METER FEED')), mapRow(t('5-6 SUB'), t('SUB OUT')), mapRow(t('7-8 PHONES'), t('FIXED'))])),
    h('div', { class: 'row ro', style: 'margin-top:12px' }, h('span', {}, t('HEADPHONES: {state}', { state: s.output.headphones ? t('PLUGGED') : t('UNPLUGGED') })), h('span', { class: 'd' }, t('PLUG IN MUTES OTHER OUTPUTS'))));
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
  return oneCol(ctx, items, t('AUDIO SETTINGS'), [[t('FORMAT & LIMITS'), fmt], [t('LEVELS & METERS'), keys.filter(k => !fmt.includes(k))]], t('SETTINGS WITH > OPEN A PAGE: CHOOSE, THEN APPLY · APPLYING CAUSES A BRIEF DROPOUT'));
}
function display(ctx, items) {
  const dk = DISPLAY_KEYS.filter(k => store.schemaFor(k) && store.schemaFor(k).ui !== false);
  const first = oneCol(ctx, items, t('DISPLAY & IDLE'), [[t('DISPLAY'), dk]], null);          // impl-pages: the idle group is its own ordered block (idle.js)
  first.append(idleGroup(items), h('div', { class: 'note' }, t('CHANGES APPLY LIVE · ANY TOUCH OR ENCODER TURN WAKES THE SCREEN')));
  return first;
}
const isOut = sub => sub === 'outputs' || (sub || '').startsWith('out:') || (sub || '').startsWith('dev:');
export function createSys(ctx, route) {
  const outs = createOutputs(ctx, route), upd = createUpdate(ctx, route), net = createNetwork(ctx, route), room = createRoom(ctx, route), sysp = createSystem(ctx, route), apl = createApply(ctx);
  const isNet = () => route.sub === 'network';
  return {
    sig: () => store.state ? (isApply(route.sub) ? apl.sig() : isNet() ? net.sig() : isRoom(route.sub) ? room.sig() : isSystem(route.sub) ? sysp.sig() : isOut(route.sub) ? outs.sig() : isUpdate(route.sub) ? upd.sig() : JSON.stringify([route.sub, store.state.output, store.settings.values, Object.keys(store.settings.schema).length, route.sub ? 0 : [outputsSummary(), store.state.update, networkSummary()]])) : '',
    keepScroll: () => isOut(route.sub) || route.sub === 'audio' || route.sub === 'display',      // plain list pages: a push keeps the scroll (wizards and scans start at the top)
    sheetOpen: () => outs.sheetOpen() || net.sheetOpen(), back: () => (net.sheetOpen() ? net.back() : outs.back()), leave: () => { apl.leave(); outs.leave(); net.leave(); room.leave(); sysp.leave(); },
    navSticky: () => isRoom(route.sub),                            // the room-correction wizard keeps NAV (the knob) until it ends
    onLong: () => isRoom(route.sub) && room.onLong(),            // encoder long-press: the wizard asks before it cancels a run
    parent: sub => (isApply(sub) ? apl.parent() : sub === 'system:reboot' || sub === 'poweroff' ? 'system' : isRoom(sub) ? room.parent(sub) : sub === 'output' ? 'outputs' : isOut(sub) ? outs.parent(sub) : sub?.startsWith('update:') ? 'update' : null),          // BACK from OUTPUTS sub-screens goes one level up
    build(items) {
      if (!store.state) return h('div');
      if (isApply(route.sub)) return apl.build(items);
      if (isOut(route.sub)) return outs.build(items);
      if (isUpdate(route.sub)) return upd.build(items);
      if (isSystem(route.sub)) return sysp.build(items);
      if (isNet()) return net.build(items);
      if (isRoom(route.sub)) return room.build(items);
      switch (route.sub) {
        case 'output': return output(ctx, items);
        case 'audio': return audio(ctx, items);
        case 'display': return display(ctx, items);
        default: return menu(ctx, items);
      }
    },
  };
}
