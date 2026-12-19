// SYS > OUTPUTS: a list of audio devices (state.devices: status ACTIVE / OFF / NOT CONNECTED + chevron) and a device page with all of that device's
// settings. The logical outputs (MAINS, SUB, HEADPHONES, VU and the extra speaker outputs) are sections of the device they sit on. The fixed outputs sit
// on the primary DAC8x's channels (labelled on the enclosure): their channels are shown, not editable (also refused by settings.set); an extra output (a USB card)
// carries a COPY of MAINS, SUB or HEADPHONES (its SIGNAL). ENABLED on a card creates / removes its extra output. docs/ARCHITECTURE.md "Output model and devices (schema 3)".
// Routes (all under tab 'sys'): 'outputs' (list), 'dev:<device id>' (device page), 'out:+' (add another output on the device in `addDev`).
import { store } from '../store.js';
import { h, clamp, fmtValue } from '../dom.js';
import { focus } from '../focus.js';
import { setValue } from '../controls.js';
import { subhead } from './dsp.js';
import { t, tr, errText } from '../i18n.js';

export const FIXED = ['mains', 'sub', 'headphones', 'vu'];           // list order; vu has `ui: false` (shown, not editable)
export const MAX_EXTRA = 4;
const NAME_RE = /^[a-z][a-z0-9_]{0,15}$/;                           // settings.EXTRA_NAME_RE
const FIXED_NAMES = ['mains', 'vu', 'sub', 'headphones'];
const NEED = { mains: [2, 2], vu: [2, 2], headphones: [2, 2], sub: [1, 2] };      // channels per fixed output (settings.py output2 / output12)
const EXTRA_BLOCK = 2;                                              // only the first 2 channels of a non-primary card are bridged (camilla_gen.EXTRA_BLOCK)
export const SIGNALS = ['mains', 'sub', 'headphones'];              // settings.EXTRA_SOURCES; a missing source means mains
export const sourceOf = o => o?.source || 'mains';
const TRIM = { min: -40, max: 12, step: 0.5 }, DELAY = { min: 0, max: 500 };

// ---- model helpers
export const listedDevices = () => (store.state?.devices || []).filter(d => !/loopback/i.test(d.name || '') && d.kind !== 'loopback');
export const extrasOf = () => store.get('outputs.extra') || {};
export const outputOf = name => (FIXED_NAMES.includes(name) ? store.get('outputs.' + name) : extrasOf()[name]) || null;
export const outputNames = () => [...FIXED, ...Object.keys(extrasOf()).sort()];
export const outputsSummary = () => {
  const n = listedDevices().length, e = Object.keys(extrasOf()).length;
  return `${n === 1 ? t('{n} DEVICE', { n }) : t('{n} DEVICES', { n })} · ${e ? (e === 1 ? t('{n} EXTRA', { n: e }) : t('{n} EXTRAS', { n: e })) : t('NO EXTRAS')}`;
};
const devById = id => (store.state?.devices || []).find(d => d.id === id);
const devName = id => String(devById(id)?.name || id || '?').toUpperCase();
const up = s => String(s).toUpperCase();
const outName = n => (FIXED_NAMES.includes(n) ? t(up(n)) : up(n));      // MAINS / SUB / HEADPHONES / VU are fixed names (translated); an extra output's name is the user's
export const chText = ch => {                                       // zero-based channel list -> "1-2", "3", "1+3"
  const c = [...ch].sort((a, b) => a - b).map(x => x + 1);
  return c.length === 2 && c[1] === c[0] + 1 ? `${c[0]}-${c[1]}` : c.join('+');
};
export const ratesText = rates => {
  const r = [...(rates || [])].sort((a, b) => a - b); if (!r.length) return '';
  const k = x => +(x / 1000).toFixed(1);
  return r.length === 1 ? k(r[0]) + 'K' : `${k(r[0])}-${k(r.at(-1))}K`;
};
const roleText = d => (d.kind === 'hdmi' ? 'HDMI' : d.role === 'primary' ? t('PRIMARY') : d.role === 'extra' ? t('EXTRA') : t('NEW'));
const dbText = v => (v > 0 ? '+' : '') + (Math.round(v * 100) / 100) + ' dB';
const msText = v => (Math.round(v * 100) / 100) + ' ms';

// Which channel lists can an output use on a device, without a channel another output on the same device already has?
// `forName` is the output being edited (its own channels do not clash with themselves; its current value always stays selectable).
function channelOptions(devId, need, forName, keep) {
  const d = devById(devId); if (!d) return keep ? [keep] : [];
  const n = d.role === 'primary' ? d.channels : Math.min(d.channels, EXTRA_BLOCK);
  const used = new Set();
  for (const name of outputNames()) {
    const o = outputOf(name);
    if (o && name !== forName && o.device === devId) o.channels.forEach(c => used.add(c));
  }
  const free = l => l.every(c => c < n && !used.has(c));
  const out = [];
  if (d.role === 'primary') {
    if (need[0] === 1) for (let c = 0; c < n; c++) out.push([c]);
    for (let c = 0; c + 1 < n; c += 2) out.push([c, c + 1]);
  } else {                                                           // a non-primary card: its first two channels
    if (n >= 2) out.push([0, 1]);
    if (need[0] === 1) for (let c = 0; c < n; c++) out.push([c]);
  }
  const ok = out.filter(free);
  if (keep && !ok.some(l => l.join() === keep.join())) ok.unshift(keep);
  return ok;
}
// Devices an output can sit on: fixed outputs the primary (and, as the schema allows, a connected extra card with enough channels); extras the registered non-primary cards.
function deviceOptions(name, need, cur) {
  const isExtra = !FIXED_NAMES.includes(name);
  const out = listedDevices().filter(d => {
    if (d.id === cur) return true;
    if (!d.connected) return false;
    if (isExtra || name === '+') return d.role === 'extra';
    return d.role === 'primary' || d.role === 'extra';
  });
  return out.filter(d => d.id === cur || channelOptions(d.id, need, name, null).length);
}
const needOf = name => NEED[name] || [1, 2];

const slug = n => String(n || '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^[^a-z]+|_+$/g, '').slice(0, 16).replace(/_+$/, '');
export const devStatus = d => (!d.connected ? 'NOT CONNECTED' : d.role === 'primary' || outputNames().some(n => outputOf(n)?.device === d.id) ? 'ACTIVE' : 'OFF');
const devSig = d => [d.id, d.name, d.connected, d.role, d.kind, d.channels, d.rates, d.outputs, d.bridge && [d.bridge.state, d.bridge.reason]];

export function createOutputs(ctx, route) {
  let notice = null, sheet = null, saved = 0, draft = null, addDev = null, listKeep = null, restoreList = false;
  // BACK (button or encoder; main.js asks `parent` only when going back): from a device page the list returns to where it was left
  const parent = sub => {
    if (sub === 'outputs') return null;
    if (sub === 'out:+' && addDev) return 'dev:' + addDev;
    restoreList = true; return 'outputs';
  };
  const api = { sig, build, back, leave, parent, sheetOpen: () => !!sheet };

  // Refusals and errors show inline on the device page (a status line under ENABLED), never as a toast; cleared by the next action or on leaving.
  const say = text => { notice = text; ctx.refresh(); };
  const fail = e => say(errText(e));
  function sig() {
    if (sheet) return 'sheet';                                       // the sheet owns the screen: nothing underneath is rebuilt while it is open
    if (route.sub === 'out:+') return JSON.stringify(['add', addDev, (store.state?.devices || []).map(d => [d.id, d.connected, d.role, d.channels]), outputNames().map(n => [n, outputOf(n)?.device, outputOf(n)?.channels])]);
    // only what the screens show: a push that changes nothing visible (bridge counters, last_seen ...) rebuilds nothing
    return JSON.stringify([route.sub, notice, (store.state?.devices || []).map(devSig), store.get('outputs'), store.state?.output?.label, store.settings.values.outputs ? 1 : 0]);
  }
  function build(items) {
    if (!store.state) return h('div');
    if (route.sub === 'out:+') return addView(items);
    if (route.sub.startsWith('dev:')) return deviceView(items, route.sub.slice(4));
    return listView(items);
  }
  function leave() { notice = null; if (sheet) { sheet.remove(); sheet = null; } draft = null; }
  function back() {
    if (sheet) return close();
    ctx.go('sys', parent(route.sub));
  }

  // ---------------------------------------------------------------- list
  function deviceRow(d, items, scrollOf) {
    const parts = [roleText(d)];
    if (d.channels) parts.push(d.channels + 'CH');
    const outs = outputNames().filter(n => outputOf(n)?.device === d.id);
    if (outs.length) parts.push(outs.map(outName).join(' + '));
    const bad = d.bridge && d.bridge.state === 'error';
    if (bad) parts.push(t('BRIDGE ERROR') + (d.bridge.reason ? ' · ' + up(tr(d.bridge.reason)) : ''));
    const st = devStatus(d), item = { kind: 'press' };      // the status is a chip, not a switch: tapping anywhere on the row opens the device page
    const go = () => { listKeep = { scroll: scrollOf().scrollTop, idx: items.indexOf(item) }; ctx.go('sys', 'dev:' + d.id); };
    const el = h('button', { class: 'dvrow' + (d.connected ? '' : ' missing'), 'data-dev': d.id, onclick: go },
      h('div', { class: 'oinfo' }, h('div', { class: 'nm' }, up(d.name)), h('div', { class: 'sub d' + (bad ? ' bad' : '') }, parts.join(' · '))),
      h('span', { class: 'st chip' + (st === 'ACTIVE' ? ' act' : ''), 'data-st': st }, st === 'ACTIVE' ? '[X] ' + t('ON') : t(st)), h('span', { class: 'chev' }, '>'));
    item.el = el; item.activate = go; items.push(item);
    return el;
  }
  function listView(items) {
    const devs = listedDevices();
    const lat = store.get('outputs.bridge_latency_ms'), latSc = store.schemaFor('outputs.bridge_latency_ms');
    const n = Object.keys(extrasOf()).length, anyOn = devs.some(d => d.role === 'extra' && d.bridge && d.bridge.state === 'running');
    const head = subhead(ctx, items, t('SYS / OUTPUTS'), () => back());
    let view = null;
    const rows = devs.map(d => deviceRow(d, items, () => view));
    const goMode = () => ctx.go('sys', 'output');
    const mode = h('button', { class: 'row pad', 'data-row': 'mode', onclick: goMode }, h('span', { class: 'lbl' }, t('OUTPUT MODE')), h('span', { class: 'd' }, up(tr(store.state.output.label)) + '  >'));
    items.push({ el: mode, kind: 'press', activate: goMode });
    const latency = h('div', { class: 'row pad ro' + (n ? '' : ' d'), 'data-row': 'latency' }, h('span', { class: 'lbl' }, t('MAINS DELAY WHEN EXTRAS ARE ON')),
      h('span', { class: 'd' }, lat == null ? '--' : fmtValue(latSc || { unit: 'ms' }, lat)));
    view = h('div', { class: 'outs scroll' }, head,
      h('div', { class: 'lab' }, t('DEVICES')), h('div', { class: 'stack' }, devs.length ? rows : h('div', { class: 'note' }, t('NO AUDIO DEVICES'))),
      h('div', { class: 'lab' }, t('FOR ALL OUTPUTS')), h('div', { class: 'stack' }, mode, latency),
      h('div', { class: 'note' }, t('TAP A DEVICE FOR ITS SETTINGS · AN EXTRA OUTPUT CARRIES A COPY OF MAINS, SUB OR HEADPHONES AND SHARES ITS EQ AND VOLUME · EXTRAS ADD ABOUT 80 MS OF LATENCY ON EVERY OUTPUT AND TURN ON A BRIDGE FOR EACH CARD') + (anyOn ? ' ' + t('(RUNNING NOW)') : '') + ' · ' + t('TRIM, DELAY AND MUTE ARE PER OUTPUT')));
    if (restoreList && listKeep) {
      const k = listKeep; restoreList = false;
      queueMicrotask(() => { if (view.isConnected) { view.scrollTop = k.scroll; focus.setIndex(k.idx); } });
    }
    return view;
  }

  // ---------------------------------------------------------------- device page
  // One output: write `patch` into it. Fixed outputs: settings.set outputs.<name> (whole object). Extras: outputs.set_extra.
  function write(name, patch) {
    const cur = outputOf(name); if (!cur) return;
    notice = null;
    const next = { ...cur, ...patch };
    if (FIXED_NAMES.includes(name)) return setValue('outputs.' + name, next);
    store.setLocal('outputs.extra.' + name, next);
    ctx.cmd('outputs.set_extra', { name, ...patch }).catch(e => { store.setLocal('outputs.extra.' + name, cur); fail(e); });
  }
  const numRow = (key, label, get, step, fmt) => {
    const row = h('div', { class: 'row', 'data-key': key }, h('span', { class: 'lbl' }, label),
      h('span', { class: 'val' }, h('button', { class: 'arr', 'aria-label': 'decrease', onclick: () => step(-1) }, '<'), h('span', { class: 'v' }, fmt(get())),
        h('button', { class: 'arr', 'aria-label': 'increase', onclick: () => step(1) }, '>')));
    return { row, item: { el: row, kind: 'edit', step } };
  };
  const cycleRow = (key, label, opts, cur, text, set) => {
    const i = Math.max(0, opts.findIndex(o => o.k === cur));
    const step = d => { const n = clamp(i + Math.sign(d), 0, opts.length - 1); if (n !== i) set(opts[n].v); };
    const multi = opts.length > 1;
    const row = h('div', { class: 'row' + (multi ? '' : ' ro'), 'data-key': key }, h('span', { class: 'lbl' }, label),
      h('span', { class: 'val' + (multi ? '' : ' d') }, multi ? h('button', { class: 'arr', 'aria-label': 'previous', onclick: () => step(-1) }, '<') : null,
        h('span', { class: 'v wide' }, text), multi ? h('button', { class: 'arr', 'aria-label': 'next', onclick: () => step(1) }, '>') : null));
    return { row, item: multi ? { el: row, kind: 'edit', step } : null };
  };
  const roRow = (key, label, text, bad) => h('div', { class: 'row ro' + (bad ? ' bad' : ''), 'data-key': key }, h('span', { class: 'lbl' }, label), h('span', { class: 'val d' }, h('span', { class: 'v wide' }, text)));

  // The settings of one output as a section of the device page: SIGNAL + CHANNELS (extras; fixed outputs show their channels), TRIM, DELAY, MUTE.
  function outputSection(items, name, several) {
    const o = outputOf(name), extra = !FIXED_NAMES.includes(name);
    const need = needOf(name), stack = [];
    const push = r => { stack.push(r.row); if (r.item) items.push(r.item); };
    const title = extra ? `${up(name)} · ${t('{src} COPY', { src: t(up(sourceOf(o))) })}` : outName(name);
    if (name === 'vu') return h('div', { class: 'sec', 'data-out': name }, h('div', { class: 'lab' }, title),
      h('div', { class: 'stack' }, roRow('channels', t('CHANNELS'), chText(o.channels) + ' · ' + t('FIXED'))));
    if (extra) {
      push(cycleRow('source', t('SIGNAL'), SIGNALS.map(k => ({ k, v: k })), sourceOf(o), t('{src} COPY', { src: t(up(sourceOf(o))) }), v => write(name, { source: v })));
      const copts = channelOptions(o.device, need, name, o.channels).map(l => ({ k: l.join(), v: l }));
      push(cycleRow('channels', t('CHANNELS'), copts, o.channels.join(), chText(o.channels), v => write(name, { channels: v })));
    } else stack.push(roRow('channels', t('CHANNELS'), chText(o.channels) + ' · ' + t('FIXED')));
    const trimStep = dd => write(name, { trim_db: +clamp(o.trim_db + Math.sign(dd) * TRIM.step, TRIM.min, TRIM.max).toFixed(1) });
    push(numRow('trim_db', t('TRIM'), () => o.trim_db, trimStep, dbText));
    // DELAY: 0.5 ms steps up to 20 ms, 5 ms above
    const delayStep = dd => {
      const v = o.delay_ms, s = dd > 0 ? (v >= 20 ? 5 : 0.5) : (v > 20 ? 5 : 0.5);
      write(name, { delay_ms: +clamp(Math.round((v + Math.sign(dd) * s) / s) * s, DELAY.min, DELAY.max).toFixed(1) });
    };
    push(numRow('delay_ms', t('DELAY'), () => o.delay_ms, delayStep, msText));
    const toggle = () => write(name, { mute: !o.mute });
    const mute = h('button', { class: 'row pad', 'data-key': 'mute', onclick: toggle }, h('span', { class: 'lbl' }, t('MUTE')), h('span', { class: o.mute ? '' : 'd' }, o.mute ? '[X] ' + t('ON') : '[ ] ' + t('OFF')));
    items.push({ el: mute, kind: 'press', activate: toggle }); stack.push(mute);
    if (extra && several) {                                          // a card with two outputs: each can be removed on its own
      const rmv = () => removeSheet([name], up(name));
      const rm = h('button', { class: 'row pad', 'data-act': 'remove', onclick: rmv }, h('span', { class: 'lbl' }, t('REMOVE THIS OUTPUT')), h('span', { class: 'd' }, '>'));
      items.push({ el: rm, kind: 'press', activate: rmv }); stack.push(rm);
    }
    return h('div', { class: 'sec', 'data-out': name }, h('div', { class: 'lab' }, title), h('div', { class: 'stack' }, stack));
  }
  function enable(d) {
    notice = null;
    if (!d.connected) return say(t('CARD NOT CONNECTED'));
    const chs = channelOptions(d.id, [1, 2], '+', null)[0];
    if (!chs) return say(t('NO FREE CHANNEL ON THIS CARD'));
    if (Object.keys(extrasOf()).length >= MAX_EXTRA) return say(t('{n} EXTRA OUTPUTS ALREADY', { n: MAX_EXTRA }));
    const base = slug(d.name) || 'extra'; let name = base, i = 1;
    while (extrasOf()[name] || FIXED_NAMES.includes(name)) name = base.slice(0, 14) + '_' + ++i;
    ctx.cmd('outputs.set_extra', { name, source: 'mains', device: d.id, channels: chs }).catch(fail);
  }
  function deviceView(items, id) {
    const d = devById(id);
    const head = subhead(ctx, items, t('SYS / OUTPUTS') + ' / ' + up(d ? d.name : '?'), () => back());
    if (!d) return h('div', { class: 'outs' }, head, h('div', { class: 'center' }, h('div', {}, t('THIS DEVICE NO LONGER EXISTS'))));
    const names = outputNames().filter(n => outputOf(n)?.device === d.id);
    const extraCard = d.role === 'extra', st = devStatus(d), top = [];
    const info = [d.channels ? d.channels + 'CH' : null, ratesText(d.rates) || null, roleText(d)].filter(Boolean).join(' · ');
    top.push(roRow('status', t('STATUS'), t(st)), roRow('card', t('CARD'), info));
    if (d.bridge) top.push(roRow('bridge', t('BRIDGE'), t(up(d.bridge.state)) + (d.bridge.reason ? ' · ' + up(tr(d.bridge.reason)) : ''), d.bridge.state === 'error'));
    if (extraCard) {                                                 // ENABLED = the card has at least one extra output
      const on = names.length > 0, tog = () => (on ? removeSheet(names, t('TURN OFF {name}', { name: up(d.name) }), true) : enable(d));
      const row = h('button', { class: 'row pad', 'data-key': 'enabled', onclick: tog }, h('span', { class: 'lbl' }, t('ENABLED')), h('span', { class: on ? '' : 'd' }, on ? '[X] ' + t('ON') : '[ ] ' + t('OFF')));
      items.push({ el: row, kind: 'press', activate: tog }); top.push(row);
    }
    const secs = names.map(n => outputSection(items, n, extraCard && names.length > 1));
    let addBtn = null;
    if (extraCard && names.length && d.connected && Object.keys(extrasOf()).length < MAX_EXTRA && channelOptions(d.id, [1, 2], '+', null).length) {
      const add = () => { addDev = d.id; ctx.go('sys', 'out:+'); };
      addBtn = h('button', { class: 'btn big wide', 'data-act': 'add', onclick: add }, t('+ ADD ANOTHER OUTPUT'));
      items.push({ el: addBtn, kind: 'press', activate: add });
    }
    const warn = extraCard && names.length && !d.connected ? t('THE CARD IS NOT CONNECTED · THE OUTPUT IS SKIPPED UNTIL IT IS BACK') : null;
    const note = warn || (d.role === 'primary' ? t('MAINS, SUB, HEADPHONES AND VU SIT ON FIXED CHANNELS · LABELLED ON THE ENCLOSURE · TRIM, DELAY AND MUTE ARE PER OUTPUT')
      : extraCard ? (names.length ? t('EACH OUTPUT CARRIES A COPY OF MAINS, SUB OR HEADPHONES · EQ, VOLUME AND GATING ARE SHARED · TRIM, DELAY AND MUTE ARE PER OUTPUT') : t('TURN IT ON TO USE THIS CARD AS AN EXTRA OUTPUT · A COPY OF MAINS, SUB OR HEADPHONES'))
        : t('THIS DEVICE CANNOT BE USED AS AN OUTPUT'));
    const nt = notice ? h('div', { class: 'note bad', 'data-row': 'notice' }, notice) : null;
    return h('div', { class: 'outs osub scroll', 'data-devpage': d.id }, head, h('div', { class: 'stack' }, top), nt, ...secs, addBtn ? h('div', { class: 'gap' }, addBtn) : null,
      h('div', { class: 'note' + (warn ? ' bad' : ''), 'data-row': 'note' }, note));
  }

  // ---------------------------------------------------------------- sheets
  function mount(box, startIdx, its) {
    saved = focus.index();
    const scrim = h('div', { class: 'scrim', onclick: close });
    sheet = h('div', { class: 'sheetwrap' }, scrim, box);
    document.getElementById('content').append(sheet);
    focus.set(its); focus.setIndex(startIdx); focus.show(); ctx.syncInput?.();
  }
  function close() {
    if (!sheet) return;
    const s = sheet; sheet = null; s.remove();
    ctx.refresh();                                                   // the screen may have changed while it was frozen
    focus.setIndex(saved);
  }
  function removeSheet(names, title, turnOff = false) {
    if (sheet) return;
    const go = async () => {
      try {
        for (const name of names) await ctx.cmd('outputs.remove_extra', { name });
        sheet?.remove(); sheet = null; notice = null; ctx.refresh();
      } catch (e) { close(); fail(e); }
    };
    const cancel = h('button', { class: 'btn big sbtn', 'data-act': 'cancel-remove', onclick: close }, t('CANCEL')), ok = h('button', { class: 'btn big sbtn btok', 'data-act': 'confirm-remove', onclick: go }, t('REMOVE'));
    const box = h('div', { class: 'sheet' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, turnOff ? title + '?' : t('REMOVE {name}?', { name: title }))),
      h('div', { class: 'note smsg' }, names.length > 1 ? t('REMOVES {names} · THE SPEAKERS ON THEM GO SILENT', { names: names.map(outName).join(' ' + t('AND') + ' ') }) : t('THE SPEAKERS ON THIS OUTPUT GO SILENT')), h('div', { class: 'sgrid' }, cancel, ok));
    mount(box, 0, [{ el: cancel, kind: 'press', activate: close }, { el: ok, kind: 'press', activate: go }]);
  }

  // ---------------------------------------------------------------- add another output on a card
  function addView(items) {
    const need = [1, 2], devs = deviceOptions('+', need, null).filter(d => !addDev || d.id === addDev);
    if (!draft) {
      let n = 1; while (extrasOf()['extra' + n] || FIXED_NAMES.includes('extra' + n)) n++;
      draft = { name: 'extra' + n, device: null, channels: null, source: 'mains' };
    }
    if (!devs.some(d => d.id === draft.device)) { draft.device = devs[0]?.id || null; draft.channels = null; }
    const chs = draft.device ? channelOptions(draft.device, need, '+', null) : [];
    if (!chs.some(l => l.join() === (draft.channels || []).join())) draft.channels = chs[0] || null;
    const norm = v => String(v).trim().toLowerCase().replace(/ +/g, '_');
    const input = h('input', { class: 'sfield upper', type: 'text', maxlength: 16, autocomplete: 'off', autocapitalize: 'characters', spellcheck: 'false', 'aria-label': 'output name', value: draft.name });
    const msg = h('div', { class: 'note smsg' }, '');
    const problem = () => {
      const v = norm(input.value);
      if (!v) return t('TYPE A NAME');
      if (!NAME_RE.test(v)) return t('START WITH A LETTER · A-Z 0-9 _ · AT MOST 16');
      if (FIXED_NAMES.includes(v)) return t('THAT NAME IS TAKEN BY A MAIN OUTPUT');
      if (extrasOf()[v]) return t('AN EXTRA OUTPUT WITH THAT NAME EXISTS');
      if (!draft.device) return t('NO FREE USB CARD');
      if (!draft.channels) return t('NO FREE CHANNELS ON THAT CARD');
      return '';
    };
    const refresh = () => {
      draft.name = input.value; const p = problem();
      msg.textContent = p || `${up(norm(input.value))} → ${devName(draft.device)} · ${chText(draft.channels)} · ${t('{src} COPY', { src: t(up(draft.source)) })}`;
      msg.classList.toggle('bad', !!p);
      ok.classList.toggle('dis', !!p);
    };
    const save = async () => {
      const p = problem(); if (p) { msg.textContent = p; msg.classList.add('bad'); return; }
      try {
        const name = norm(input.value);
        await ctx.cmd('outputs.set_extra', { name, source: draft.source, device: draft.device, channels: draft.channels });
        input.blur(); draft = null; ctx.go('sys', addDev ? 'dev:' + addDev : 'outputs');
      } catch (e) { msg.textContent = errText(e, 60); msg.classList.add('bad'); }
    };
    const cancelAdd = () => { input.blur(); draft = null; ctx.go('sys', addDev ? 'dev:' + addDev : 'outputs'); };
    const ok = h('button', { class: 'btn big sbtn btok', 'data-act': 'save-extra', onclick: save }, t('SAVE')), cancel = h('button', { class: 'btn big sbtn', 'data-act': 'cancel-add', onclick: cancelAdd }, t('CANCEL'));
    input.addEventListener('input', refresh);
    input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); input.blur(); save(); } else if (e.key === 'Escape') { e.preventDefault(); input.blur(); } });
    const nameRow = h('div', { class: 'row nrow', 'data-key': 'name' }, h('span', { class: 'lbl' }, t('NAME')), input);
    const sr = cycleRow('source', t('SIGNAL'), SIGNALS.map(k => ({ k, v: k })), draft.source, t('{src} COPY', { src: t(up(draft.source)) }), v => { draft.source = v; ctx.refresh(); });
    const dr = cycleRow('device', t('DEVICE'), devs.map(d => ({ k: d.id, v: d.id })), draft.device, devName(draft.device), id => { draft.device = id; draft.channels = null; ctx.refresh(); });
    const cr = cycleRow('channels', t('CHANNELS'), chs.map(l => ({ k: l.join(), v: l })), (draft.channels || []).join(), draft.channels ? chText(draft.channels) : '--', v => { draft.channels = v; ctx.refresh(); });
    const head = subhead(ctx, items, t('SYS / OUTPUTS / ADD OUTPUT'), cancelAdd);
    items.push({ el: nameRow, kind: 'press', activate: () => { input.focus(); input.select(); } });
    if (sr.item) items.push(sr.item);
    if (dr.item) items.push(dr.item);
    if (cr.item) items.push(cr.item);
    items.push({ el: cancel, kind: 'press', activate: cancelAdd }, { el: ok, kind: 'press', activate: save });
    const view = h('div', { class: 'outs osub scroll' }, head, h('div', { class: 'stack' }, nameRow, sr.row, dr.row, cr.row), msg,
      h('div', { class: 'sgrid' }, cancel, ok),
      h('div', { class: 'note' }, t('AN EXTRA OUTPUT CARRIES A COPY OF MAINS, SUB OR HEADPHONES · SHARED EQ AND VOLUME · THEY ADD ABOUT 80 MS OF LATENCY AND TURN ON A BRIDGE FOR THE CARD · TRIM, DELAY AND MUTE COME AFTER SAVING')));
    refresh();
    setTimeout(() => { if (input.isConnected && !input.value.trim()) input.focus(); }, 60);
    return view;
  }
  return api;
}
