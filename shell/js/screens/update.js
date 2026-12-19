// SYS > UPDATE: one page. A single CHECK FOR UPDATES checks both parts (update.check + update.os_check); two sections, AMBER and OPERATING SYSTEM,
// each with its own status and install action (UPDATE AMBER / INSTALL OS UPDATES), both behind confirm pages ('update:now', 'update:os-install').
// A needed reboot links to SYS > SYSTEM INFO, where REBOOT, RESTART PLAYER and POWER DOWN live (confirm helpers exported below).
import { store } from '../store.js';
import { h } from '../dom.js';
import { settingRow } from '../controls.js';
import { subhead } from './dsp.js';
import { t, tr, errText } from '../i18n.js';

export const isUpdate = sub => sub === 'update' || (sub || '').startsWith('update:');
const U = () => store.state?.update || { status: 'idle', current: null, current_date: null, available: null, behind: 0, last_checked: null, error: null };
const OS0 = { status: 'idle', checked_at: null, security: 0, other: 0, held: [], held_n: 0, total: 0, reboot_required: false, error: null, last_install: null };
export const osOf = u => ({ ...OS0, ...(u?.os || {}) });
const pad = n => String(n).padStart(2, '0');

// A confirm page (title, text, CANCEL and a confirming button); both buttons go back to `back`. Shared with SYS > SYSTEM (REBOOT there).
export function confirmPage(ctx, items, back, title, text, label, run) {
  const cancel = () => ctx.go('sys', back);
  const ok = () => { run(); ctx.go('sys', back); };
  const b1 = h('button', { class: 'btn big', 'data-act': 'cancel', onclick: cancel }, t('CANCEL')), b2 = h('button', { class: 'btn big on', 'data-act': 'confirm', onclick: ok }, label);
  items.push({ el: b1, kind: 'press', activate: cancel }, { el: b2, kind: 'press', activate: ok });
  return h('div', { class: 'confirm' }, h('div', { class: 'box' }, h('div', {}, title), h('div', { class: 'd', style: 'font-size:var(--fs-m)' }, text), h('div', { class: 'seg' }, b1, b2)));
}
export const rebootConfirm = (ctx, items, back) => confirmPage(ctx, items, back, t('REBOOT?'), t('AUDIO STOPS AND THE STREAMER RESTARTS (ABOUT A MINUTE)'), t('REBOOT'),
  () => { store.setRestarting(true); ctx.cmd('system.reboot', {}).catch(e => { store.setRestarting(false); ctx.fail?.(e); }); });

export const restartConfirm = (ctx, items, back) => confirmPage(ctx, items, back, t('RESTART PLAYER?'), t('PLAYBACK STOPS BRIEFLY AND THE PANEL RECONNECTS'), t('RESTART'),
  () => { store.setRestarting(true); ctx.cmd('system.restart', {}).catch(e => { store.setRestarting(false); ctx.fail?.(e); }); });

export function lastChecked(u, now = new Date()) {
  if (!u.last_checked) return t('NEVER');
  const d = new Date(u.last_checked * 1000), hm = pad(d.getHours()) + ':' + pad(d.getMinutes());
  return d.toDateString() === now.toDateString() ? t('TODAY') + ' ' + hm : `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`;
}

// OS part of SYS > UPDATE (apt packages and firmware; backend/osupdates.py): what waits, check, install everything, reboot when needed.
export function osStatus(o) {
  switch (o.status) {
    case 'checking': return t('CHECKING...');
    case 'applying': return t('INSTALLING OS UPDATES... THIS CAN TAKE SEVERAL MINUTES');
    case 'failed': return t('FAILED: {why}', { why: tr(String(o.error || 'UNKNOWN ERROR')).toUpperCase() });
    default: return o.total ? t('{n} OS UPDATES WAITING', { n: o.total }) : o.checked_at ? t('OS IS UP TO DATE') : t('NOT CHECKED YET');
  }
}
function installNote(li, now) {
  if (!li) return null;
  const when = lastChecked({ last_checked: li.at }, now);
  if (!li.ok) return t('LAST INSTALL FAILED: {why}', { why: tr(String(li.error || 'UNKNOWN ERROR')).toUpperCase() });
  return t(li.auto ? 'LAST INSTALL: {when} · {n} PACKAGES (NIGHTLY SECURITY)' : 'LAST INSTALL: {when} · {n} PACKAGES', { when, n: li.n });
}

export function statusText(u) {
  switch (u.status) {
    case 'checking': return t('CHECKING...');
    case 'available': return t('UPDATE AVAILABLE: {version} ({n} NEW)', { version: String(u.available || '').toUpperCase(), n: u.behind });
    case 'up_to_date': return t('UP TO DATE');
    case 'applying': return t('INSTALLING... THE PANEL RELOADS WHEN DONE');
    case 'failed': return t('FAILED: {why}', { why: tr(String(u.error || 'UNKNOWN ERROR')).toUpperCase() });
    default: return t('NOT CHECKED YET');
  }
}

export function createUpdate(ctx, route) {
  const fail = e => ctx.note(errText(e));
  const sig = () => JSON.stringify([route.sub, U(), store.settings.values?.system]);

  function button(items, label, act, { disabled = false, cls = '', id } = {}) {
    const b = h('button', { class: 'btn big ' + cls + (disabled ? ' dis' : ''), 'data-act': id, onclick: disabled ? null : act }, label);
    if (disabled) b.disabled = true; else items.push({ el: b, kind: 'press', activate: act });
    return b;
  }

  const confirmUpd = (items, title, text, label, run) => confirmPage(ctx, items, 'update', title, text, label, run);

  function build(items) {
    const u = U(), o = osOf(u), busy = u.status === 'checking' || u.status === 'applying' || o.status === 'checking' || o.status === 'applying';
    switch (route.sub) {
      case 'update:now':
        return confirmUpd(items, t('UPDATE AMBER?'), t('PLAYBACK STOPS WHILE IT INSTALLS AND THE PANEL RELOADS'), t('UPDATE'),
          () => ctx.cmd('update.apply', {}).catch(fail));
      case 'update:os-install':
        return confirmUpd(items, t('INSTALL OS UPDATES?'),
          o.held_n ? t('INSTALLS ALL {n}, ALSO {h} HELD-BACK PACKAGES (KERNEL, FIRMWARE, AUDIO) THAT CAN CHANGE THE SOUND AND MAY NEED A REBOOT', { n: o.total, h: o.held_n })
                   : t('INSTALLS {n} UPDATES · NO REBOOT UNLESS IT SAYS SO AFTERWARDS', { n: o.total }),
          t('INSTALL'), () => ctx.cmd('update.os_install', {}).catch(fail));
      default: break;
    }
    const head = subhead(ctx, items, t('SYS / UPDATE'));            // built first: BACK leads the encoder ring
    const checkedAt = Math.max(u.last_checked || 0, o.checked_at || 0) || null;
    const ver = u.current ? u.current.toUpperCase() + (u.current_date ? ' · ' + u.current_date : '') : '—';
    const auto = settingRow('system.auto_update', items);
    // ONE check for both parts; each part below has its own status and install action.
    const check = button(items, t('CHECK FOR UPDATES'), () => Promise.all([ctx.cmd('update.check', {}), ctx.cmd('update.os_check', {})].map(p => p.catch(fail))), { disabled: busy, id: 'check' });
    const now = button(items, t('UPDATE AMBER'), () => ctx.go('sys', 'update:now'), { disabled: busy || u.status !== 'available', cls: u.status === 'available' && !busy ? 'on' : '', id: 'update-now' });
    const inst = button(items, t('INSTALL OS UPDATES'), () => ctx.go('sys', 'update:os-install'), { disabled: busy || !o.total, cls: o.total && !busy && !(u.status === 'available') ? 'on' : '', id: 'os-install' });
    const li = installNote(o.last_install, new Date());
    const goSys = o.reboot_required ? button(items, t('REBOOT: SYSTEM INFO >'), () => ctx.go('sys', 'system'), { id: 'os-reboot' }) : null;
    return h('div', { class: 'scroll updscreen' }, head,
      h('div', { class: 'updtop' }, check, h('span', { class: 'd', 'data-role': 'last-check' }, t('LAST CHECK') + ': ' + lastChecked({ last_checked: checkedAt }))),
      h('div', { class: 'cols' },
        h('div', {}, h('div', { class: 'lab' }, t('AMBER')),
          h('div', { class: 'flat' }, t('INSTALLED') + ': ' + ver),
          h('div', { class: 'note' + (u.status === 'failed' ? ' bad' : ''), 'data-role': 'status' }, statusText(u)),
          u.status === 'available' && u.changelog?.length ? h('div', { class: 'note chlog', 'data-role': 'changelog' }, t('NEW: {list}', { list: u.changelog.map(x => String(x).toUpperCase()).join(' · ') })) : null,
          h('div', { class: 'stack', style: 'margin-top:6px' }, now)),
        h('div', {}, h('div', { class: 'lab' }, t('OPERATING SYSTEM')),
          h('div', { class: 'flat', 'data-role': 'os-counts' }, [t('SECURITY') + ' ' + o.security, t('OTHER') + ' ' + o.other, t('HELD BACK') + ' ' + o.held_n].join(' · ')),
          h('div', { class: 'note' + (o.status === 'failed' ? ' bad' : ''), 'data-role': 'os-status' }, osStatus(o)),
          o.reboot_required ? h('div', { class: 'note bad', 'data-role': 'os-reboot-note' }, t('A REBOOT IS NEEDED TO FINISH THE UPDATES')) : null,
          li ? h('div', { class: 'note' + (o.last_install?.ok ? '' : ' bad'), 'data-role': 'os-last' }, li) : null,
          o.held_n ? h('div', { class: 'note chlog', 'data-role': 'os-held' }, t('HELD BACK FROM THE NIGHTLY JOB (MAY NEED A REBOOT, CAN CHANGE THE SOUND): {list}', { list: o.held.map(x => String(x).toUpperCase()).join(' · ') })) : null,
          h('div', { class: 'stack', style: 'margin-top:6px' }, inst, goSys))),
      h('div', { class: 'stack', style: 'margin-top:8px' }, auto),
      h('div', { class: 'note' }, t('SECURITY UPDATES INSTALL BY THEMSELVES AT NIGHT WHILE AMBER IS IDLE · THE REST IS INSTALLED HERE')));
  }
  return { sig, build };
}
