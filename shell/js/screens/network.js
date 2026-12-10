// SYS > NETWORK: Wi-Fi and Ethernet, one tab each. Status (state, connection, signal, method, IP/prefix, gateway, DNS, MAC), CONNECT /
// DISCONNECT, IP CONFIG (DHCP or static), and for Wi-Fi: on/off, SCAN, the networks in range (tap = action sheet, password sheet for new
// secured networks). The Pi is usually administered over the network: everything that may cut the connection (DISCONNECT, FORGET of the
// active network, Wi-Fi OFF, switching network, applying an IP configuration) asks first. The backend keeps the state (state.network,
// polled every few seconds); the scan list is fetched here (net.scan) and only lives while the screen is open.
import { store } from '../store.js';
import { h } from '../dom.js';
import { focus } from '../focus.js';
import { subhead } from './dsp.js';

const up = s => String(s ?? '').toUpperCase();
const SLOW = 45000;                                              // net.connect / net.ipconfig wait for NetworkManager (up to 30 s); the link default is 8 s
const bars = sig => { const n = sig >= 75 ? 4 : sig >= 50 ? 3 : sig >= 25 ? 2 : sig > 0 ? 1 : 0; return '█'.repeat(n) + '░'.repeat(4 - n); };
const errText = e => 'ERR ' + up(e.message || e).slice(0, 50);
const RISK = 'THE PANEL AND REMOTE ACCESS MAY LOSE THE NETWORK';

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
  if (a === null) return { error: 'ADDRESS: 4 NUMBERS 0-255, E.G. 192.168.1.50' };
  const hi = a >>> 24;
  if (hi === 0 || hi === 127 || hi >= 224 || (hi === 169 && ((a >>> 16) & 255) === 254)) return { error: 'ADDRESS NOT USABLE' };
  if (!/^\d{1,2}$/.test((f.prefix || '').trim())) return { error: 'PREFIX: 1-30, E.G. 24' };
  const prefix = Number(f.prefix);
  if (prefix < 1 || prefix > 30) return { error: 'PREFIX: 1-30, E.G. 24' };
  const mask = (0xFFFFFFFF << (32 - prefix)) >>> 0, net = (a & mask) >>> 0, bc = (net | ~mask) >>> 0;
  if (a === net || a === bc) return { error: 'ADDRESS IS THE NETWORK OR BROADCAST ADDRESS' };
  let gateway = null;
  if ((f.gateway || '').trim()) {
    const g = ip4(f.gateway.trim());
    if (g === null) return { error: 'GATEWAY: 4 NUMBERS 0-255' };
    if (((g & mask) >>> 0) !== net || g === a || g === net || g === bc) return { error: 'GATEWAY MUST BE IN THE SAME SUBNET' };
    gateway = f.gateway.trim();
  }
  const dns = (f.dns || '').split(/[\s,]+/).filter(Boolean);
  if (dns.length > 3) return { error: 'AT MOST 3 DNS SERVERS' };
  if (dns.some(d => ip4(d) === null)) return { error: 'DNS: 4 NUMBERS 0-255 EACH' };
  return { method, address: f.address.trim(), prefix, gateway, dns };
}

const wifiOf = s => s?.network?.wifi || {};
const ethOf = s => s?.network?.ethernet || {};
// "MYHOME", "ETHERNET" or "OFFLINE" for the SYS menu
export function networkSummary(s = store.state) {
  const n = s?.network;
  if (!n || !n.available) return 'NOT AVAILABLE';
  if (n.wifi?.ssid) return up(n.wifi.ssid);
  return n.ethernet?.connected ? 'ETHERNET' : 'OFFLINE';
}

export function createNetwork(ctx, route) {
  let sheet = null, saved = 0, nets = [], scanning = false, scanned = false, busy = '', lastSig = '', tab = 'wifi';
  const api = { sig, build, back, leave, sheetOpen: () => !!sheet };
  const toast = m => ctx.toast(m);
  const redraw = () => { if (!sheet && route.sub === 'network') ctx.refresh(); };      // under an open sheet the screen is frozen (close() redraws)

  function sig() {
    if (sheet) return lastSig;                                   // the sheet owns the screen: nothing underneath is rebuilt while it is open
    lastSig = JSON.stringify([store.state?.network, nets, scanning, busy, tab]);
    return lastSig;
  }
  function leave() { if (sheet) { sheet.remove(); sheet = null; } nets = []; scanned = false; scanning = false; busy = ''; tab = 'wifi'; }
  function back() { if (sheet) close(); else ctx.go('sys'); }

  async function scan() {
    if (scanning || !store.state?.network?.available) return;
    scanning = true; redraw();
    try { nets = await ctx.cmd('net.scan', { rescan: true }, 15000) || []; }
    catch (e) { nets = []; toast(errText(e)); }
    scanning = false; redraw();
  }

  async function run(label, cmd, args, done) {
    busy = label; redraw();
    try { await ctx.cmd(cmd, args, SLOW); toast(done); }
    catch (e) { toast(errText(e)); }
    busy = '';
    redraw();
    if (route.sub === 'network' && tab === 'wifi' && !(cmd === 'net.wifi_enabled' && !args.on) && cmd !== 'net.ipconfig') scan();
  }

  // ---------------------------------------------------------------- screen
  function setTab(t) { tab = t; if (t === 'wifi' && !scanned) { scanned = true; if (wifiOf(store.state).enabled) setTimeout(scan, 0); } ctx.refresh(); }

  function statusGrid(rows) {
    return h('div', { class: 'netgrid' }, rows.map(([k, v]) => h('div', { class: 'netcell', 'data-k': k }, h('span', { class: 'lab' }, k), h('span', { class: 'v' }, v || '-'))));
  }
  const addr = i => (i.ip ? `${i.ip}${i.prefix ? '/' + i.prefix : ''}` : '');
  const method = i => (i.method ? up(i.method) : '');

  function build(items) {
    const s = store.state; if (!s) return h('div');
    const n = s.network || { available: false };
    const head = subhead(ctx, items, 'SYS / NETWORK', api.back);
    if (!n.available) return h('div', {}, head, h('div', { class: 'center netoff' }, h('div', {}, 'NETWORK MANAGER NOT AVAILABLE'), h('div', { class: 'd' }, 'WI-FI AND ETHERNET CANNOT BE MANAGED FROM HERE')));
    if (!scanned && tab === 'wifi') { scanned = true; if (n.wifi.enabled) setTimeout(scan, 0); }

    const tabs = h('div', { class: 'seg nettabs' }, ['wifi', 'eth'].map(t => {
      const b = h('button', { class: 'btn' + (tab === t ? ' on' : ''), 'data-tab-net': t, onclick: () => setTab(t) }, t === 'wifi' ? 'WI-FI' : 'ETHERNET');
      items.push({ el: b, kind: 'press', activate: () => setTab(t) });
      return b;
    }));
    const bar = h('div', { class: 'netbar' });
    const addBtn = (label, act, fn, on = false) => {
      const b = h('button', { class: 'btn big' + (on ? ' on' : ''), 'data-act': act, onclick: fn }, label);
      bar.append(b); items.push({ el: b, kind: 'press', activate: fn }); return b;
    };
    let body;
    if (tab === 'wifi') {
      const w = n.wifi, connected = w.state === 'connected';
      const stateTxt = !w.enabled ? 'OFF' : w.state === 'unavailable' ? 'NO ADAPTER' : up(w.state);
      const grid = statusGrid([['STATE', stateTxt], ['NETWORK', up(w.ssid || w.connection)], ['SIGNAL', w.signal != null ? `${bars(w.signal)} ${w.signal}%` : ''], ['METHOD', method(w)],
        ['IP', addr(w)], ['GATEWAY', w.gateway], ['DNS', (w.dns || []).join(' ')], ['MAC', w.mac]]);
      const toggle = () => (w.enabled ? confirmSheet('TURN WI-FI OFF?', RISK, 'WI-FI OFF', () => run('', 'net.wifi_enabled', { on: false }, 'WI-FI OFF')) : run('', 'net.wifi_enabled', { on: true }, 'WI-FI ON'));
      addBtn('WI-FI: ' + (w.enabled ? 'ON' : 'OFF'), 'wifi-toggle', toggle, w.enabled);
      addBtn(scanning ? 'SCANNING...' : 'SCAN', 'scan', scan);
      if (connected) {
        addBtn('DISCONNECT', 'wifi-disconnect', () => confirmSheet(`DISCONNECT ${up(w.ssid || w.connection)}?`, RISK, 'DISCONNECT', () => run('', 'net.disconnect', { iface: 'wifi' }, 'DISCONNECTED')));
        addBtn('IP CONFIG', 'ipconfig', () => ipSheet('wifi'));
      }
      let list;
      if (!w.enabled) list = [h('div', { class: 'bcenter' }, h('div', {}, 'WI-FI IS OFF'), h('div', { class: 'd' }, 'TURN IT ON TO SEE NETWORKS'))];
      else if (!nets.length) list = [h('div', { class: 'bcenter' }, h('div', {}, scanning ? 'SCANNING...' : 'NO NETWORKS FOUND'), h('div', { class: 'd' }, scanning ? '' : 'TAP SCAN TO TRY AGAIN'))];
      else list = nets.map(net => {
        const go = () => actionSheet(net);
        const mk = net.active ? 'CONNECTED' : busy === net.ssid ? 'CONNECTING...' : net.known ? 'SAVED' : '';
        const r = h('button', { class: 'btn netrow' + (net.active ? ' on' : ''), 'data-ssid': net.ssid, onclick: go },
          h('span', { class: 'sg' }, bars(net.signal)), h('span', { class: 'nm' }, up(net.ssid)),
          h('span', { class: 'lk', 'data-lock': net.security ? '1' : '0' }, net.security ? 'LOCK' : 'OPEN'), h('span', { class: 'rt' }, mk));
        items.push({ el: r, kind: 'press', activate: go });
        return r;
      });
      body = [grid, bar, h('div', { class: 'netlist scroll' }, ...list)];
    } else {
      const e = n.ethernet, connected = !!e.connected;
      const grid = statusGrid([['STATE', e.present === false ? 'NO PORT' : up(e.state === 'unavailable' ? 'NO CABLE' : e.state)], ['CONNECTION', up(e.connection)], ['METHOD', method(e)],
        ['IP', addr(e)], ['GATEWAY', e.gateway], ['DNS', (e.dns || []).join(' ')], ['MAC', e.mac]]);
      if (connected) {
        addBtn('DISCONNECT', 'eth-disconnect', () => confirmSheet('DISCONNECT ETHERNET?', RISK, 'DISCONNECT', () => run('', 'net.disconnect', { iface: 'ethernet' }, 'DISCONNECTED')));
      } else if (e.state === 'connecting') addBtn('CONNECTING...', 'eth-connecting', () => toast('WAITING FOR AN ADDRESS (DHCP)'));
      else addBtn('CONNECT', 'eth-connect', () => run('ethernet', 'net.connect', { iface: 'ethernet' }, 'ETHERNET CONNECTING'));
      if (e.present !== false) addBtn('IP CONFIG', 'ipconfig', () => ipSheet('ethernet'));      // also without a link: a static address is what a cable without DHCP needs
      body = [grid, bar];
    }
    return h('div', { class: 'netscreen' }, head, tabs, ...body);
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
    const cancel = btn('CANCEL', 'cancel', close), ok = btn(okLabel, 'confirm', go, 'btok');
    const box = h('div', { class: 'sheet netconfirm' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, title)),
      h('div', { class: 'note smsg' }, warn), h('div', { class: 'sgrid' }, cancel, ok));
    mount(box, 0, [{ el: cancel, kind: 'press', activate: close }, { el: ok, kind: 'press', activate: go }]);
  }

  function actionSheet(net) {
    if (sheet) return;
    const w = wifiOf(store.state), others = !!w.ssid && !net.active;
    const next = () => (net.known || !net.security ? startConnect(net, null) : passwordSheet(net));
    const connect = () => (others ? confirmSheet(`SWITCH TO ${up(net.ssid)}?`, RISK, 'SWITCH', next) : (close(), next()));
    const its = [], cells = [];
    const add = (label, act, fn, cls) => { const b = btn(label, act, fn, cls); cells.push(b); its.push({ el: b, kind: 'press', activate: fn }); };
    if (!net.active) add(net.security && !net.known ? 'CONNECT...' : 'CONNECT', 'connect', connect, 'btok');
    if (net.active) add('DISCONNECT', 'disconnect', () => confirmSheet(`DISCONNECT ${up(net.ssid)}?`, RISK, 'DISCONNECT', () => run('', 'net.disconnect', { iface: 'wifi' }, 'DISCONNECTED')), 'btok');
    if (net.known) add('FORGET', 'forget', () => {
      const doIt = () => run('', 'net.forget', { ssid: net.ssid }, 'FORGOTTEN');
      if (net.active) confirmSheet(`FORGET ${up(net.ssid)}?`, RISK, 'FORGET', doIt); else { close(); doIt(); }
    });
    const cancel = btn('CANCEL', 'cancel', close);
    cells.push(cancel); its.push({ el: cancel, kind: 'press', activate: close });
    const box = h('div', { class: 'sheet netaction' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, up(net.ssid) + (net.security ? ' · ' + up(net.security) : ' · OPEN'))),
      h('div', { class: 'sgrid' }, ...cells));
    mount(box, 0, its);
  }

  function startConnect(net, psk) {
    run(net.ssid, 'net.connect', psk ? { ssid: net.ssid, psk } : { ssid: net.ssid }, 'CONNECTED TO ' + up(net.ssid));
  }

  // new secured network: password field (the on-screen keyboard comes up with the focus). The sheet sits at the TOP so the keyboard never covers it.
  function passwordSheet(net) {
    close();
    const input = h('input', { class: 'sfield', type: 'password', maxlength: 63, autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', 'aria-label': 'wi-fi password', placeholder: 'PASSWORD' });
    const msg = h('div', { class: 'note smsg' }, '8-63 CHARACTERS');
    const cancel = btn('CANCEL', 'cancel', close);
    let shown = false;
    const show = btn('SHOW', 'show', () => { shown = !shown; input.type = shown ? 'text' : 'password'; show.textContent = shown ? 'HIDE' : 'SHOW'; input.focus(); });
    const ok = btn('CONNECT', 'connect', () => {}, 'btok');
    const submit = () => {
      const v = input.value;
      if (v.length < 8 || v.length > 63) { msg.textContent = 'PASSWORD MUST BE 8-63 CHARACTERS'; msg.classList.add('bad'); return; }
      input.blur(); close(); startConnect(net, v);
    };
    ok.onclick = submit;
    input.addEventListener('input', () => { msg.textContent = '8-63 CHARACTERS'; msg.classList.remove('bad'); });
    input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); submit(); } else if (e.key === 'Escape') { e.preventDefault(); input.blur(); close(); } });
    const box = h('div', { class: 'sheet top netpw' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, 'PASSWORD FOR ' + up(net.ssid))),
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
    const fa = field('address', 'ADDRESS', cur.ip, 'ipa'), fp = field('prefix', 'PREFIX', cur.prefix ? String(cur.prefix) : '24', 'ipp'), fg = field('gateway', 'GATEWAY', cur.gateway), fd = field('dns', 'DNS (UP TO 3)', (cur.dns || []).join(' '));
    fp.maxLength = 2; fp.inputMode = 'numeric';
    const fields = [fa, fp, fg, fd];
    const msg = h('div', { class: 'note smsg' }, '');
    const mDhcp = btn('DHCP', 'm-dhcp', () => setMethod('dhcp')), mStatic = btn('STATIC', 'm-static', () => setMethod('static'));
    const cancel = btn('CANCEL', 'cancel', close), ok = btn('APPLY', 'apply', () => {}, 'btok');
    const read = () => checkIpConfig(method, { address: fa.value, prefix: fp.value, gateway: fg.value, dns: fd.value });
    function refresh() {
      mDhcp.classList.toggle('on', method === 'dhcp'); mStatic.classList.toggle('on', method === 'static');
      fields.forEach(f => { f.disabled = method === 'dhcp'; f.classList.toggle('dis', method === 'dhcp'); });
      const r = read();
      msg.textContent = method === 'dhcp' ? 'ADDRESS, GATEWAY AND DNS COME FROM THE ROUTER' : (r.error || 'STATIC ADDRESS');
      msg.classList.toggle('bad', !!r.error && method === 'static');
    }
    function setMethod(m) { method = m; refresh(); }
    const submit = () => {
      const r = read();
      if (r.error) { msg.textContent = r.error; msg.classList.add('bad'); return; }
      fields.forEach(f => f.blur());
      const args = { iface, ...r };
      confirmSheet('APPLY IP SETTINGS?', method === 'dhcp' ? 'THE CONNECTION RESTARTS · ' + RISK
        : `A WRONG STATIC IP CAN CUT REMOTE ACCESS · ${r.address}/${r.prefix}`, 'APPLY', () => run('', 'net.ipconfig', args, 'IP SETTINGS APPLIED'));
    };
    ok.onclick = submit;
    fields.forEach(f => { f.addEventListener('input', refresh); f.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); submit(); } else if (e.key === 'Escape') { e.preventDefault(); f.blur(); close(); } }); });
    const box = h('div', { class: 'sheet top netip' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, 'IP CONFIG · ' + (iface === 'wifi' ? 'WI-FI ' + up(cur.connection || '') : 'ETHERNET'))),
      h('div', { class: 'sgrid' }, mDhcp, mStatic), h('div', { class: 'iprow' }, fa, fp), h('div', { class: 'iprow' }, fg, fd), msg, h('div', { class: 'sgrid' }, cancel, ok));
    const its = [mDhcp, mStatic].map(b => ({ el: b, kind: 'press', activate: () => b.click() }));
    fields.forEach(f => its.push({ el: f, kind: 'press', activate: () => { if (!f.disabled) f.focus(); } }));
    its.push({ el: cancel, kind: 'press', activate: close }, { el: ok, kind: 'press', activate: submit });
    mount(box, 0, its);
    refresh();
  }
  return api;
}
