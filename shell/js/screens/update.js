// SYS > UPDATE: version, last check, automatic updates, CHECK FOR UPDATES / UPDATE NOW, and a small SYSTEM section (REBOOT, RESTART BACKEND).
// Routes (all under tab 'sys'): 'update' is the screen, 'update:now' / 'update:reboot' / 'update:restart' are the confirm pages (like POWER DOWN).
// The backend (state.update, commands update.check / update.apply / system.reboot / system.restart) does the work; see docs/ARCHITECTURE.md.
import { store } from '../store.js';
import { h } from '../dom.js';
import { settingRow } from '../controls.js';
import { subhead } from './dsp.js';

export const isUpdate = sub => sub === 'update' || (sub || '').startsWith('update:');
const U = () => store.state?.update || { status: 'idle', current: null, current_date: null, available: null, behind: 0, last_checked: null, error: null };
const pad = n => String(n).padStart(2, '0');

export function lastChecked(u, now = new Date()) {
  if (!u.last_checked) return 'NEVER';
  const d = new Date(u.last_checked * 1000), hm = pad(d.getHours()) + ':' + pad(d.getMinutes());
  return d.toDateString() === now.toDateString() ? 'TODAY ' + hm : `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`;
}

export function statusText(u) {
  switch (u.status) {
    case 'checking': return 'CHECKING...';
    case 'available': return `UPDATE AVAILABLE: ${String(u.available || '').toUpperCase()} (${u.behind} NEW)`;
    case 'up_to_date': return 'UP TO DATE';
    case 'applying': return 'INSTALLING... THE PANEL RELOADS WHEN DONE';
    case 'failed': return 'FAILED: ' + String(u.error || 'UNKNOWN ERROR').toUpperCase();
    default: return 'NOT CHECKED YET';
  }
}

export function createUpdate(ctx, route) {
  const fail = e => ctx.toast('ERR ' + String(e.message || e).toUpperCase().slice(0, 50));
  const sig = () => JSON.stringify([route.sub, U(), store.settings.values?.system]);

  function button(items, label, act, { disabled = false, cls = '', id } = {}) {
    const b = h('button', { class: 'btn big ' + cls + (disabled ? ' dis' : ''), 'data-act': id, onclick: disabled ? null : act }, label);
    if (disabled) b.disabled = true; else items.push({ el: b, kind: 'press', activate: act });
    return b;
  }

  function confirmPage(items, title, text, label, run) {
    const cancel = () => ctx.go('sys', 'update');
    const ok = () => { run(); ctx.go('sys', 'update'); };
    const b1 = h('button', { class: 'btn big', 'data-act': 'cancel', onclick: cancel }, 'CANCEL'), b2 = h('button', { class: 'btn big on', 'data-act': 'confirm', onclick: ok }, label);
    items.push({ el: b1, kind: 'press', activate: cancel }, { el: b2, kind: 'press', activate: ok });
    return h('div', { class: 'confirm' }, h('div', { class: 'box' }, h('div', {}, title), h('div', { class: 'd', style: 'font-size:26px' }, text), h('div', { class: 'seg' }, b1, b2)));
  }

  function build(items) {
    const u = U(), busy = u.status === 'checking' || u.status === 'applying';
    switch (route.sub) {
      case 'update:now':
        return confirmPage(items, 'UPDATE NOW?', 'PLAYBACK STOPS WHILE IT INSTALLS AND THE PANEL RELOADS', 'UPDATE',
          () => ctx.cmd('update.apply', {}).then(() => ctx.toast('UPDATING...')).catch(fail));
      case 'update:reboot':
        return confirmPage(items, 'REBOOT?', 'AUDIO STOPS AND THE STREAMER RESTARTS (ABOUT A MINUTE)', 'REBOOT',
          () => { ctx.cmd('system.reboot', {}).catch(() => {}); ctx.toast('REBOOTING...'); });
      case 'update:restart':
        return confirmPage(items, 'RESTART BACKEND?', 'PLAYBACK STOPS BRIEFLY AND THE PANEL RECONNECTS', 'RESTART',
          () => { ctx.cmd('system.restart', {}).catch(() => {}); ctx.toast('RESTARTING BACKEND...'); });
      default: break;
    }
    const row = (a, b) => h('div', { class: 'row' }, h('span', {}, a), h('span', { class: 'd', style: 'padding-right:16px' }, b));
    const ver = u.current ? u.current.toUpperCase() + (u.current_date ? ' · ' + u.current_date : '') : '—';
    const auto = settingRow('system.auto_update', items);
    const check = button(items, 'CHECK FOR UPDATES', () => ctx.cmd('update.check', {}).catch(fail), { disabled: busy, id: 'check' });
    const now = button(items, 'UPDATE NOW', () => ctx.go('sys', 'update:now'), { disabled: u.status !== 'available', cls: u.status === 'available' ? 'on' : '', id: 'update-now' });
    const sys = [
      button(items, 'REBOOT', () => ctx.go('sys', 'update:reboot'), { id: 'reboot' }),
      button(items, 'RESTART BACKEND', () => ctx.go('sys', 'update:restart'), { id: 'restart' }),
    ];
    return h('div', { class: 'scroll updscreen' }, subhead(ctx, items, 'SYS / UPDATE'),
      h('div', { class: 'cols' },
        h('div', {}, h('div', { class: 'lab' }, 'VERSION'),
          h('div', { class: 'stack' }, row('INSTALLED', ver), row('LAST CHECK', lastChecked(u)), auto),
          h('div', { class: 'note' + (u.status === 'failed' ? ' bad' : ''), 'data-role': 'status' }, statusText(u))),
        h('div', {}, h('div', { class: 'lab' }, 'UPDATE'), h('div', { class: 'stack' }, check, now),
          h('div', { class: 'lab', style: 'margin-top:12px' }, 'SYSTEM'), h('div', { class: 'seg' }, ...sys))));
  }
  return { sig, build };
}
