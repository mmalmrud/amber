// SYS > OUTPUTS: the audio devices (state.devices), the logical outputs (MAINS, SUB, HEADPHONES, VU and the extra speaker outputs), an
// output editor and the add-extra flow. The fixed outputs sit on the primary DAC8x's channels (labelled on the enclosure): their device and channels are
// shown, not editable (also refused by settings.set); an extra output (a USB card) carries a COPY of MAINS, SUB or HEADPHONES (its SIGNAL). docs/ARCHITECTURE.md "Output model and devices (schema 3)".
// Routes (all under tab 'sys'): 'outputs' (list), 'out:<name>' (editor), 'out:+' (add an extra output).
// Fixed outputs are edited through settings.set outputs.<name> (the whole object); extras through outputs.set_extra / outputs.remove_extra.
import { store } from '../store.js';
import { h, clamp, fmtValue } from '../dom.js';
import { focus } from '../focus.js';
import { setValue } from '../controls.js';
import { subhead } from './dsp.js';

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
  return `${n} DEVICE${n === 1 ? '' : 'S'} · ${e ? e + ' EXTRA' + (e === 1 ? '' : 'S') : 'NO EXTRAS'}`;
};
const devById = id => (store.state?.devices || []).find(d => d.id === id);
const devName = id => String(devById(id)?.name || id || '?').toUpperCase();
const up = s => String(s).toUpperCase();
export const chText = ch => {                                       // zero-based channel list -> "1-2", "3", "1+3"
  const c = [...ch].sort((a, b) => a - b).map(x => x + 1);
  return c.length === 2 && c[1] === c[0] + 1 ? `${c[0]}-${c[1]}` : c.join('+');
};
export const ratesText = rates => {
  const r = [...(rates || [])].sort((a, b) => a - b); if (!r.length) return '';
  const k = x => +(x / 1000).toFixed(1);
  return r.length === 1 ? k(r[0]) + 'K' : `${k(r[0])}-${k(r.at(-1))}K`;
};
const roleText = d => (d.kind === 'hdmi' ? 'HDMI' : d.role === 'primary' ? 'PRIMARY' : d.role === 'extra' ? 'EXTRA' : 'NEW');
const dbText = v => (v > 0 ? '+' : '') + (Math.round(v * 100) / 100) + ' dB';
const msText = v => (Math.round(v * 100) / 100) + ' ms';
const fail = ctx => e => ctx.toast('ERR ' + String(e.message || e).toUpperCase().slice(0, 50));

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

export function createOutputs(ctx, route) {
  let sheet = null, saved = 0, draft = null;
  const parent = sub => (sub === 'outputs' ? null : 'outputs');
  const api = { sig, build, back, leave, parent, sheetOpen: () => !!sheet };

  function sig() {
    if (sheet) return 'sheet';                                       // the sheet owns the screen: nothing underneath is rebuilt while it is open
    if (route.sub === 'out:+') return JSON.stringify(['add', (store.state?.devices || []).map(d => [d.id, d.connected, d.role, d.channels]), outputNames().map(n => [n, outputOf(n)?.device, outputOf(n)?.channels])]);
    return JSON.stringify([route.sub, store.state?.devices, store.get('outputs'), store.settings.values.outputs ? 1 : 0]);
  }
  function build(items) {
    if (!store.state) return h('div');
    if (route.sub === 'out:+') return addView(items);
    if (route.sub.startsWith('out:')) return editView(items, route.sub.slice(4));
    return listView(items);
  }
  function leave() { if (sheet) { sheet.remove(); sheet = null; } draft = null; }
  function back() { if (sheet) close(); else ctx.go('sys', parent(route.sub)); }

  // ---------------------------------------------------------------- list
  function deviceRow(d) {
    const parts = [];
    if (d.channels) parts.push(d.channels + 'CH');
    const rt = ratesText(d.rates); if (rt) parts.push(rt);
    if (d.bridge) parts.push('BRIDGE ' + up(d.bridge.state) + (d.bridge.reason ? ' · ' + up(d.bridge.reason) : ''));
    const bad = d.bridge && d.bridge.state === 'error';
    return h('div', { class: 'odev' + (d.connected ? '' : ' missing'), 'data-dev': d.id },
      h('div', { class: 'l1' }, h('span', { class: 'nm' }, (d.connected ? '● ' : '○ ') + up(d.name)), h('span', { class: 'tag' }, d.connected ? roleText(d) : 'MISSING · ' + roleText(d))),
      h('div', { class: 'l2 d' + (bad ? ' bad' : '') }, parts.join(' · ')));
  }
  function outputRow(name, items) {
    const o = outputOf(name), extra = !FIXED_NAMES.includes(name), ro = name === 'vu';
    const dev = devById(o.device), gone = !dev || !dev.connected;
    const go = () => ctx.go('sys', 'out:' + name);
    const bdg = [];
    if (o.trim_db) bdg.push(h('span', { class: 'bdg', 'data-b': 'trim' }, dbText(o.trim_db)));
    if (o.delay_ms) bdg.push(h('span', { class: 'bdg', 'data-b': 'delay' }, msText(o.delay_ms)));
    if (o.mute) bdg.push(h('span', { class: 'bdg on', 'data-b': 'mute' }, 'MUTE'));
    const info = h('div', { class: 'oinfo', onclick: ro ? null : go },
      h('div', { class: 'nm' }, up(name)), h('div', { class: 'sub d' }, (extra ? [devName(o.device), up(sourceOf(o)) + ' COPY', ...(chText(o.channels) === '1-2' ? [] : [chText(o.channels)])]
        : [devName(o.device), chText(o.channels)]).join(' · ') + (gone ? ' · MISSING' : '')));
    const box = h('div', { class: 'orow' + (extra ? ' extra' : '') + (gone ? ' missing' : ''), 'data-out': name }, info, h('div', { class: 'bdgs' }, bdg));
    if (ro) box.append(h('span', { class: 'fixed d' }, 'FIXED'));
    else {
      const eb = h('button', { class: 'edit', onclick: go, 'aria-label': up(name) + ' OUTPUT' }, 'EDIT');
      items.push({ el: eb, kind: 'press', activate: go });
      box.append(eb);
    }
    return box;
  }
  function listView(items) {
    const devs = listedDevices(), names = outputNames();
    const lat = store.get('outputs.bridge_latency_ms'), latSc = store.schemaFor('outputs.bridge_latency_ms');
    const n = Object.keys(extrasOf()).length, anyOn = devs.some(d => d.role === 'extra' && d.bridge && d.bridge.state === 'running');
    const add = () => (n >= MAX_EXTRA ? ctx.toast(`AT MOST ${MAX_EXTRA} EXTRA OUTPUTS`) : !deviceOptions('+', [1, 2], null).length ? ctx.toast('NO FREE USB CARD · PLUG ONE IN') : ctx.go('sys', 'out:+'));
    const addBtn = h('button', { class: 'btn big wide', 'data-act': 'add', onclick: add }, '+ ADD EXTRA OUTPUT');
    const head = subhead(ctx, items, 'SYS / OUTPUTS', () => back());
    const rows = names.filter(nm => outputOf(nm)).map(nm => outputRow(nm, items));
    items.push({ el: addBtn, kind: 'press', activate: add });
    const latency = h('div', { class: 'row pad ro' + (n ? '' : ' d'), 'data-row': 'latency' }, h('span', { class: 'lbl' }, 'MAINS DELAY WHEN EXTRAS ARE ON'),
      h('span', { class: 'd' }, lat == null ? '--' : fmtValue(latSc || { unit: 'ms' }, lat)));
    return h('div', { class: 'outs scroll' }, head,
      h('div', { class: 'lab' }, 'DEVICES'), h('div', { class: 'stack' }, devs.length ? devs.map(deviceRow) : h('div', { class: 'note' }, 'NO AUDIO DEVICES')),
      h('div', { class: 'lab' }, 'OUTPUTS'), h('div', { class: 'stack' }, rows), h('div', { class: 'gap' }, addBtn),
      latency,
      h('div', { class: 'note' }, 'EXTRA OUTPUTS CARRY A COPY OF MAINS, SUB OR HEADPHONES AND SHARE ITS EQ AND VOLUME · THEY ADD ABOUT 80 MS OF LATENCY ON EVERY OUTPUT' +
        ' AND TURN ON A BRIDGE FOR EACH CARD' + (anyOn ? ' (RUNNING NOW)' : '') + ' · TRIM, DELAY AND MUTE ARE PER OUTPUT'));
  }

  // ---------------------------------------------------------------- editor
  // One output: write `patch` into it. Fixed outputs: settings.set outputs.<name> (whole object). Extras: outputs.set_extra.
  function write(name, patch) {
    const cur = outputOf(name); if (!cur) return;
    const next = { ...cur, ...patch };
    if (FIXED_NAMES.includes(name)) return setValue('outputs.' + name, next);
    store.setLocal('outputs.extra.' + name, next);
    ctx.cmd('outputs.set_extra', { name, ...patch }).catch(e => { store.setLocal('outputs.extra.' + name, cur); fail(ctx)(e); });
  }
  const numRow = (key, label, get, step, fmt, set) => {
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
  function editView(items, name) {
    const o = outputOf(name), extra = !FIXED_NAMES.includes(name);
    const head = subhead(ctx, items, 'SYS / OUTPUTS / ' + up(name), () => back());
    if (!o || name === 'vu') return h('div', { class: 'outs' }, head, h('div', { class: 'center' }, h('div', {}, name === 'vu' ? 'THE VU FEED IS FIXED' : 'THIS OUTPUT NO LONGER EXISTS')));
    const need = needOf(name), stack = [];
    const push = r => { stack.push(r.row); if (r.item) items.push(r.item); };
    const devText = devName(o.device) + (devById(o.device)?.connected === false ? ' (MISSING)' : '');
    if (extra) {
      // SIGNAL: which fixed output this card carries a copy of
      push(cycleRow('source', 'SIGNAL', SIGNALS.map(k => ({ k, v: k })), sourceOf(o), up(sourceOf(o)) + ' COPY', v => write(name, { source: v })));
      const dopts = deviceOptions(name, need, o.device).map(d => ({ k: d.id, v: d.id, d }));
      push(cycleRow('device', 'DEVICE', dopts, o.device, devText, id => {
        const chs = channelOptions(id, need, name, null);
        write(name, { device: id, channels: (chs[0] || o.channels) });
      }));
      const copts = channelOptions(o.device, need, name, o.channels).map(l => ({ k: l.join(), v: l }));
      push(cycleRow('channels', 'CHANNELS', copts, o.channels.join(), chText(o.channels), v => write(name, { channels: v })));
    } else {                                                         // locked to the DAC8x's labelled channels: shown, not editable
      const lock = (key, label, text) => { const row = h('div', { class: 'row ro locked', 'data-key': key }, h('span', { class: 'lbl' }, label), h('span', { class: 'val d' }, h('span', { class: 'v wide' }, text))); stack.push(row); };
      lock('device', 'DEVICE', devText);
      lock('channels', 'CHANNELS', chText(o.channels));
    }
    // TRIM
    const trimStep = d => write(name, { trim_db: +clamp(o.trim_db + Math.sign(d) * TRIM.step, TRIM.min, TRIM.max).toFixed(1) });
    push(numRow('trim_db', 'TRIM', () => o.trim_db, trimStep, dbText));
    // DELAY: 0.5 ms steps up to 20 ms, 5 ms above
    const delayStep = d => {
      const v = o.delay_ms, s = d > 0 ? (v >= 20 ? 5 : 0.5) : (v > 20 ? 5 : 0.5);
      write(name, { delay_ms: +clamp(Math.round((v + Math.sign(d) * s) / s) * s, DELAY.min, DELAY.max).toFixed(1) });
    };
    push(numRow('delay_ms', 'DELAY', () => o.delay_ms, delayStep, msText));
    // MUTE
    const toggle = () => write(name, { mute: !o.mute });
    const mute = h('button', { class: 'row pad', 'data-key': 'mute', onclick: toggle }, h('span', { class: 'lbl' }, 'MUTE'), h('span', { class: o.mute ? '' : 'd' }, o.mute ? '[X] ON' : '[ ] OFF'));
    items.push({ el: mute, kind: 'press', activate: toggle }); stack.push(mute);
    if (extra) {                                                     // REMOVE sits in the header row (like PAIR on the Bluetooth screen) so the editor fits without scrolling
      const rm = h('button', { class: 'btn big rm', 'data-act': 'remove', onclick: () => removeSheet(name) }, 'REMOVE');
      items.push({ el: rm, kind: 'press', activate: () => removeSheet(name) });
      head.append(rm);
    }
    const dev = devById(o.device), warn = !dev || !dev.connected ? 'THE CARD IS NOT CONNECTED · THE OUTPUT IS SKIPPED UNTIL IT IS BACK' : null;
    const note = extra ? `A COPY OF THE ${up(sourceOf(o))} SIGNAL · EQ, VOLUME AND GATING ARE SHARED · TRIM, DELAY AND MUTE ARE PER OUTPUT`
      : 'DEVICE AND CHANNELS ARE FIXED (LABELLED ON THE ENCLOSURE) · TRIM, DELAY AND MUTE ARE PER OUTPUT · EQ AND VOLUME ARE SHARED';
    return h('div', { class: 'outs osub scroll' }, head, h('div', { class: 'stack' }, stack),
      h('div', { class: 'note' + (warn ? ' bad' : ''), 'data-row': 'note' }, warn || note));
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
  function removeSheet(name) {
    if (sheet) return;
    const go = async () => {
      try { await ctx.cmd('outputs.remove_extra', { name }); sheet?.remove(); sheet = null; ctx.toast('REMOVED ' + up(name)); ctx.go('sys', 'outputs'); }
      catch (e) { close(); fail(ctx)(e); }
    };
    const cancel = h('button', { class: 'btn big sbtn', 'data-act': 'cancel-remove', onclick: close }, 'CANCEL'), ok = h('button', { class: 'btn big sbtn btok', 'data-act': 'confirm-remove', onclick: go }, 'REMOVE');
    const box = h('div', { class: 'sheet' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, `REMOVE ${up(name)}?`)),
      h('div', { class: 'note smsg' }, 'THE SPEAKERS ON THIS OUTPUT GO SILENT'), h('div', { class: 'sgrid' }, cancel, ok));
    mount(box, 0, [{ el: cancel, kind: 'press', activate: close }, { el: ok, kind: 'press', activate: go }]);
  }

  // ---------------------------------------------------------------- add an extra output
  function addView(items) {
    const need = [1, 2], devs = deviceOptions('+', need, null);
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
      if (!v) return 'TYPE A NAME';
      if (!NAME_RE.test(v)) return 'START WITH A LETTER · A-Z 0-9 _ · AT MOST 16';
      if (FIXED_NAMES.includes(v)) return 'THAT NAME IS TAKEN BY A MAIN OUTPUT';
      if (extrasOf()[v]) return 'AN EXTRA OUTPUT WITH THAT NAME EXISTS';
      if (!draft.device) return 'NO FREE USB CARD';
      if (!draft.channels) return 'NO FREE CHANNELS ON THAT CARD';
      return '';
    };
    const refresh = () => {
      draft.name = input.value; const p = problem();
      msg.textContent = p || `${up(norm(input.value))} → ${devName(draft.device)} · ${chText(draft.channels)} · ${up(draft.source)} COPY`;
      msg.classList.toggle('bad', !!p);
      ok.classList.toggle('dis', !!p);
    };
    const save = async () => {
      const p = problem(); if (p) { msg.textContent = p; msg.classList.add('bad'); return; }
      try {
        const name = norm(input.value);
        await ctx.cmd('outputs.set_extra', { name, source: draft.source, device: draft.device, channels: draft.channels });
        input.blur(); draft = null; ctx.toast('ADDED ' + up(name)); ctx.go('sys', 'outputs');
      } catch (e) { msg.textContent = 'ERR ' + String(e.message || e).toUpperCase().slice(0, 60); msg.classList.add('bad'); }
    };
    const cancelAdd = () => { input.blur(); draft = null; ctx.go('sys', 'outputs'); };
    const ok = h('button', { class: 'btn big sbtn btok', 'data-act': 'save-extra', onclick: save }, 'SAVE'), cancel = h('button', { class: 'btn big sbtn', 'data-act': 'cancel-add', onclick: cancelAdd }, 'CANCEL');
    input.addEventListener('input', refresh);
    input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); input.blur(); save(); } else if (e.key === 'Escape') { e.preventDefault(); input.blur(); } });
    const nameRow = h('div', { class: 'row nrow', 'data-key': 'name' }, h('span', { class: 'lbl' }, 'NAME'), input);
    const sr = cycleRow('source', 'SIGNAL', SIGNALS.map(k => ({ k, v: k })), draft.source, up(draft.source) + ' COPY', v => { draft.source = v; ctx.refresh(); });
    const dr = cycleRow('device', 'DEVICE', devs.map(d => ({ k: d.id, v: d.id })), draft.device, devName(draft.device), id => { draft.device = id; draft.channels = null; ctx.refresh(); });
    const cr = cycleRow('channels', 'CHANNELS', chs.map(l => ({ k: l.join(), v: l })), (draft.channels || []).join(), draft.channels ? chText(draft.channels) : '--', v => { draft.channels = v; ctx.refresh(); });
    const head = subhead(ctx, items, 'SYS / OUTPUTS / ADD EXTRA', cancelAdd);
    items.push({ el: nameRow, kind: 'press', activate: () => { input.focus(); input.select(); } });
    if (sr.item) items.push(sr.item);
    if (dr.item) items.push(dr.item);
    if (cr.item) items.push(cr.item);
    items.push({ el: cancel, kind: 'press', activate: cancelAdd }, { el: ok, kind: 'press', activate: save });
    const view = h('div', { class: 'outs osub scroll' }, head, h('div', { class: 'stack' }, nameRow, sr.row, dr.row, cr.row), msg,
      h('div', { class: 'sgrid' }, cancel, ok),
      h('div', { class: 'note' }, 'AN EXTRA OUTPUT CARRIES A COPY OF MAINS, SUB OR HEADPHONES · SHARED EQ AND VOLUME · THEY ADD ABOUT 80 MS OF LATENCY AND TURN ON A BRIDGE FOR THE CARD · TRIM, DELAY AND MUTE COME AFTER SAVING'));
    refresh();
    setTimeout(() => { if (input.isConnected && !input.value.trim()) input.focus(); }, 60);
    return view;
  }
  return api;
}
