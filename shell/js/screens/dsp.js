// DSP tab: preset, bypass, tone, EQ bands, headroom/clip; crossover/sub sub-screen; headphones screen.
import { store } from '../store.js';
import { focus } from '../focus.js';
import { h, pct, blocks, labelFor, fmtDb } from '../dom.js';
import { settingRow, segmented, bandSlider, setValue } from '../controls.js';
import { t, tr, errText, N_ } from '../i18n.js';
import { SV } from '../lang_sv.js';

const hz = f => (f >= 1000 ? +(f / 1000).toFixed(1) + 'K' : String(f));
// The one sub-screen header (browse, queue, Bluetooth and every SRC / SYS / DSP settings screen): a 76 px bar with the 124 x 64 BACK
// button at the left edge and the crumb after it; `right` are further header elements (buttons) placed after the crumb.
// Pass a throw-away array as `items` when the screen registers its focus items itself (browse, queue).
export function subhead(ctx, items, title, back, ...right) {
  const go = back || ctx.back;
  const btn = h('button', { class: 'btn big bk', onclick: go }, t('< BACK'));
  items.push({ el: btn, kind: 'press', activate: go });
  return h('div', { class: 'bhead subhead' }, btn, h('span', { class: 'crumb title' }, title), ...right.filter(Boolean));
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

// Presets come from the dsp.presets definitions (built-ins first, then the saved ones); 'custom' is shown when the bands were edited by hand.
const NAME_MAX = 16, NAME_OK = /^[A-Z0-9][A-Z0-9 .+_-]*$/;                  // same rules as settings.normalize_preset_name
// The built-in presets are shown with a translated name (FLAT = LINJÄR); the stored name never changes. The generated name "CUSTOM n" is stored as is but
// shown with the translated prefix (EGET n in Swedish); typing a translated name back maps it to the stored one. Names the user saved are never translated.
const BUILTIN = [N_('FLAT'), N_('WARM'), N_('BRIGHT'), N_('VOCAL'), N_('LOUDNESS')];
const dispName = n => {
  const u = String(n).toUpperCase();
  return BUILTIN.includes(u) && !(store.state?.dsp?.user_presets || []).includes(n) ? t(u) : u.replace(/^CUSTOM(?= \d+$)/, () => t('CUSTOM'));
};
const storeName = v => {
  const b = BUILTIN.find(x => t(x) === v); if (b) return b;
  const w = t('CUSTOM'); return w !== 'CUSTOM' && v.startsWith(w + ' ') && /^\d+$/.test(v.slice(w.length + 1)) ? 'CUSTOM' + v.slice(w.length) : v;
};
const normName = v => storeName(String(v).trim().replace(/ +/g, ' ').toUpperCase());
// A name equal to a built-in's stored name or to its translation (in any language) cannot be saved: it would look like the built-in in one language.
const builtinTaken = v => BUILTIN.some(b => b === v || SV[b] === v);
const ago = tm => { const s = Math.max(0, Math.floor(Date.now() / 1000 - tm)); return s < 60 ? s + t('S') : s < 3600 ? Math.floor(s / 60) + t('M') : Math.floor(s / 3600) + t('H'); };
const fail = ctx => e => ctx.note(errText(e));

// Preset chips: every preset is visible and one tap away; the active one is filled. While the bands are edited by hand
// ("custom") a CUSTOM* chip is filled instead. The encoder treats the whole strip as one control: turning steps through the presets.
function presetRow(ctx, items) {
  const cur = store.state.dsp.preset, list = Object.keys(store.get('dsp.presets') || {}).filter(n => n !== 'custom');
  const pick = name => ctx.cmd('dsp.preset', { name }).catch(fail(ctx));
  const go = d => { const i = list.indexOf(store.state.dsp.preset); pick(list[(i + d + list.length) % list.length]); };
  const chips = list.map(n => h('button', { class: 'chip' + (n === cur ? ' on' : ''), 'data-preset': n, onclick: () => pick(n) }, dispName(n)));
  if (!list.includes(cur)) chips.push(h('button', { class: 'chip on custom', 'data-preset': 'custom', 'aria-label': 'edited by hand' }, t('CUSTOM') + '*'));
  const row = h('div', { class: 'chips', 'data-row': 'preset', 'aria-label': 'preset' }, chips);
  items.push({ el: row, kind: 'edit', step: go });
  return row;
}

// The clip row: headroom (the preamp cut that absorbs the EQ boost) and what CamillaDSP clipped since the last reset.
function clipText(d) {
  const c = d.clip || { count: 0, last_at: null };
  if (!c.count) return d.clipped ? t('CLIPPING') : t('CLIP: NONE');
  return t('CLIP: {n} · LAST {ago}', { n: c.count, ago: c.last_at ? t('{t} AGO', { t: ago(c.last_at) }) : '--' });
}
function clipRow(ctx, items, d) {
  // Information, not a control: the headroom is the preamp cut that follows the EQ boost by itself (AUTO), so the row has no border and no focus stop;
  // only the RESET CLIP button (the clip counter) is a button. The explanation sits in the note line under the body (mainView).
  const line = h('div', { class: 'cl2' + (d.clipped ? ' hot' : '') }, clipText(d));
  const reset = () => ctx.cmd('dsp.clip_reset').catch(fail(ctx));
  const btn = h('button', { class: 'btn big rbtn' + (d.clip?.count ? '' : ' dis'), 'data-act': 'clip-reset', onclick: reset }, t('RESET CLIP'));
  items.push({ el: btn, kind: 'press', activate: reset });
  return h('div', { class: 'cliprow', 'data-row': 'clip' },
    h('div', { class: 'cl' }, h('div', {}, t('HEADROOM {db} dB · AUTO', { db: (d.headroom_db ?? 0).toFixed(1) })), line), btn);
}

function mainView(ctx, items, ui, sheets) {
  const s = store.state, d = s.dsp;
  const bypass = () => ctx.cmd('dsp.bypass', { on: !store.state.dsp.bypass }).catch(fail(ctx));
  const mine = (d.user_presets || []).includes(d.preset);
  const del = () => sheets.del(d.preset);
  const bBtn = h('button', { class: 'btn big eqtog st' + (d.bypass ? '' : ' is-on'), 'data-act': 'bypass', 'aria-pressed': String(!d.bypass), onclick: bypass }, (d.bypass ? '[ ] ' : '[X] ') + t('EQ ON'));
  const saveBtn = h('button', { class: 'btn big', 'data-act': 'save', onclick: () => sheets.save() }, t('SAVE AS'));
  // impl-widgets: DELETE is disabled (not focusable) when there is nothing it may delete; the reason is a permanent line under the screen, not a timed note.
  const delBtn = h('button', { class: 'btn big' + (mine ? '' : ' dis'), 'data-act': 'delete', onclick: del }, t('DELETE'));
  if (!mine) delBtn.disabled = true;
  const delWhy = mine ? '' : d.preset === 'custom' ? t('NOTHING TO DELETE') : t('BUILT-IN PRESETS STAY');
  // impl-hp: while headphones are plugged in, a HEADPHONES entry (with the headphone volume) opens their settings page; plugging in never navigates by itself.
  const goHp = () => ctx.go('dsp', 'headphones');
  const hpBtn = s.output.headphones ? h('button', { class: 'btn big hpb', 'data-row': 'headphones', onclick: goHp }, h('span', {}, t('HEADPHONES')), h('span', { class: 'd' }, s.volume.muted ? t('MUTE') : fmtDb(s.volume.db)), h('span', {}, '>')) : null;
  const top = h('div', { class: 'top' }, presetRow(ctx, items), h('div', { class: 'sec' + (hpBtn ? ' hp' : '') }, bBtn, hpBtn, saveBtn, delBtn));
  items.push({ el: bBtn, kind: 'press', activate: bypass });
  if (hpBtn) items.push({ el: hpBtn, kind: 'press', activate: goHp });
  items.push({ el: saveBtn, kind: 'press', activate: () => sheets.save() });
  if (mine) items.push({ el: delBtn, kind: 'press', activate: del });
  const eq = eqBands(items, ui);
  const tone = ['dsp.bass_db', 'dsp.treble_db', 'dsp.balance_db'].filter(k => store.schemaFor(k));
  const toneRows = tone.map(k => settingRow(k, items));
  if (d.bypass) { eq?.classList.add('inactive'); toneRows.slice(0, 2).forEach(r => r?.classList.add('inactive')); }   // bypass removes the EQ and the shelves; balance stays
  const right = h('div', { class: 'right stack' }, toneRows);
  right.append(clipRow(ctx, items, d));
  const goXo = () => ctx.go('dsp', 'crossover'), off = s.output.mode === 'sub_off';
  const xo = h('button', { class: 'row pad' + (off ? ' inactive' : ''), 'data-row': 'crossover', onclick: goXo },
    h('span', {}, t('CROSSOVER / SUB')), off ? h('span', { class: 'd' }, t('N/A: STEREO')) : h('span', {}, '>'));   // no sub output in stereo mode: shown disabled, with the reason as a permanent line (impl-widgets)
  if (off) xo.disabled = true;
  if (!off) items.push({ el: xo, kind: 'press', activate: goXo });
  right.append(xo);
  const status = d.state && d.state !== 'running' ? t('DSP: {state}', { state: tr(String(d.state)).toUpperCase() }) : d.bypass ? t('BYPASS: EQ AND SHELVES OFF, LEVEL MATCHED') : t('HEADROOM IS LOWERED AUTOMATICALLY SO EQ BOOSTS DO NOT CLIP');
  const why = [delWhy, off ? t('NO SUB IN STEREO MODE') : ''].filter(Boolean);
  return h('div', { class: 'dsp' }, top, h('div', { class: 'body' }, h('div', { class: 'eqcol' }, eq, why.length ? h('div', { class: 'note why', 'data-role': 'why' }, why.join(' · ')) : null), right), h('div', { class: 'note', 'data-role': 'status' }, status));
}

function crossoverView(ctx, items) {
  const keys = store.keys(/(^|\.)(sub|crossover)(\.|_)/);
  const mgmt = keys.filter(k => /management|mains/.test(k)), rest = keys.filter(k => !mgmt.includes(k));
  const label = x => t(String(x).replace(/highpassed/i, 'high-passed').replace(/_/g, ' ').toUpperCase());
  const m = store.state.output.mode;
  return h('div', { class: 'dspsub' }, subhead(ctx, items, 'DSP / ' + tr(store.state.output.label)),
    h('div', { class: 'cols' },
      h('div', {}, h('div', { class: 'lab' }, t('SUB')), h('div', { class: 'stack' }, rest.map(k => settingRow(k, items)))),
      mgmt.length ? h('div', {}, h('div', { class: 'lab' }, t('BASS MANAGEMENT')), h('div', { class: 'stack' }, mgmt.map(k => segmented(k, items, label)))) : null),
    m === 'sub_off' ? h('div', { class: 'note' }, t('SUB OUTPUT IS OFF')) : null);
}

function headphonesView(ctx, items) {
  const v = store.state.volume, p = pct(v.db, v.min_db, v.max_db);
  const step = d => ctx.cmd('volume.step', { steps: Math.sign(d) }).catch(() => {});
  const volRow = h('div', { class: 'row' }, h('span', { class: 'lbl' }, t('HEADPHONE VOLUME')),
    h('span', { class: 'val' }, h('button', { class: 'arr', 'aria-label': 'decrease', onclick: () => step(-1) }, '<'),
      h('span', { class: 'v' }, v.muted ? t('MUTE') : fmtDb(v.db)),
      h('button', { class: 'arr', 'aria-label': 'increase', onclick: () => step(1) }, '>')));
  items.push({ el: volRow, kind: 'edit', step });
  const keys = store.keys(/^headphones?\./);
  const out = [volRow];
  keys.forEach(k => {
    const sc = store.schemaFor(k);
    if (sc.type === 'enum' && sc.values.length <= 4) { out.push(h('div', { class: 'lab', style: 'margin:6px 0 0' }, labelFor(k, sc)), segmented(k, items)); }
    else out.push(settingRow(k, items));
  });
  out.push(h('div', { class: 'note' }, t('SPEAKER OUTPUTS ARE MUTED WHILE HEADPHONES ARE PLUGGED IN')));
  return h('div', { class: 'dspsub hpsub' }, subhead(ctx, items, 'DSP / ' + t('HEADPHONES')), h('div', { class: 'scroll' }, h('div', { class: 'stack', style: 'gap:8px' }, out)));
}

export function createDsp(ctx, route, ui) {
  let sheet = null, timer = 0, saved = 0;
  const api = { sig, build, update, back, leave, sheetOpen: () => !!sheet };
  function sig() {
    const s = store.state; if (!s) return '';
    if (sheet) return 'sheet';                                  // the sheet owns the screen: nothing underneath is rebuilt while it is open
    return JSON.stringify([route.sub, s.dsp, s.output, s.output.headphones ? s.volume : 0, store.settings.values, Object.keys(store.settings.schema).length]);
  }
  function build(items) {
    if (!store.state) return h('div');
    if (route.sub === 'headphones' && store.state.output.headphones) return headphonesView(ctx, items);       // impl-hp: a normal sub-page (BACK, DSP / HEADPHONES), reached from the DSP page
    if (route.sub === 'crossover') return crossoverView(ctx, items);
    return mainView(ctx, items, ui, { save: saveSheet, del: deleteSheet });
  }
  function update() {                                           // "LAST CLIP 5S AGO" ages without a state message
    clearTimeout(timer); timer = 0;
    const el = document.querySelector('.cl2'), d = store.state?.dsp;
    if (!el || !d) return;
    el.textContent = clipText(d);
    if (d.clip?.count) timer = setTimeout(update, 1000);
  }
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
    ctx.refresh();                                              // the screen may have changed while it was frozen
    focus.setIndex(saved);
  }
  function leave() { if (sheet) { sheet.remove(); sheet = null; } clearTimeout(timer); }
  function back() { if (sheet) close(); else ctx.back(); }

  // SAVE AS: name field (the on-screen keyboard comes up with the focus, as in search) + CANCEL / SAVE. The sheet sits at the TOP so the keyboard never covers it.
  function saveSheet() {
    if (sheet) return;
    const d = store.state.dsp, mine = d.user_presets || [], all = Object.keys(store.get('dsp.presets') || {});
    let n = 1; while (all.includes('CUSTOM ' + n)) n++;
    const input = h('input', { class: 'sfield upper', type: 'text', maxlength: NAME_MAX, autocomplete: 'off', autocapitalize: 'characters', spellcheck: 'false', 'aria-label': 'preset name', value: dispName(mine.includes(d.preset) ? d.preset : 'CUSTOM ' + n) });
    const msg = h('div', { class: 'note smsg' }, '');
    const ok = h('button', { class: 'btn big sbtn btok', 'data-act': 'confirm-save' }, t('SAVE')), cancel = h('button', { class: 'btn big sbtn', onclick: close }, t('CANCEL'));
    const problem = () => {
      const v = normName(input.value);
      if (!v) return t('TYPE A NAME');
      if (v.length > NAME_MAX) return t('AT MOST {n} CHARACTERS', { n: NAME_MAX });
      if (!NAME_OK.test(v)) return t('USE A-Z 0-9 SPACE . + - _');
      if (builtinTaken(String(input.value).trim().replace(/ +/g, ' ').toUpperCase()) || builtinTaken(v) || all.some(x => x.toUpperCase() === v && !mine.includes(x))) return t('BUILT-IN NAME: PICK ANOTHER');
      return '';
    };
    const refresh = () => {
      const p = problem(), v = normName(input.value);
      msg.textContent = p || (mine.includes(v) ? t('REPLACES THE SAVED PRESET') : t('BANDS, BASS AND TREBLE ARE SAVED (NOT BALANCE OR SUB)'));
      msg.classList.toggle('bad', !!p);
      ok.textContent = mine.includes(v) ? t('REPLACE') : t('SAVE');
    };
    const save = async () => {
      const p = problem(); if (p) { msg.textContent = p; msg.classList.add('bad'); return; }
      try { const r = await ctx.cmd('dsp.preset_save', { name: normName(input.value) }); input.blur(); close(); }
      catch (e) { msg.textContent = errText(e, 60); msg.classList.add('bad'); }
    };
    ok.onclick = save;
    input.addEventListener('input', refresh);
    input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); save(); } else if (e.key === 'Escape') { e.preventDefault(); input.blur(); close(); } });
    const box = h('div', { class: 'sheet top' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, t('SAVE PRESET AS'))), input, msg, h('div', { class: 'sgrid' }, cancel, ok));
    mount(box, 1, [{ el: cancel, kind: 'press', activate: close }, { el: ok, kind: 'press', activate: save }]);
    refresh();
    setTimeout(() => { if (input.isConnected) { input.focus(); input.select(); } }, 60);
  }

  function deleteSheet(name) {
    if (sheet) return;
    const go = async () => { try { await ctx.cmd('dsp.preset_delete', { name }); close(); } catch (e) { close(); fail(ctx)(e); } };
    const cancel = h('button', { class: 'btn big sbtn', onclick: close }, t('CANCEL')), ok = h('button', { class: 'btn big sbtn btok', 'data-act': 'confirm-delete', onclick: go }, t('DELETE'));
    const box = h('div', { class: 'sheet' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, t('DELETE {name}?', { name: dispName(name) }))), h('div', { class: 'sgrid' }, cancel, ok));
    mount(box, 0, [{ el: cancel, kind: 'press', activate: close }, { el: ok, kind: 'press', activate: go }]);
  }
  return api;
}
