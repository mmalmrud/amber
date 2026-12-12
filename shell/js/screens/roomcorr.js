// SYS > ROOM CORRECTION: the one-button wizard. The backend (state.roomcorr, commands rc.*) owns the state machine; this screen renders the
// current step: idle (status + settings) -> setup -> measure / move mic -> design -> result (graph, APPLY, A/B, DISCARD, REDO) -> applied
// (A/B, UNDO, DONE). Routes under tab 'sys': 'room' (the wizard), 'room:cal' (microphone calibration file), 'room:cancel' (confirm page).
// The encoder long-press asks to cancel while a run is in progress (onLong). See docs/ARCHITECTURE.md "Room correction".
import { store } from '../store.js';
import { h, blocks } from '../dom.js';
import { settingRow, setValue } from '../controls.js';
import { subhead } from './dsp.js';

export const isRoom = sub => sub === 'room' || (sub || '').startsWith('room:');
const R = () => store.state?.roomcorr || { available: false, step: 'idle' };
const up = s => String(s ?? '').toUpperCase();
const fail = ctx => e => ctx.note('ERR ' + up(e.message || e).slice(0, 50));
const RUNNING = ['setup', 'measure', 'move', 'design', 'result'];
const STEP_OF = { setup: 1, measure: 2, move: 2, design: 3, result: 3, applied: 4 };
const HINTS = ['MAIN LISTENING SPOT', 'LEFT OF THE SPOT', 'RIGHT OF THE SPOT', 'FORWARD', 'BACK'];
const SVGNS = 'http://www.w3.org/2000/svg';

// "ACTIVE", "OFF", "RUNNING" or "WIZARD" for the SYS menu
export function roomSummary(s = store.state) {
  const r = s?.roomcorr;
  if (!r || !r.available) return 'NOT AVAILABLE';
  if (r.step && r.step !== 'idle') return 'RUNNING';
  return r.active?.has ? (r.active.enabled ? 'ACTIVE' : 'OFF') : r.active?.others?.length ? 'RE-MEASURE' : 'WIZARD';
}
export const wizardActive = () => RUNNING.includes(R().step);

const bar = (p, n = 20) => blocks(Math.max(0, Math.min(100, p)), n);
const levelText = (lv, m, idle = false) => ({ ok: idle ? 'PEAK' : 'LEVEL OK', low: 'TOO QUIET', high: 'TOO LOUD', none: 'NO SIGNAL' }[lv] || '—') + (m && m.peak_db != null && lv !== 'none' ? ` ${Math.round(m.peak_db)} DB` : '');
const micPct = m => (m.rms_db == null ? 0 : (m.rms_db + 90) / 70 * 100);
const bassOnly = hz => (hz && hz <= 400 ? 'BASS ONLY' : 'FULL RANGE');
const fmtDate = t => { if (!t) return '—'; const d = new Date(t * 1000), p = n => String(n).padStart(2, '0'); return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`; };

// ---- the result graph: measured (dashed) / corrected (solid) / target (dotted), 20 Hz .. 20 kHz, +-12 dB
function graph(r) {
  const W = 600, H = 220, X = f => Math.log(f / 20) / Math.log(1000) * W, Y = d => H / 2 - Math.max(-12, Math.min(12, d)) * (H / 24);
  const el = (tag, attrs, ...kids) => { const e = document.createElementNS(SVGNS, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); kids.forEach(k => e.append(k)); return e; };
  const line = (vals, attrs) => el('polyline', { fill: 'none', points: r.freqs.map((f, i) => `${X(f).toFixed(1)},${Y(vals[i]).toFixed(1)}`).join(' '), ...attrs });
  const txt = (x, y, s) => { const t = el('text', { x, y, fill: 'var(--d)', 'font-size': 20 }); t.textContent = s; return t; };
  const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, width: W, height: H, class: 'rcgraph', 'data-role': 'graph' });
  svg.append(el('rect', { x: X(Math.max(20, r.min_hz || 20)), y: 0, width: X(r.limit_hz || 300) - X(Math.max(20, r.min_hz || 20)), height: H, fill: 'var(--d)', opacity: 0.18 }));
  [100, 1000, 10000].forEach(f => svg.append(el('line', { x1: X(f), y1: 0, x2: X(f), y2: H, stroke: 'var(--b)', 'stroke-width': 1 })));
  [-6, 0, 6].forEach(d => svg.append(el('line', { x1: 0, y1: Y(d), x2: W, y2: Y(d), stroke: 'var(--b)', 'stroke-width': 1 })));
  svg.append(line(r.target, { stroke: 'var(--d)', 'stroke-width': 1, 'stroke-dasharray': '2 4', 'data-line': 'target' }),
    line(r.measured, { stroke: 'var(--d)', 'stroke-width': 2, 'stroke-dasharray': '5 4', 'data-line': 'measured' }),
    line(r.corrected, { stroke: 'var(--a)', 'stroke-width': 3, 'data-line': 'corrected' }),
    txt(4, H - 6, '20'), txt(X(100) + 4, H - 6, '100'), txt(X(1000) + 4, H - 6, '1K'), txt(X(10000) + 4, H - 6, '10K'), txt(W - 52, 18, '+12 DB'));
  return h('div', { class: 'rcg' }, svg);
}

export function createRoom(ctx, route) {
  let tick = null, orient = null, orientFor = null;
  const err = fail(ctx);
  let devTimer = null;
  const stopTick = () => { if (tick) { clearInterval(tick); tick = null; } };
  // the capture devices are rescanned when the screen opens and every 10 s while it stays at the idle page
  const stopDevs = () => { if (devTimer) { clearInterval(devTimer); devTimer = null; } };
  const watchDevs = () => {
    if (devTimer) return;
    const scan = () => { if (route.sub !== 'room' || R().step !== 'idle') { stopDevs(); return; } ctx.cmd('rc.devices', {}).catch(() => {}); };
    scan(); devTimer = setInterval(scan, 10000);
  };
  const sig = () => JSON.stringify([route.sub, R(), store.settings.values?.room_correction, store.state?.output?.mode]);

  function button(items, label, act, { disabled = false, cls = '', id } = {}) {
    const b = h('button', { class: 'btn big ' + cls + (disabled ? ' dis' : ''), 'data-act': id, onclick: disabled ? null : act }, label);
    if (disabled) b.disabled = true; else items.push({ el: b, kind: 'press', activate: act });
    return b;
  }
  const call = (name, args = {}) => () => ctx.cmd(name, args).catch(err);
  const row = (a, b, { auto, ...attrs } = {}) => h('div', { class: 'row' + (auto ? ' auto' : ''), ...attrs }, h('span', { class: 'rl' }, a), h('span', { class: 'd rv' }, b));
  const steps = r => h('div', { class: 'rcsteps' }, ['1 SETUP', '2 MEASURE', '3 DESIGN', '4 APPLY'].map((t, i) => h('span', { class: STEP_OF[r.step] === i + 1 ? 'on' : 'd' }, t)));

  // ---- idle: what is active, and the settings
  function idle(items, r) {
    const a = r.active || {};
    const status = !a.has ? (a.others?.length ? 'NONE FOR THIS OUTPUT MODE · RE-MEASURE' : 'NONE FOR THIS OUTPUT MODE') : `${a.enabled ? 'ACTIVE' : 'OFF'} · ${a.bands} BANDS · ${bassOnly(a.limit_hz)}`;
    const left = h('div', {}, h('div', { class: 'lab' }, 'CORRECTION'),
      h('div', { class: 'stack' }, row('STATUS', status, { 'data-role': 'status', auto: true }), row('MEASURED', a.has ? fmtDate(a.created) + (a.uncalibrated ? ' · UNCALIBRATED' : '') : '—'),
        a.has ? settingRow('room_correction.enabled', items) : null),
      h('div', { class: 'seg', style: 'margin-top:12px' },
        button(items, 'START WIZARD', call('rc.start'), { cls: 'on', id: 'start', disabled: !r.available }),
        r.can_undo ? button(items, 'UNDO', call('rc.undo'), { id: 'undo' }) : null),
      h('div', { class: 'seg', style: 'margin-top:8px' }, button(items, 'LOAD MIC CALIBRATION', () => ctx.go('sys', 'room:cal'), { id: 'cal', disabled: !r.available })),
      !r.available ? h('div', { class: 'note bad' }, 'NEEDS NUMPY: RUN ./INSTALL.SH') : null,
      r.error ? h('div', { class: 'note bad' }, r.error) : null);
    const keys = ['room_correction.target', 'room_correction.positions', 'room_correction.max_boost_db', 'room_correction.max_hz', 'room_correction.min_hz', 'room_correction.sweep_db'];
    return h('div', {}, h('div', { class: 'cols rcidle' }, left, h('div', {}, h('div', { class: 'lab' }, 'MEASUREMENT'), h('div', { class: 'stack' }, keys.map(k => settingRow(k, items))))),
      h('div', { class: 'note' }, 'ONE CORRECTION PER OUTPUT MODE · BASS ONLY, CUTS FIRST, BOOST LIMITED'));
  }

  // ---- setup
  function setup(items, r) {
    const m = r.mic, c = r.checks;
    const devs = m.devices || [];
    const nextMic = () => { if (devs.length > 1) { const i = devs.findIndex(d => d.id === m.device); setValue('room_correction.mic_device', devs[(i + 1) % devs.length].id); } };
    const chk = (ok, text, act, id) => { const b = h('button', { class: 'row pad', 'data-check': id, onclick: act }, h('span', {}, (ok ? '[X] ' : '[ ] ') + text)); items.push({ el: b, kind: 'press', activate: act }); return b; };
    const calName = r.cal.active ? up(r.cal.active) : 'NONE (UNCALIBRATED)';
    const start = button(items, 'START', call('rc.next'), { cls: 'on', id: 'start', disabled: !c.can_start });
    return h('div', {}, h('div', { class: 'lab' }, 'PLACE THE MIC AT THE LISTENING POSITION, POINTED AT THE SPEAKERS'),
      h('div', { class: 'stack' },
        chk(c.mic, m.present ? `MIC: ${up(m.name)}${devs.length > 1 ? '  (TAP: NEXT)' : ''}` : 'MIC: NONE FOUND', nextMic, 'mic'),
        chk(c.cal, 'CALIBRATION FILE: ' + calName, () => ctx.go('sys', 'room:cal'), 'cal'),
        chk(c.audio_stopped, 'OTHER AUDIO STOPPED', () => {}, 'audio'),
        h('div', { class: 'row', 'data-role': 'miclevel' }, h('span', {}, 'MIC LEVEL ' + bar(micPct(m), 16)), h('span', { class: 'd', style: 'padding-right:16px' }, m.error ? up(m.error).slice(0, 24) : levelText(m.level, m, true))),
        settingRow('room_correction.positions', items)),
      c.blocker ? h('div', { class: 'note bad' }, c.blocker) : null,
      h('div', { class: 'seg act' }, start, button(items, 'CANCEL', call('rc.cancel'), { id: 'cancel' })));
  }

  // ---- measure
  function measure(items, r) {
    const pct = Math.round(((r.channel === 'R' ? 0.5 : 0) + (r.progress || 0) * 0.5) * 100);
    const lvl = r.mic.level;
    return h('div', {}, h('div', { class: 'rcbig', 'data-role': 'title' }, `MEASURING POSITION ${r.position} / ${r.positions}`),
      h('div', { class: r.error ? 'note bad' : 'note', 'data-role': 'phase' }, r.error ? r.error : r.phase === 'ANALYSING' ? 'ANALYSING...' : `SWEEP ${r.channel || ''} RUNNING · KEEP THE ROOM QUIET`),
      h('div', { class: 'stack', style: 'margin-top:12px' },
        h('div', { class: 'row', 'data-role': 'sweep' }, h('span', {}, 'SWEEP ' + bar(r.error ? 0 : pct)), h('span', { class: 'd', style: 'padding-right:16px' }, r.error ? '—' : pct + '%')),
        h('div', { class: 'row', 'data-role': 'miclevel' }, h('span', {}, 'MIC   ' + bar(micPct(r.mic))), h('span', { class: lvl === 'ok' ? 'd' : '', style: 'padding-right:16px' }, levelText(lvl, r.mic)))),
      h('div', { class: 'seg act' },
        button(items, 'REDO', call('rc.measure', { position: r.position }), { id: 'redo', cls: r.error ? 'on' : '', disabled: !r.error }),
        button(items, 'CANCEL', () => ctx.go('sys', 'room:cancel'), { id: 'cancel' })));
  }

  // ---- move the mic
  function move(items, r) {
    const dots = Array.from({ length: r.positions }, (_, i) => {
      const st = r.done[i] ? 'done' : i + 1 === r.next_position ? 'next' : 'todo';
      return h('div', { class: 'rcpos ' + st, 'data-pos': i + 1 }, h('div', { class: 'n' }, st === 'done' ? '[X]' : st === 'next' ? '[>]' : '[ ]'), h('div', { class: 'd' }, String(i + 1)));
    });
    return h('div', {}, h('div', { class: 'rcbig', 'data-role': 'title' }, `MOVE THE MIC TO POSITION ${r.next_position}`),
      h('div', { class: 'note' }, HINTS[r.next_position - 1] + ' · ROUGHLY A HEAD-WIDTH APART'),
      h('div', { class: 'rcmap' }, dots),
      h('div', { class: 'seg act' }, button(items, 'MEASURE', call('rc.next'), { cls: 'on', id: 'next' }), button(items, 'CANCEL', () => ctx.go('sys', 'room:cancel'), { id: 'cancel' })));
  }

  // ---- result
  function result(items, r) {
    const res = r.result;
    if (!res) return h('div', { class: 'center' }, 'NO RESULT');
    const bad = res.issues?.length > 0;
    const notes = [...(r.warnings || [])];
    const none = !res.bands.length && !((res.preamp_db || 0) < -0.05);          // nothing to correct: no PEQ band, no preamp cut
    const right = h('div', { class: 'stack rcbtns' },
      none ? null : button(items, 'APPLY', call('rc.apply'), { cls: 'on', id: 'apply', disabled: bad }),
      none ? null : button(items, 'A/B BYPASS', call('rc.preview', {}), { id: 'ab', cls: r.preview === 'off' ? 'on' : '' }),
      button(items, 'DISCARD', call('rc.discard'), { id: 'discard' }),
      button(items, 'REDO', call('rc.start'), { id: 'redo' }),
      ...(res.outliers || []).map(p => button(items, `REDO POSITION ${p}`, call('rc.measure', { position: p }), { id: 'redo-' + p })));
    return h('div', { class: 'cols rcres' }, h('div', {}, graph(res),
      h('div', { class: 'note', 'data-role': 'caption' }, `BEFORE (DASHED) / AFTER · ${res.positions} POSITIONS · ${bassOnly(res.limit_hz)} · ${res.bands.length} BANDS · ${r.preview === 'on' ? 'LISTENING: CORRECTED' : 'LISTENING: BYPASSED'}${Math.abs(res.level_match_db || 0) >= 0.1 ? ` · A/B LEVEL-MATCHED (${res.level_match_db} DB)` : ''}`),
      none ? h('div', { class: 'rcbig', 'data-role': 'nothing' }, 'NOTHING TO CORRECT') : null,
      none ? h('div', { class: 'note', 'data-role': 'nothing-note' }, 'THE MEASUREMENT IS WITHIN TOLERANCE OF THE TARGET') : null,
      bad ? h('div', { class: 'note bad' }, up(res.issues[0])) : null,
      notes.length ? h('div', { class: 'note bad', 'data-role': 'warn' }, up(notes.slice(0, 2).join(' · '))) : null), right);
  }

  // ---- applied
  function applied(items, r) {
    const a = r.active || {};
    return h('div', {}, h('div', { class: 'rcbig', 'data-role': 'title' }, 'CORRECTION APPLIED'),
      h('div', { class: 'note' }, `${a.bands} PEQ BANDS · ${bassOnly(a.limit_hz)} · PER OUTPUT MODE`),
      h('div', { class: 'stack', style: 'margin-top:12px' }, row('ROOM CORRECTION', r.preview === 'on' && a.enabled ? 'ACTIVE' : 'BYPASSED', { 'data-role': 'status' }), row('OUTPUT MODE', up(store.state.output.label))),
      h('div', { class: 'seg act' },
        button(items, 'A/B BYPASS', call('rc.preview', {}), { id: 'ab', cls: r.preview === 'off' ? 'on' : '' }),
        button(items, 'UNDO', call('rc.undo'), { id: 'undo', disabled: !r.can_undo }),
        button(items, 'DONE', call('rc.done'), { cls: 'on', id: 'done' })));
  }

  // ---- microphone calibration file
  function cal(items, r) {
    const c = r.cal, p = c.pending;
    if (p && orientFor !== p.filename + p.serial) { orient = p.orientation; orientFor = p.filename + p.serial; }
    const head = subhead(ctx, items, 'SYS / MIC CALIBRATION', () => ctx.go('sys', 'room'));
    const remaining = Math.max(0, Math.ceil((c.window.remaining_s || 0) - (performance.now() - store.stateAt) / 1000));
    if (c.window.open && remaining > 0) {
      if (!tick) tick = setInterval(() => { if (route.sub !== 'room:cal') stopTick(); else ctx.refresh(); }, 1000);
      const urls = c.lan || [];
      return h('div', {}, head, h('div', { class: 'center', style: 'height:300px' },
        h('div', {}, urls.length ? 'OPEN ON YOUR PHONE (SAME NETWORK):' : 'NO NETWORK ADDRESS: CONNECT WI-FI OR ETHERNET'),
        urls.map((u, i) => h('div', { class: 'rcurl', 'data-role': i ? 'url2' : 'url' }, up(u.replace(/^http:\/\//, '')))),
        c.error ? h('div', { class: 'note bad', 'data-role': 'caldata' }, 'FILE REJECTED: ' + up(c.error) + ' · TRY ANOTHER') : null,
        h('div', { class: 'd', 'data-role': 'countdown' }, `${Math.floor(remaining / 60)}:${String(remaining % 60).padStart(2, '0')} LEFT · ONE FILE`),
        button(items, 'CLOSE', call('rc.cal_close'), { id: 'close' })));
    }
    stopTick();
    if (p) {
      const seg = ['0', '90'].map(o => { const act = () => { orient = o; ctx.refresh(); }; const b = h('button', { class: 'btn' + (orient === o ? ' on' : ''), 'data-orient': o, onclick: act }, o + ' DEG' + (o === '0' ? ' (AT SPEAKERS)' : ' (AT CEILING)')); items.push({ el: b, kind: 'press', activate: act }); return b; });
      const use = () => ctx.cmd('rc.cal_accept', { orientation: orient, confirm: p.serial_mismatch ? true : undefined }).catch(err);
      return h('div', { class: 'scroll' }, head, h('div', { class: 'stack' },
        row('SERIAL', up(p.serial || 'UNKNOWN'), { 'data-role': 'serial' }), row('RANGE', `${Math.round(p.f_lo)} - ${Math.round(p.f_hi)} HZ · ${p.rows} POINTS`), h('div', { class: 'lab' }, 'WHICH FILE IS THIS?'), h('div', { class: 'seg' }, seg)),
        p.serial_mismatch ? h('div', { class: 'note bad', 'data-role': 'mismatch' }, `SERIAL ${up(p.serial)} IS NOT THE CONNECTED MIC (${up(p.mic_serial)})`) : null,
        h('div', { class: 'seg', style: 'margin-top:12px' }, button(items, p.serial_mismatch ? 'USE ANYWAY' : 'USE THIS FILE', use, { cls: 'on', id: 'accept' }), button(items, 'REJECT', call('rc.cal_reject'), { id: 'reject' })));
    }
    const files = (c.files || []).map(f => {
      const sel = () => ctx.cmd('rc.cal_select', { name: f.name }).catch(err), del = () => ctx.cmd('rc.cal_delete', { name: f.name }).catch(err);
      const b = h('button', { class: 'row pad', 'data-file': f.name, onclick: sel }, h('span', {}, (c.active === f.name ? '[X] ' : '[ ] ') + up(f.name)));
      const d = h('button', { class: 'btn', 'data-act': 'delete', onclick: del }, 'DELETE');
      items.push({ el: b, kind: 'press', activate: sel }, { el: d, kind: 'press', activate: del });
      return h('div', { class: 'rcfile' }, b, d);
    });
    return h('div', { class: 'scroll' }, head,
      c.error ? h('div', { class: 'note bad', 'data-role': 'caldata' }, 'FILE REJECTED: ' + up(c.error)) : null,
      h('div', { class: 'note' }, 'UPLOAD THE UMIK-1 .TXT FILE FROM YOUR PHONE (OPENS A TWO-MINUTE WINDOW)'),
      h('div', { class: 'seg', style: 'margin:8px 0' }, button(items, 'LOAD MIC CALIBRATION', call('rc.cal_open'), { cls: 'on', id: 'open' })),
      files.length ? h('div', {}, h('div', { class: 'lab' }, 'SAVED FILES'), h('div', { class: 'stack' }, files)) : h('div', { class: 'note' }, 'NO FILES YET'));
  }

  function cancelPage(items) {
    const keep = () => ctx.go('sys', 'room');
    const ok = () => { ctx.cmd('rc.cancel', {}).catch(err); ctx.go('sys', 'room'); };
    const b1 = h('button', { class: 'btn big', 'data-act': 'keep', onclick: keep }, 'KEEP GOING'), b2 = h('button', { class: 'btn big on', 'data-act': 'confirm', onclick: ok }, 'CANCEL');
    items.push({ el: b1, kind: 'press', activate: keep }, { el: b2, kind: 'press', activate: ok });
    return h('div', { class: 'confirm' }, h('div', { class: 'box' }, h('div', {}, 'CANCEL ROOM CORRECTION?'), h('div', { class: 'd', style: 'font-size:26px' }, 'THE MEASUREMENTS ARE DISCARDED · NOTHING IS CHANGED'), h('div', { class: 'seg' }, b1, b2)));
  }

  function build(items) {
    const r = R();
    if (route.sub !== 'room:cal') stopTick();
    if (route.sub === 'room' && r.step === 'idle' && r.available) watchDevs(); else stopDevs();
    if (route.sub === 'room:cancel') return cancelPage(items);
    if (route.sub === 'room:cal') return cal(items, r);
    const body = { idle, setup, measure, move, result, applied }[r.step];
    const inner = r.step === 'design' ? h('div', { class: 'center', 'data-role': 'design' }, 'DESIGNING THE CORRECTION...') : body ? body(items, r) : h('div', { class: 'center' }, 'NOT AVAILABLE');
    const back = r.step === 'applied' || r.step === 'idle' ? null : () => ctx.go('sys', 'room:cancel');
    return h('div', { class: 'scroll rcscreen', 'data-step': r.step }, subhead(ctx, items, 'SYS / ROOM CORRECTION', back || undefined),
      r.step !== 'idle' ? steps(r) : null, inner);
  }

  // BACK from the wizard while a run is in progress asks first; the encoder long-press does the same
  const parent = sub => (sub === 'room:cancel' || sub === 'room:cal' ? 'room' : sub === 'room' && wizardActive() ? 'room:cancel' : null);
  const onLong = () => {
    if (route.sub === 'room:cancel') { ctx.go('sys', 'room'); return true; }
    if (route.sub === 'room' && wizardActive()) { ctx.go('sys', 'room:cancel'); return true; }
    return false;
  };
  return { sig, build, parent, onLong, leave: () => { stopTick(); stopDevs(); } };
}
