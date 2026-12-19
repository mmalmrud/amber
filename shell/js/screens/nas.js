// SRC / NAS: the configured servers (status, RESCAN, REMOVE) and the ADD NAS flow. Reached from SRC > NAS LIBRARY > SETTINGS.
// Routes (all under tab 'src'): 'nas' (the list) and 'nas:+' (the add flow, steps type > server > details > pick).
//   type     SAMBA (SMB) | NFS | DLNA
//   server   the servers found on the network (nas.discover) + ENTER MANUALLY
//   details  the fields of that type (host, share/export with a PICK list, username/password for SMB), TEST and SAVE
//   pick     the shares / exports the server offers (nas.shares)
// The password lives only in the field and in the nas.test / nas.add / nas.shares arguments; the backend keeps it in its secrets store.
// docs/ARCHITECTURE.md "NAS design".
import { store } from '../store.js';
import { h } from '../dom.js';
import { focus } from '../focus.js';
import { subhead } from './dsp.js';
import { t, tr, errText, N_ } from '../i18n.js';

export const TYPES = [
  ['smb', 'SAMBA', N_('WINDOWS SHARES · SYNOLOGY · QNAP · ROUTERS · SMB')],
  ['nfs', 'NFS', N_('LINUX AND UNIX FILE SERVERS')],
  ['dlna', 'DLNA', N_('UPNP MEDIA SERVERS · MINIDLNA · PLEX · JELLYFIN')],
];
const NAME = { smb: 'SAMBA', nfs: 'NFS', dlna: 'DLNA' };
const up = s => String(s ?? '').toUpperCase();
const fail = ctx => e => ctx.note(errText(e));
const upt = s => up(tr(String(s ?? '')));                    // a text from the backend: translated, upper case
export const nasServers = s => s?.nas?.servers || [];
export const nasSummary = s => {
  const l = nasServers(s);
  if (!l.length) return t('NAS NOT CONFIGURED');
  const bad = l.filter(x => x.status !== 'ok').length;
  return (l.length === 1 ? t('{n} SERVER', { n: 1 }) : t('{n} SERVERS', { n: l.length })) + (bad ? ' · ' + t('{n} OFFLINE', { n: bad }) : s.nas.scanning ? ' · ' + t('SCANNING') : '');
};

export function createNas(ctx, route) {
  let flow = null, sheet = null, root = null, saved = 0;
  const api = { sig, build, parent, leave, sheetOpen: () => !!sheet, get flow() { return flow; }, add: () => { flow = fresh(); ctx.go('src', 'nas:+'); } };
  const inFlow = () => route.sub === 'nas:+' && flow;

  function sig() {
    const n = store.state?.nas;
    return JSON.stringify([route.sub, sheet ? 1 : 0, inFlow() ? [flow.step, flow.busy, flow.msg, flow.bad, flow.found, flow.opts, flow.tested] : null,
      n ? [n.servers, n.scanning, n.discovering] : null]);
  }
  function leave() { if (sheet) { sheet.remove(); sheet = null; } }
  // BACK (ctx.back asks): one step up inside the flow, from the first step to the list, from the list to SRC.
  function parent(sub) {
    if (sheet) { closeSheet(); return sub; }
    if (sub === 'nas:+' && flow) {
      const prev = { type: null, server: 'type', details: flow.manualOnly ? 'type' : 'server', pick: 'details' }[flow.step];
      if (flow.step === 'type' || !prev) { flow = null; return 'nas'; }
      flow.step = prev; flow.msg = ''; flow.bad = false;
      if (prev === 'server') discover();
      return sub;
    }
    flow = null;
    return null;
  }
  function build(items) {
    root = null;
    if (route.sub === 'nas:+') {
      if (!flow) flow = fresh();
      const v = flow.step === 'type' ? typeView(items) : flow.step === 'server' ? serverView(items) : flow.step === 'pick' ? pickView(items) : detailsView(items);
      return (root = v);
    }
    return (root = listView(items));
  }
  const fresh = () => ({ step: 'type', type: null, d: {}, busy: false, msg: '', bad: false, found: null, opts: null, tested: false, manualOnly: false });
  const head = (items, title, back) => subhead(ctx, items, title, back || (() => ctx.back()));
  const update = () => ctx.refresh();

  // ---------------------------------------------------------------- list
  function listView(items) {
    const n = store.state?.nas || { servers: [], scanning: false };
    const headEl = head(items, t('SRC / NAS SERVERS'), () => ctx.go('src'));
    const rows = n.servers.map(s => {
      const rescan = () => ctx.cmd('nas.rescan', { id: s.id }).catch(fail(ctx));
      const remove = () => removeSheet(s);
      const sub = [NAME[s.type], up(s.host), s.detail ? upt(s.detail) : ''].filter(Boolean).join(' · ');
      const ok = s.status === 'ok';
      const info = h('div', { class: 'oinfo' }, h('div', { class: 'nm' }, up(s.name)), h('div', { class: 'sub d' }, sub));
      const rb = h('button', { class: 'edit nb', 'data-act': 'rescan', onclick: rescan, 'aria-label': 'rescan ' + s.name }, t('RESCAN'));
      const xb = h('button', { class: 'edit nb', 'data-act': 'remove', onclick: remove, 'aria-label': 'remove ' + s.name }, t('REMOVE'));
      items.push({ el: rb, kind: 'press', activate: rescan }, { el: xb, kind: 'press', activate: remove });
      const bdg = h('span', { class: 'bdg' + (ok ? ' ok' : ''), 'data-b': 'status' }, ok ? '[X] ' + t('ONLINE') : upt(s.status));
      const row = h('div', { class: 'orow nasrow' + (ok ? '' : ' missing'), 'data-server': s.id }, info, bdg, rb, xb);
      if (!ok && s.error) info.querySelector('.sub').textContent = upt(s.error);
      return row;
    });
    const add = api.add;
    const addBtn = h('button', { class: 'btn big wide', 'data-act': 'add', onclick: add }, t('+ ADD NAS'));
    items.push({ el: addBtn, kind: 'press', activate: add });
    return h('div', { class: 'outs nasv scroll' }, headEl,
      rows.length ? h('div', { class: 'stack' }, rows) : h('div', { class: 'note', 'data-row': 'empty' }, t('NO NAS SERVERS YET · ADD ONE: SAMBA (SMB), NFS OR DLNA')),
      h('div', { class: 'gap' }, addBtn),
      n.scanning ? h('div', { class: 'note', 'data-row': 'scanning' }, t('SCANNING THE LIBRARY · NEW MUSIC SHOWS UP WHEN IT IS DONE')) : null,
      h('div', { class: 'note' }, t('SMB AND NFS SHARES ARE MOUNTED BY MPD (READ ONLY) · DLNA SERVERS ARE BROWSED OVER THE NETWORK · PASSWORDS STAY ON THIS DEVICE')));
  }

  // ---------------------------------------------------------------- add: type
  function typeView(items) {
    const rows = TYPES.map(([id, name, sub]) => {
      const go = () => { flow.type = id; flow.d = {}; flow.tested = false; flow.found = null; flow.step = 'server'; discover(); update(); };
      const b = h('button', { class: 'row tall pad ntype', 'data-type': id, onclick: go }, h('span', {}, name), h('span', { class: 'd' }, t(sub)));
      items.push({ el: b, kind: 'press', activate: go });
      return b;
    });
    return h('div', { class: 'outs osub nasv scroll' }, head(items, t('SRC / NAS / ADD')), h('div', { class: 'lab' }, t('WHAT KIND OF SERVER?')), h('div', { class: 'stack' }, rows),
      h('div', { class: 'note' }, t('NOT SURE? A NAS OR A WINDOWS/MAC SHARE IS SAMBA · LINUX EXPORTS ARE NFS · MEDIA APPS (MINIDLNA, PLEX, JELLYFIN) ARE DLNA')));
  }

  // ---------------------------------------------------------------- add: server
  async function discover() {
    const f = flow, type = f.type; f.found = null; f.msg = ''; f.bad = false;
    try {
      const r = await ctx.cmd('nas.discover', { type });
      if (flow !== f || f.type !== type) return;
      f.found = r.servers || []; if (r.message) { f.msg = tr(r.message); f.bad = true; }
    } catch (e) { if (flow !== f) return; f.found = []; f.msg = upt(e.message || e).slice(0, 60); f.bad = true; }
    update();
  }
  function serverView(items) {
    const f = flow;
    const pick = s => {
      f.d = f.type === 'dlna' ? { name: s.name, udn: s.udn, location: s.location, host: s.host } : { name: s.name, host: s.host };
      f.tested = false; f.msg = ''; f.step = 'details'; update();
    };
    const manual = () => { f.d = {}; f.tested = false; f.msg = ''; f.manual = true; f.step = 'details'; update(); };
    const rows = (f.found || []).map(s => {
      const b = h('button', { class: 'row tall pad nsrv', 'data-host': s.host, onclick: () => pick(s) }, h('span', { class: 'lbl' }, up(s.name)), h('span', { class: 'd' }, up(s.host)));
      items.push({ el: b, kind: 'press', activate: () => pick(s) });
      return b;
    });
    const mb = h('button', { class: 'row tall pad', 'data-act': 'manual', onclick: manual }, h('span', {}, t('ENTER MANUALLY')), h('span', { class: 'd' }, '>'));
    const rescan = () => { discover(); update(); };
    const rb = h('button', { class: 'btn big wide', 'data-act': 'rescan', onclick: rescan }, f.found ? t('SEARCH AGAIN') : t('SEARCHING...'));
    items.push({ el: mb, kind: 'press', activate: manual }, { el: rb, kind: 'press', activate: rescan });
    return h('div', { class: 'outs osub nasv scroll' }, head(items, `${t('SRC / NAS')} / ${NAME[f.type]}`),
      h('div', { class: 'lab' }, f.found ? (rows.length ? t('FOUND ON THE NETWORK') : t('NOTHING FOUND')) : t('LOOKING FOR SERVERS...')),
      h('div', { class: 'stack' }, rows, mb), h('div', { class: 'gap' }, rb),
      f.msg ? h('div', { class: 'note smsg' + (f.bad ? ' bad' : ''), 'data-row': 'msg' }, f.msg) : null);
  }

  // ---------------------------------------------------------------- add: details
  function fieldRow(items, key, label, o = {}) {
    const f = flow;
    const input = h('input', { class: 'sfield' + (o.upper ? ' upper' : ''), type: o.password ? 'password' : 'text', maxlength: o.max || 120, autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false',
      'aria-label': label.toLowerCase(), 'data-field': key, placeholder: o.hint || '', value: f.d[key] || '' });
    input.addEventListener('input', () => { f.d[key] = input.value; f.tested = false; if (f.msg) { f.msg = ''; f.bad = false; const m = root?.querySelector('[data-row=msg]'); if (m) m.textContent = ''; } syncButtons(); });
    input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); input.blur(); } });
    const kids = [h('span', { class: 'lbl' }, label), input];
    let pickBtn = null;
    if (o.pick) {
      const go = () => listOptions();
      pickBtn = h('button', { class: 'btn nfpick', 'data-act': 'pick', onclick: go }, t('PICK'));
      items.push({ el: pickBtn, kind: 'press', activate: go });
      input.classList.add('withpick');
    }
    const row = h('div', { class: 'row nrow', 'data-key': key }, ...kids, pickBtn);
    items.splice(items.length - (pickBtn ? 1 : 0), 0, { el: row, kind: 'press', activate: () => { input.focus(); input.select(); } });
    return row;
  }
  const payload = () => {
    const f = flow, d = f.d, o = { type: f.type, name: (d.name || '').trim() };
    if (f.type === 'dlna') return { ...o, udn: d.udn || undefined, location: (d.location || '').trim() };
    if (f.type === 'nfs') return { ...o, host: (d.host || '').trim(), path: (d.path || '').trim() };
    return { ...o, host: (d.host || '').trim(), share: (d.share || '').trim(), username: (d.username || '').trim(), password: d.password || '' };
  };
  const ready = () => {
    const p = payload();
    return p.type === 'dlna' ? !!p.location : p.type === 'nfs' ? !!(p.host && p.path) : !!(p.host && p.share);
  };
  let okBtn = null, testBtn = null;
  function syncButtons() { const r = ready(); okBtn?.classList.toggle('dis', !r); testBtn?.classList.toggle('dis', !r); }
  function say(msg, bad) { flow.msg = msg; flow.bad = !!bad; const m = root?.querySelector('[data-row=msg]'); if (m) { m.textContent = msg; m.classList.toggle('bad', !!bad); } }

  function detailsView(items) {
    const f = flow, discovered = f.type === 'dlna' && f.d.udn;
    const stack = [head(items, `${t('SRC / NAS')} / ${NAME[f.type]}`)];
    // TEST / SAVE sit ABOVE the fields (right under the header): the on-screen keyboard covers the bottom of the screen, so they are never cut off while typing.
    const test = () => testIt(), save = () => saveIt();
    testBtn = h('button', { class: 'btn big sbtn', 'data-act': 'test', onclick: test }, t('TEST'));
    okBtn = h('button', { class: 'btn big sbtn btok', 'data-act': 'save', onclick: save }, t('SAVE'));
    items.push({ el: testBtn, kind: 'press', activate: test }, { el: okBtn, kind: 'press', activate: save });
    const rows = [];
    rows.push(fieldRow(items, 'name', t('NAME'), { hint: t('OPTIONAL'), max: 32, upper: true }));
    if (f.type === 'dlna') {
      if (!discovered) rows.push(fieldRow(items, 'location', t('ADDRESS'), { hint: 'http://192.168.1.10:8200/rootDesc.xml', max: 200 }));
    } else {
      rows.push(fieldRow(items, 'host', t('HOST'), { hint: 'nas.local or 192.168.1.10', max: 120 }));
      if (f.type === 'smb') {
        rows.push(fieldRow(items, 'share', t('SHARE'), { hint: 'Music', pick: true, max: 80 }));
        rows.push(fieldRow(items, 'username', t('USERNAME'), { hint: t('EMPTY = GUEST'), max: 64 }));
        rows.push(fieldRow(items, 'password', t('PASSWORD'), { password: true, max: 128 }));
      } else rows.push(fieldRow(items, 'path', t('EXPORT'), { hint: '/export/music', pick: true, max: 200 }));
    }
    const msg = h('div', { class: 'note smsg' + (f.bad ? ' bad' : ''), 'data-row': 'msg' }, f.busy ? t('WORKING...') : f.msg);
    const note = f.type === 'smb' ? t('THE PASSWORD IS KEPT ON THIS DEVICE ONLY (A FILE ONLY THIS USER CAN READ) · A DEDICATED READ-ONLY ACCOUNT IS BEST')
      : f.type === 'nfs' ? t('THE SERVER MUST EXPORT THE FOLDER TO THIS DEVICE · IT IS MOUNTED READ ONLY') : discovered ? `${up(f.d.host)} · ${up(f.d.udn).slice(0, 40)}` : t('THE DEVICE DESCRIPTION URL OF THE MEDIA SERVER (SEE ITS ADMIN PAGE)');
    const view = h('div', { class: 'outs osub nasv scroll' }, ...stack, h('div', { class: 'sgrid nasact' }, testBtn, okBtn), msg, h('div', { class: 'stack' }, rows), h('div', { class: 'note' }, note));
    syncButtons();
    return view;
  }
  async function busy(label, fn) {
    const f = flow; if (f.busy) return;
    f.busy = true; say(label); testBtn?.classList.add('dis'); okBtn?.classList.add('dis');
    try { return await fn(); } finally { f.busy = false; if (flow === f && f.step === 'details') syncButtons(); }
  }
  const testIt = () => ready() && busy(t('TESTING...'), async () => {
    try { const r = await ctx.cmd('nas.test', payload()); flow.tested = true; say(upt(r.message || 'OK'), false); }
    catch (e) { flow.tested = false; say(upt(e.message || e).slice(0, 60), true); }
  });
  const saveIt = () => ready() && busy(t('SAVING...'), async () => {
    try {
      const r = await ctx.cmd('nas.add', payload());
      const name = up(payload().name || flow.d.host || 'NAS');
      flow = null; ctx.go('src', 'nas');
      return r;
    } catch (e) { say(upt(e.message || e).slice(0, 60), true); }
  });
  const listOptions = () => ready0() && busy(t('LISTING...'), async () => {
    const f = flow, p = payload();
    try {
      const r = await ctx.cmd('nas.shares', { type: f.type, host: p.host, username: p.username, password: p.password });
      f.opts = r || []; f.step = 'pick'; f.msg = ''; update();
    } catch (e) { say(upt(e.message || e).slice(0, 60), true); }
  });
  const ready0 = () => { if (!(flow.d.host || '').trim()) { say(t('ENTER THE HOST FIRST'), true); return false; } return true; };

  // ---------------------------------------------------------------- add: pick a share / export
  function pickView(items) {
    const f = flow;
    const rows = (f.opts || []).map(o => {
      const name = f.type === 'smb' ? o.name : o.path, sub = f.type === 'smb' ? o.comment : o.clients;
      const go = () => { f.d[f.type === 'smb' ? 'share' : 'path'] = name; f.tested = false; f.step = 'details'; update(); };
      const b = h('button', { class: 'row tall pad nopt', 'data-opt': name, onclick: go }, h('span', { class: 'lbl' }, name), h('span', { class: 'd' }, up(sub || '')));
      items.push({ el: b, kind: 'press', activate: go });
      return b;
    });
    return h('div', { class: 'outs osub nasv scroll' }, head(items, `${t('SRC / NAS')} / ${f.type === 'smb' ? t('SHARES') : t('EXPORTS')}`),
      rows.length ? h('div', { class: 'stack' }, rows) : h('div', { class: 'note', 'data-row': 'none' }, f.type === 'smb' ? t('NO SHARES LISTED · CHECK THE LOGIN OR TYPE THE SHARE NAME') : t('NO EXPORTS LISTED · TYPE THE EXPORT PATH')));
  }

  // ---------------------------------------------------------------- remove
  function removeSheet(s) {
    if (sheet) return;
    saved = focus.index();
    const go = async () => {
      try { await ctx.cmd('nas.remove', { id: s.id }); closeSheet(true); } catch (e) { closeSheet(); fail(ctx)(e); }
    };
    const cancel = () => closeSheet();
    const b1 = h('button', { class: 'btn big sbtn', 'data-act': 'cancel-remove', onclick: cancel }, t('CANCEL')), b2 = h('button', { class: 'btn big sbtn btok', 'data-act': 'confirm-remove', onclick: go }, t('REMOVE'));
    const its = [{ el: b1, kind: 'press', activate: cancel }, { el: b2, kind: 'press', activate: go }];
    const box = h('div', { class: 'sheet' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, t('REMOVE {name}?', { name: up(s.name) }))),
      h('div', { class: 'note smsg' }, t('THE MUSIC STAYS ON THE SERVER · ITS SAVED PASSWORD IS DELETED')), h('div', { class: 'sgrid' }, b1, b2));
    sheet = h('div', { class: 'sheetwrap' }, h('div', { class: 'scrim', onclick: cancel }), box);
    document.getElementById('content').append(sheet);
    focus.set(its); focus.setIndex(0); focus.show(); ctx.syncInput?.();
  }
  function closeSheet(done) {
    if (!sheet) return;
    const s = sheet; sheet = null; s.remove();
    ctx.refresh();
    if (!done) focus.setIndex(saved);
  }
  return api;
}
