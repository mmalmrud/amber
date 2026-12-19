// BLUETOOTH: pair a phone (timed pairing window), see the paired devices, connect / disconnect / forget them. Reached from SRC > BLUETOOTH.
// A sub-screen of SRC (route 'bt'). The backend keeps the window and the devices (state.bluetooth); the countdown is computed here
// from pairing.until (epoch s), so the screen needs no state message per second.
import { store } from '../store.js';
import { h, mmss } from '../dom.js';
import { focus } from '../focus.js';
import { settingRow } from '../controls.js';
import { subhead } from './dsp.js';
import { t, errText } from '../i18n.js';

export const btName = () => String(store.get('bluetooth.device_name') || 'Amber').toUpperCase();
export const btConnected = s => (s?.bluetooth?.devices || []).find(d => d.connected) || null;
export const btLeft = s => { const u = s?.bluetooth?.pairing?.until; return u ? Math.max(0, Math.ceil(u - Date.now() / 1000)) : 0; };

export function btStatus(s) {
  const b = s?.bluetooth;
  if (!b || !b.available) return t('NOT AVAILABLE');
  if (b.pairing?.active) return t('PAIRING — VISIBLE AS {name} {time}', { name: btName(), time: mmss(btLeft(s)) });
  const c = btConnected(s);
  return c ? t('CONNECTED: {name}', { name: String(c.name || c.addr).toUpperCase() }) : t('NO PHONE CONNECTED');
}

export function createBluetooth(ctx) {
  let root = null, items = null, sheet = null, statusEl = null, pairBtn = null, timer = 0, seen = null;
  const api = { build, update, sig, back, sheetOpen: () => !!sheet };
  const fail = e => (ctx.fail ? ctx.fail(e) : ctx.note(errText(e)));

  // everything that changes the layout; the countdown is not in it
  function sig() {
    const b = store.state?.bluetooth;
    return 'bt|' + JSON.stringify(b ? [b.available, b.pairing?.active, b.devices, b.connected] : null);
  }

  function back() {
    if (sheet) return closeSheet();
    ctx.go('src');
  }

  function togglePair() {
    const b = store.state?.bluetooth;
    if (!b?.available) return;                                  // the SRC row and the page already say NOT AVAILABLE
    if (b.pairing?.active) ctx.cmd('bt.pair_cancel').catch(fail);
    else ctx.cmd('bt.pair_start').catch(fail);
  }

  function build(its) {
    items = its; sheet = null;
    const s = store.state, b = s.bluetooth || { available: false, pairing: {}, devices: [] };
    pairBtn = h('button', { class: 'btn big btpair', onclick: togglePair }, '');
    statusEl = h('div', { class: 'btstatus' });
    const toSettings = () => ctx.go('src', 'bluetooth');
    const setBtn = h('button', { class: 'btn big btsettings', onclick: toSettings }, t('SETTINGS'));
    const head = subhead(ctx, items, t('SOURCE › BLUETOOTH'), () => api.back(), setBtn, pairBtn);
    items.push({ el: setBtn, kind: 'press', activate: toSettings }, { el: pairBtn, kind: 'press', activate: togglePair });

    const rows = b.devices.map(d => {
      const go = () => ctx.cmd(d.connected ? 'bt.disconnect' : 'bt.connect', { addr: d.addr }).catch(fail);
      const main = h('button', { class: 'btmain', 'data-addr': d.addr, onclick: go },
        h('span', { class: 'mk' }, d.connected ? '●' : '○'),
        h('span', { class: 'nm' }, String(d.name || d.addr).toUpperCase()),
        h('span', { class: 'rt d' }, d.connected ? t('CONNECTED · TAP TO DISCONNECT') : t('TAP TO CONNECT')));
      const forget = () => confirmForget(d);
      const fb = h('button', { class: 'btn big btforget', 'data-addr': d.addr, onclick: forget }, t('FORGET'));
      items.push({ el: main, kind: 'press', activate: go }, { el: fb, kind: 'press', activate: forget });
      return h('div', { class: 'btrow' + (d.connected ? ' conn' : '') }, main, fb);
    });
    const body = rows.length ? rows : [h('div', { class: 'bcenter' }, h('div', {}, t('NO PAIRED PHONES')), h('div', { class: 'd' }, t("TAP PAIR, THEN CHOOSE {name} IN THE PHONE'S BLUETOOTH SETTINGS", { name: btName() })))];
    root = h('div', { class: 'br btscreen' }, head, statusEl, h('div', { class: 'blist scroll' }, ...body));
    update();
    return root;
  }

  function update() {
    const s = store.state; if (!s) return;
    const b = s.bluetooth, active = !!b?.pairing?.active;
    if (statusEl) { statusEl.textContent = btStatus(s); statusEl.classList.toggle('d', !b?.available); }
    if (pairBtn) {
      pairBtn.textContent = active ? t('CANCEL') : t('PAIR');      // the countdown is in the status line only; the button stays outlined
    }
    // a phone that connects while the window is open ends it (the backend only closes it when a new pairing succeeds)
    const conn = new Set((b?.devices || []).filter(d => d.connected).map(d => d.addr));
    if (active && seen && [...conn].some(a => !seen.has(a))) ctx.cmd('bt.pair_cancel').catch(fail);
    seen = conn;
    clearTimeout(timer); timer = 0;
    if (active && root?.isConnected) timer = setTimeout(update, 1000);
  }

  function confirmForget(d) {
    if (sheet) return;
    const idx = focus.index(), its = [];
    const ok = async () => { closeSheet(); try { await ctx.cmd('bt.forget', { addr: d.addr }); } catch (e) { fail(e); } };
    const cancel = () => closeSheet();
    const b1 = h('button', { class: 'btn big sbtn', onclick: cancel }, t('CANCEL')), b2 = h('button', { class: 'btn big sbtn btok', onclick: ok }, t('FORGET'));
    its.push({ el: b1, kind: 'press', activate: cancel }, { el: b2, kind: 'press', activate: ok });
    const scrim = h('div', { class: 'scrim', onclick: cancel });
    const name = String(d.name || d.addr).toUpperCase();
    sheet = h('div', { class: 'sheetwrap' }, scrim, h('div', { class: 'sheet' }, h('div', { class: 'stitle' }, h('span', { class: 'nm' }, t('FORGET {name}?', { name }))), h('div', { class: 'sgrid' }, b1, b2)));
    sheet.idx = idx;
    root.append(sheet);
    focus.set(its); focus.setIndex(0); focus.show();
  }
  function closeSheet() {
    if (!sheet) return;
    const s = sheet; sheet = null; s.remove();
    focus.set(items); focus.setIndex(s.idx); ctx.syncInput?.();
  }
  return api;
}

// ---- BLUETOOTH settings (SRC > BLUETOOTH > SETTINGS; pairing itself is SRC > BLUETOOTH). The device name is a text row (tap: edit sheet with the on-screen keyboard).
export function bluetoothSettings(ctx, items, title = 'SRC / BLUETOOTH SETTINGS') {
  title = title === 'SRC / BLUETOOTH SETTINGS' ? t('SRC / BLUETOOTH SETTINGS') : title;
  const rows = ['bluetooth.enabled', 'bluetooth.pair_window_s', 'bluetooth.auto_source', 'bluetooth.absolute_volume'].map(k => settingRow(k, items)).filter(Boolean);
  const name = settingRow('bluetooth.device_name', items);
  const st = h('div', { class: 'row tall pad', 'data-row': 'status' }, h('span', {}, t('STATUS')), h('span', { class: 'd' }, btStatus(store.state)));
  const toPair = () => ctx.go('bt');
  const pb = h('button', { class: 'btn big btpair btsetpair', onclick: toPair }, t('PAIR'));
  items.push({ el: pb, kind: 'press', activate: toPair });
  return h('div', { class: 'scroll' }, subhead(ctx, items, title, null, pb),
    h('div', { class: 'stack' }, st, name, ...rows,
      h('div', { class: 'note' }, t('AUTO SOURCE: A PHONE THAT STARTS PLAYING TAKES OVER (LAST STARTED WINS)'))));
}
