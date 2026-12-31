// SYS > NETWORK: Wi-Fi and Ethernet, one tab each. Status (state, connection, signal, method, IP/prefix, gateway, DNS, MAC), CONNECT /
// DISCONNECT, IP CONFIG (DHCP or static), and for Wi-Fi: on/off, SCAN, the networks in range (tap = action sheet, password sheet for new
// secured networks). The Pi is usually administered over the network: everything that may cut the connection (DISCONNECT, FORGET of the
// active network, Wi-Fi OFF, switching network, applying an IP configuration) asks first. The backend keeps the state (state.network,
// polled every few seconds); the scan list is fetched here (net.scan) and only lives while the screen is open.
import { store } from '../store.js';
import { h } from '../dom.js';
import { confirmButtons } from '../confirm.js';
import { focus } from '../focus.js';
import { subhead } from './dsp.js';
import { t, tr, errText } from '../i18n.js';

const up = s => String(s ?? '').toUpperCase();
const SLOW = 95000;                                              // net.connect waits for NetworkManager: 30 s, and once more when that runs out (backend CONNECT_TRIES); the link default is 8 s
const pct = sig => (sig != null && sig > 0 ? sig + '%' : '');       // signal strength as plain text, never block characters
const RISK = () => t('THE PANEL AND REMOTE ACCESS MAY LOSE THE NETWORK');

// ---- IPv4 checks (the backend checks the same things again)
const ip4 = v => {
  if (!/^\d{1,3}(\.\d{1,3}){3}$/.test(v)) return null;
  if (v.split('.').some(x => x.length > 1 && x[0] === '0')) return null;      // leading zeros: the backend refuses them too
  const p = v.split('.').map(Number);
  return p.some(n => n > 255) ? null : ((p[0] * 2 ** 24) + (p[1] << 16) + (p[2] << 8) + p[3]) >>> 0;
};
// -> { error } or { method:'dhcp' } or { method:'static', address, prefix, gateway, dns }
export function checkIpConfig(method, f) {
  if (method === 'dhcp') return { method };
  const a = ip4((f.address || '').trim());
  if (a === null) return { error: t('ADDRESS: 4 NUMBERS 0-255, E.G. 192.168.1.50') };
  const hi = a >>> 24;
  if (hi === 0 || hi === 127 || hi >= 224 || (hi === 169 && ((a >>> 16) & 255) === 254)) return { error: t('ADDRESS NOT USABLE') };
  if (!/^\d{1,2}$/.test((f.prefix || '').trim())) return { error: t('PREFIX: 1-30, E.G. 24') };
  const prefix = Number(f.prefix);
  if (prefix < 1 || prefix > 30) return { error: t('PREFIX: 1-30, E.G. 24') };
  const mask = (0xFFFFFFFF << (32 - prefix)) >>> 0, net = (a & mask) >>> 0, bc = (net | ~mask) >>> 0;
  if (a === net || a === bc) return { error: t('ADDRESS IS THE NETWORK OR BROADCAST ADDRESS') };
  let gateway = null;
  if ((f.gateway || '').trim()) {
    const g = ip4(f.gateway.trim());
    if (g === null) return { error: t('GATEWAY: 4 NUMBERS 0-255') };
    if (((g & mask) >>> 0) !== net || g === a || g === net || g === bc) return { error: t('GATEWAY MUST BE IN THE SAME SUBNET') };
    gateway = f.gateway.trim();
  }
  const dns = (f.dns || '').split(/[\s,]+/).filter(Boolean);
  if (dns.length > 3) return { error: t('AT MOST 3 DNS SERVERS') };
  if (dns.some(d => ip4(d) === null)) return { error: t('DNS: 4 NUMBERS 0-255 EACH') };
  return { method, address: f.address.trim(), prefix, gateway, dns };
}

const wifiOf = s => s?.network?.wifi || {};
const ethOf = s => s?.network?.ethernet || {};
// "MYHOME", "ETHERNET" or "OFFLINE" for the SYS menu
export function networkSummary(s = store.state) {
  const n = s?.network;
  if (!n || !n.available) return t('NOT AVAILABLE');
  if (n.wifi?.ssid) return up(n.wifi.ssid);
  return n.ethernet?.connected ? t('ETHERNET') : t('OFFLINE');
}

export function createNetwork(ctx, route) {
  let sheet = null, saved = 0, nets = [], scanning = false, scanned = false, busy = '', lastSig = '', tab = 'wifi', details = false;
  const api = { sig, build, back, leave, sheetOpen: () => !!sheet };
  const say = m => ctx.note(m);
  const redraw = () => { if (!sheet && route.sub === 'network') ctx.refresh(); };      // under an open sheet the screen is frozen (close() redraws)

  function sig() {
    if (sheet) return lastSig;                                   // the sheet owns the screen: nothing underneath is rebuilt while it is open
    lastSig = JSON.stringify([store.state?.network, nets, scanning, busy, tab, details]);
    return lastSig;
  }
  function leave() { if (sheet) { sheet.remove(); sheet = null; } nets = []; scanned = false; scanning = false; busy = ''; tab = 'wifi'; details = false; }
  function back() { if (sheet) close(); else ctx.go('sys'); }

  async function scan() {
    if (scanning || !store.state?.network?.available) return;
    scanning = true; redraw();
    try { nets = await ctx.cmd('net.scan', { rescan: true }, 15000) || []; }
    catch (e) { nets = []; say(errText(e)); }
    scanning = false; redraw();
  }

  async function run(label, cmd, args, done) {
    busy = label; redraw();
    try { await ctx.cmd(cmd, args, SLOW); }
    catch (e) { say(errText(e)); }
    busy = '';
    redraw();
    if (route.sub === 'network' && tab === 'wifi' && !(cmd === 'net.wifi_enabled' && !args.on) && cmd !== 'net.ipconfig') scan();
  }

  // ---------------------------------------------------------------- screen
  function setTab(tb) { tab = tb; if (tb === 'wifi' && !scanned) { scanned = true; if (wifiOf(store.state).enabled) setTimeout(scan, 0); } ctx.refresh(); }

  function statusGrid(rows) {
    return h('div', { class: 'netgrid' }, rows.map(([k, v]) => h('div', { class: 'netcell', 'data-k': k }, h('span', { class: 'lab' }, k), h('span', { class: 'v' }, v || '-'))));
  }
  // One summary line ("CONNECTED · MYHOME · 192.168.1.50 · 82%"); the DETAILS toggle for the full key/value list is the last button of the action bar (impl-wifi), so the Wi-Fi list gets the room.
  function summary(parts) { return h('div', { class: 'netsum' }, h('span', { class: 'line' }, parts.filter(Boolean).join(' · '))); }
  function detailsBtn(items, bar) {
    const toggle = () => { details = !details; ctx.refresh(); };
    const b = h('button', { class: 'btn st' + (details ? ' is-on' : ''), 'data-act': 'details', 'aria-pressed': String(details), onclick: toggle }, t('DETAILS'));
    bar.append(b); items.push({ el: b, kind: 'press', activate: toggle });
  }
  const addr = i => (i.ip ? `${i.ip}${i.prefix ? '/' + i.prefix : ''}` : '');
  const method = i => (i.method ? t(up(i.method)) : '');

  function build(items) {
    const s = store.state; if (!s) return h('div');
    const n = s.network || { available: false };
    if (!n.available) return h('div', {}, subhead(ctx, items, t('NETWORK'), api.back), h('div', { class: 'center netoff' }, h('div', {}, t('NETWORK MANAGER NOT AVAILABLE')), h('div', { class: 'd' }, t('WI-FI AND ETHERNET CANNOT BE MANAGED FROM HERE'))));
    if (!scanned && tab === 'wifi') { scanned = true; if (n.wifi.enabled) setTimeout(scan, 0); }

    const tabItems = [];
    const tabs = h('div', { class: 'seg nettabs' }, ['wifi', 'eth'].map(tb => {
      const b = h('button', { class: 'btn' + (tab === tb ? ' on' : ''), 'data-tab-net': tb, onclick: () => setTab(tb) }, tb === 'wifi' ? t('WI-FI') : t('ETHERNET'));
      tabItems.push({ el: b, kind: 'press', activate: () => setTab(tb) });
      return b;
    }));
    const head = subhead(ctx, items, t('NETWORK'), api.back, tabs);                  // impl-wifi: the Wi-Fi / Ethernet tabs sit in the header row, the page body keeps the room
    items.push(...tabItems);                                                           // encoder order = visual order: BACK, WI-FI, ETHERNET, ...
    const bar = h('div', { class: 'netbar' }), danger = h('div', { class: 'netdanger' });       // harmless actions in the bar, DISCONNECT apart below (it asks first)
    const addBtn = (label, act, fn, on = false, into = bar) => {
      const b = h('button', { class: 'btn big' + (on ? ' st is-on' : '') + (into === danger ? ' bad' : ''), 'data-act': act, onclick: fn }, label);
      into.append(b); items.push({ el: b, kind: 'press', activate: fn }); return b;
    };
    let body;
    if (tab === 'wifi') {
      const w = n.wifi, connected = w.state === 'connected';
      const stateTxt = !w.enabled ? t('OFF') : w.state === 'unavailable' ? t('NO ADAPTER') : w.connecting ? t('CONNECTING...') : t(up(w.state));
      const grid = statusGrid([[t('STATE'), stateTxt], [t('NETWORK'), up(w.ssid || w.connection)], [t('SIGNAL'), w.signal != null ? w.signal + '%' : ''], [t('METHOD'), method(w)],
        ['IP', addr(w)], [t('GATEWAY'), w.gateway], ['DNS', (w.dns || []).join(' ')], ['MAC', w.mac]]);
      const sum = summary([stateTxt, up(w.ssid || w.connection), w.ip, w.signal != null ? w.signal + '%' : '']);
      const toggle = () => (w.enabled ? confirmSheet(t('TURN WI-FI OFF?'), RISK(), t('WI-FI OFF'), () => run('', 'net.wifi_enabled', { on: false }, 'WI-FI OFF')) : run('', 'net.wifi_enabled', { on: true }, 'WI-FI ON'));
      addBtn((w.enabled ? '[X] ' : '[ ] ') + t('WI-FI'), 'wifi-toggle', toggle, w.enabled);
      addBtn(scanning ? t('SCANNING...') : t('SCAN'), 'scan', scan);
      if (connected) addBtn(t('IP CONFIG'), 'ipconfig', () => ipSheet('wifi'));
      detailsBtn(items, bar);
      let list;
      if (!w.enabled) list = [h('div', { class: 'bcenter' }, h('div', {}, t('WI-FI IS OFF')), h('div', { class: 'd' }, t('TURN IT ON TO SEE NETWORKS')))];
      else if (!nets.length) list = [h('div', { class: 'bcenter' }, h('div', {}, scanning ? t('SCANNING...') : t('NO NETWORKS FOUND')), h('div', { class: 'd' }, scanning ? '' : t('TAP SCAN TO TRY AGAIN')))];
      else list = nets.map(net => {
        const go = () => actionSheet(net);
        const mk = net.active ? t('CONNECTED') : busy === net.ssid ? t('CONNECTING...') : net.known ? t('SAVED') : '';
        const r = h('button', { class: 'btn netrow' + (net.active ? ' act' : ''), 'data-ssid': net.ssid, onclick: go },
          h('span', { class: 'sg' }, pct(net.signal)), h('span', { class: 'nm' }, (net.active ? '> ' : '') + up(net.ssid)),
          h('span', { class: 'lk', 'data-lock': net.security ? '1' : '0' }, net.security ? t('LOCK') : t('OPEN')), h('span', { class: 'rt' }, mk));
        items.push({ el: r, kind: 'press', activate: go });
        return r;
      });
      const failed = w.error && !connected && !w.connecting
        ? h('div', { class: 'neterr note bad', 'data-err': '1' }, t('COULD NOT CONNECT TO {name}: {reason}', { name: up(w.error.ssid), reason: up(tr(w.error.reason)) })) : null;
      if (connected) addBtn(t('DISCONNECT'), 'wifi-disconnect', () => confirmSheet(t('DISCONNECT {name}?', { name: up(w.ssid || w.connection) }), RISK(), t('DISCONNECT'), () => run('', 'net.disconnect', { iface: 'wifi' }, 'DISCONNECTED')), false, danger);
      body = [sum, failed, details ? grid : null, bar, h('div', { class: 'netlist scroll' }, ...list, connected ? danger : null)];
    } else {
      const e = n.ethernet, connected = !!e.connected;
      const grid = statusGrid([[t('STATE'), e.present === false ? t('NO PORT') : t(up(e.state === 'unavailable' ? 'NO CABLE' : e.state))], [t('CONNECTION'), up(e.connection)], [t('METHOD'), method(e)],
        ['IP', addr(e)], [t('GATEWAY'), e.gateway], ['DNS', (e.dns || []).join(' ')], ['MAC', e.mac]]);
      const sum = summary([e.present === false ? t('NO PORT') : t(up(e.state === 'unavailable' ? 'NO CABLE' : e.state)), up(e.connection), e.ip]);
      if (connected) {
        // DISCONNECT goes into the danger block below the harmless actions (added after IP CONFIG)
      } else if (e.state === 'connecting') addBtn(t('CONNECTING...'), 'eth-connecting', () => {})        // impl-notes: the button itself says CONNECTING...;
      else addBtn(t('CONNECT'), 'eth-connect', () => run('ethernet', 'net.connect', { iface: 'ethernet' }, 'ETHERNET CONNECTING'));
      if (e.present !== false) addBtn(t('IP CONFIG'), 'ipconfig', () => ipSheet('ethernet'));      // also without a link: a static address is what a cable without DHCP needs
      if (connected) addBtn(t('DISCONNECT'), 'eth-disconnect', () => confirmSheet(t('DISCONNECT ETHERNET?'), RISK(), t('DISCONNECT'), () => run('', 'net.disconnect', { iface: 'ethernet' }, 'DISCONNECTED')), false, danger);
      detailsBtn(items, bar);
      body = [sum, details ? grid : null, bar, connected ? danger : null];
    }
    return h('div', { class: 'netscreen' }, head, ...body);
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
    ctx.refresh();
    focus.setIndex(saved);
  }
  const btn = (label, act, fn, cls = '') => h('button', { class: 'btn big sbtn ' + cls, 'data-act': act, onclick: fn }, label);

  // the warning sheet for everything that may cut the connection
  function confirmSheet(title, warn, okLabel, fn) {
    if (sheet) close();
    const go = () => { close(); fn(); };
    const bb = confirmButtons(t('CANCEL'), okLabel, close, go, 'cancel', 'confirm', true);
    const box = h('div', { class: 'sheet netconfirm' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, title)),
      h('div', { class: 'note smsg' }, warn), h('div', { class: 'sgrid' }, bb.no, bb.ok));
    mount(box, 0, bb.items);
  }

  function actionSheet(net) {
    if (sheet) return;
    const w = wifiOf(store.state), others = !!w.ssid && !net.active;
    const next = () => (net.known || !net.security ? startConnect(net, null) : passwordSheet(net));
    const connect = () => (others ? confirmSheet(t('SWITCH TO {name}?', { name: up(net.ssid) }), RISK(), t('SWITCH'), next) : (close(), next()));
    const its = [], cells = [];
    const add = (label, act, fn, cls) => { const b = btn(label, act, fn, cls); cells.push(b); its.push({ el: b, kind: 'press', activate: fn }); };
    if (!net.active) add(net.security && !net.known ? t('CONNECT...') : t('CONNECT'), 'connect', connect, 'btok');
    if (net.active) add(t('DISCONNECT'), 'disconnect', () => confirmSheet(t('DISCONNECT {name}?', { name: up(net.ssid) }), RISK(), t('DISCONNECT'), () => run('', 'net.disconnect', { iface: 'wifi' }, 'DISCONNECTED')), 'btok');
    if (net.known) add(t('FORGET'), 'forget', () => {
      const doIt = () => run('', 'net.forget', { ssid: net.ssid }, 'FORGOTTEN');
      if (net.active) confirmSheet(t('FORGET {name}?', { name: up(net.ssid) }), RISK(), t('FORGET'), doIt); else { close(); doIt(); }
    });
    const cancel = btn(t('CANCEL'), 'cancel', close);
    cells.push(cancel); its.push({ el: cancel, kind: 'press', activate: close });
    const box = h('div', { class: 'sheet netaction' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, up(net.ssid) + (net.security ? ' · ' + up(net.security) : ' · ' + t('OPEN')))),
      h('div', { class: 'sgrid' }, ...cells));
    mount(box, 0, its);
  }

  function startConnect(net, psk) {
    run(net.ssid, 'net.connect', psk ? { ssid: net.ssid, psk } : { ssid: net.ssid }, 'CONNECTED TO ' + up(net.ssid));
  }

  // new secured network: password field (the on-screen keyboard comes up with the focus). The sheet sits at the TOP so the keyboard never covers it.
  function passwordSheet(net) {
    close();
    const input = h('input', { class: 'sfield', type: 'password', maxlength: 63, autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', 'aria-label': 'wi-fi password', placeholder: t('PASSWORD') });
    const msg = h('div', { class: 'note smsg' }, t('8-63 CHARACTERS'));
    const cancel = btn(t('CANCEL'), 'cancel', close);
    let shown = false;
    const show = btn(t('SHOW'), 'show', () => { shown = !shown; input.type = shown ? 'text' : 'password'; show.textContent = shown ? t('HIDE') : t('SHOW'); input.focus(); });
    const ok = btn(t('CONNECT'), 'connect', () => {}, 'btok');
    const submit = () => {
      const v = input.value;
      if (v.length < 8 || v.length > 63) { msg.textContent = t('PASSWORD MUST BE 8-63 CHARACTERS'); msg.classList.add('bad'); return; }
      input.blur(); close(); startConnect(net, v);
    };
    ok.onclick = submit;
    input.addEventListener('input', () => { msg.textContent = t('8-63 CHARACTERS'); msg.classList.remove('bad'); });
    input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); submit(); } else if (e.key === 'Escape') { e.preventDefault(); input.blur(); close(); } });
    const box = h('div', { class: 'sheet top netpw' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, t('PASSWORD FOR {name}', { name: up(net.ssid) }))),
      h('div', { class: 'pwrow' }, input, show), msg, h('div', { class: 'sgrid' }, cancel, ok));
    mount(box, 1, [{ el: cancel, kind: 'press', activate: close }, { el: ok, kind: 'press', activate: submit }, { el: show, kind: 'press', activate: () => show.click() }]);
    setTimeout(() => { if (input.isConnected) input.focus(); }, 60);
  }

  // IP CONFIG: DHCP or static. The sheet sits at the top (keyboard); APPLY asks for a confirmation (a wrong static IP can cut remote access).
  function ipSheet(iface) {
    if (sheet) close();
    const cur = iface === 'wifi' ? wifiOf(store.state) : ethOf(store.state);
    let method = cur.method === 'static' ? 'static' : 'dhcp';
    const field = (name, ph, val, cls = '') => h('input', { class: 'sfield ' + cls, type: 'text', 'data-f': name, autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', 'aria-label': ph, placeholder: ph, value: val || '' });
    const fa = field('address', t('ADDRESS'), cur.ip, 'ipa'), fp = field('prefix', t('PREFIX'), cur.prefix ? String(cur.prefix) : '24', 'ipp'), fg = field('gateway', t('GATEWAY'), cur.gateway), fd = field('dns', t('DNS (UP TO 3)'), (cur.dns || []).join(' '));
    fp.maxLength = 2; fp.inputMode = 'numeric';
    const fields = [fa, fp, fg, fd];
    const msg = h('div', { class: 'note smsg' }, '');
    const mDhcp = btn('DHCP', 'm-dhcp', () => setMethod('dhcp')), mStatic = btn(t('STATIC'), 'm-static', () => setMethod('static'));
    const cancel = btn(t('CANCEL'), 'cancel', close), ok = btn(t('APPLY'), 'apply', () => {}, 'btok');
    const read = () => checkIpConfig(method, { address: fa.value, prefix: fp.value, gateway: fg.value, dns: fd.value });
    function refresh() {
      mDhcp.classList.toggle('on', method === 'dhcp'); mStatic.classList.toggle('on', method === 'static');
      fields.forEach(f => { f.disabled = method === 'dhcp'; f.classList.toggle('dis', method === 'dhcp'); });
      const r = read();
      msg.textContent = method === 'dhcp' ? t('ADDRESS, GATEWAY AND DNS COME FROM THE ROUTER') : (r.error || t('STATIC ADDRESS'));
      msg.classList.toggle('bad', !!r.error && method === 'static');
    }
    function setMethod(m) { method = m; refresh(); }
    const submit = () => {
      const r = read();
      if (r.error) { msg.textContent = r.error; msg.classList.add('bad'); return; }
      fields.forEach(f => f.blur());
      const args = { iface, ...r };
      confirmSheet(t('APPLY IP SETTINGS?'), method === 'dhcp' ? t('THE CONNECTION RESTARTS') + ' · ' + RISK()
        : t('A WRONG STATIC IP CAN CUT REMOTE ACCESS') + ` · ${r.address}/${r.prefix}`, t('APPLY'), () => run('', 'net.ipconfig', args, 'IP SETTINGS APPLIED'));
    };
    ok.onclick = submit;
    fields.forEach(f => { f.addEventListener('input', refresh); f.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); submit(); } else if (e.key === 'Escape') { e.preventDefault(); f.blur(); close(); } }); });
    const box = h('div', { class: 'sheet top netip' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, t('IP CONFIG') + ' · ' + (iface === 'wifi' ? t('WI-FI') + ' ' + up(cur.connection || '') : t('ETHERNET')))),
      h('div', { class: 'sgrid' }, mDhcp, mStatic), h('div', { class: 'iprow' }, fa, fp), h('div', { class: 'iprow' }, fg, fd), msg, h('div', { class: 'sgrid' }, cancel, ok));
    const its = [mDhcp, mStatic].map(b => ({ el: b, kind: 'press', activate: () => b.click() }));
    fields.forEach(f => its.push({ el: f, kind: 'press', activate: () => { if (!f.disabled) f.focus(); } }));
    its.push({ el: cancel, kind: 'press', activate: close }, { el: ok, kind: 'press', activate: submit });
    mount(box, 0, its);
    refresh();
  }
  return api;
}
