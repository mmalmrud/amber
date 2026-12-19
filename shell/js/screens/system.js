// SYS > SYSTEM: a very simple resource monitor (CPU, RAM, storage, uptime, version) with POWER DOWN and REBOOT at the bottom.
// Routes (tab 'sys'): 'system' is the page, 'system:reboot' and 'poweroff' are the confirm pages. The backend command system.stats is read-only.
// The page polls every 2 s while it is open (leave() stops it) and writes into the existing elements, so the knob focus never moves.
import { h } from '../dom.js';
import { subhead } from './dsp.js';
import { rebootConfirm, restartConfirm } from './update.js';
import { t } from '../i18n.js';

export const isSystem = sub => sub === 'system' || sub === 'system:reboot' || sub === 'system:restart' || sub === 'poweroff';
export const POLL_MS = 2000;

const GB = 1024 ** 3;
export function fmtBytes(n) { const g = n / GB; return g >= 100 ? Math.round(g) + ' GB' : g >= 1 ? g.toFixed(1) + ' GB' : Math.round(n / 1048576) + ' MB'; }
const used = (u, tot) => fmtBytes(u).replace(/ (GB|MB)$/, '') + ' / ' + fmtBytes(tot);
export function fmtUptime(s) {
  const pad = n => String(n).padStart(2, '0'), d = Math.floor(s / 86400), hh = Math.floor(s % 86400 / 3600), mm = Math.floor(s % 3600 / 60);
  return (d ? d + 'D ' : '') + pad(hh) + ':' + pad(mm);
}
const pct = (u, tot) => tot ? Math.round(100 * u / tot) : null;

export function createSystem(ctx, route) {
  let stats = null, timer = null, root = null, busy = false;

  const meter = (id, label) => h('div', { class: 'meter', 'data-m': id },
    h('div', { class: 'mh' }, h('span', {}, label), h('span', { class: 'd mv' }, '—')),
    h('div', { class: 'mbar' }, h('div', { class: 'mfill' })));
  const setMeter = (id, text, p) => {
    const m = root?.querySelector(`[data-m="${id}"]`); if (!m) return;
    m.querySelector('.mv').textContent = text; m.querySelector('.mfill').style.width = (p == null ? 0 : Math.max(0, Math.min(100, p))) + '%';
  };

  // The storage meters depend on the data (the data dir is listed only when it is on its own filesystem), so they are rebuilt on change.
  function paint() {
    if (!root || !stats) return;
    const s = stats;
    setMeter('cpu', s.cpu == null ? '—' : Math.round(s.cpu) + ' %' + (s.temp != null ? ' · ' + Math.round(s.temp) + ' °C' : ''), s.cpu);
    setMeter('ram', s.mem ? used(s.mem.used, s.mem.total) : '—', s.mem ? pct(s.mem.used, s.mem.total) : null);
    const box = root.querySelector('[data-role="storage"]'), key = (s.storage || []).map(d => d.name).join();
    if (box.dataset.key !== key) {
      box.dataset.key = key; box.replaceChildren(...(s.storage || []).map(d => meter('st-' + d.name, d.name === 'data' ? t('DATA') : t('ROOT'))));
    }
    for (const d of s.storage || []) setMeter('st-' + d.name, used(d.used, d.total), pct(d.used, d.total));
    root.querySelector('[data-role="uptime"]').textContent = s.uptime != null ? fmtUptime(s.uptime) : '—';
    root.querySelector('[data-role="version"]').textContent = s.version ? String(s.version).toUpperCase() : '—';
  }
  async function poll() {
    if (busy) return; busy = true;
    try { stats = await ctx.cmd('system.stats', {}); paint(); } catch (e) { /* the top bar already shows a lost link; keep the last values */ } finally { busy = false; }
  }
  function start() { if (!timer) { timer = setInterval(() => { if (!root?.isConnected) leave(); else poll(); }, POLL_MS); poll(); } }
  function leave() { if (timer) clearInterval(timer); timer = null; root = null; }

  function build(items) {
    if (route.sub === 'system:reboot') return rebootConfirm(ctx, items, 'system');
    if (route.sub === 'system:restart') return restartConfirm(ctx, items, 'system');
    if (route.sub === 'poweroff') {
      const cancel = () => ctx.go('sys', 'system'), ok = () => { ctx.cmd('system.poweroff', { confirm: true }).catch(e => ctx.fail?.(e)); ctx.go('sys', 'system'); };
      const b1 = h('button', { class: 'btn big', onclick: cancel }, t('CANCEL')), b2 = h('button', { class: 'btn big on', onclick: ok }, t('POWER OFF'));
      items.push({ el: b1, kind: 'press', activate: cancel }, { el: b2, kind: 'press', activate: ok });
      return h('div', { class: 'confirm' }, h('div', { class: 'box' }, h('div', {}, t('POWER DOWN?')), h('div', { class: 'd', style: 'font-size:var(--fs-m)' }, t('AUDIO STOPS AND THE STREAMER SHUTS DOWN')), h('div', { class: 'seg' }, b1, b2)));
    }
    const head = subhead(ctx, items, t('SYS / SYSTEM INFO'));          // built first: BACK leads the encoder ring
    const off = () => ctx.go('sys', 'poweroff'), rst = () => ctx.go('sys', 'system:restart'), reb = () => ctx.go('sys', 'system:reboot');
    const bOff = h('button', { class: 'btn big', 'data-act': 'poweroff', onclick: off }, t('POWER DOWN'));
    const bReb = h('button', { class: 'btn big', 'data-act': 'reboot', onclick: reb }, t('REBOOT'));
    const bRst = h('button', { class: 'btn big', 'data-act': 'restart', onclick: rst }, t('RESTART PLAYER'));
    items.push({ el: bRst, kind: 'press', activate: rst }, { el: bReb, kind: 'press', activate: reb }, { el: bOff, kind: 'press', activate: off });        // visual order: RESTART PLAYER, REBOOT, POWER DOWN
    const info = (label, role) => h('div', { class: 'row sysinfo' }, h('span', {}, label), h('span', { class: 'd', 'data-role': role, style: 'padding-right:16px' }, '—'));
    root = h('div', { class: 'scroll syspage' }, head,
      h('div', { class: 'cols' },
        h('div', {}, h('div', { class: 'lab' }, t('CPU & MEMORY')), h('div', { class: 'stack' }, meter('cpu', t('CPU')), meter('ram', t('RAM')))),
        h('div', {}, h('div', { class: 'lab' }, t('STORAGE')), h('div', { class: 'stack', 'data-role': 'storage' }), h('div', { class: 'stack', style: 'margin-top:8px' }, info(t('UPTIME'), 'uptime'), info(t('VERSION'), 'version')))),
      h('div', { class: 'seg syspwr' }, bRst, bReb, bOff));
    paint(); start();
    return root;
  }
  return { sig: () => route.sub, build, leave };
}
