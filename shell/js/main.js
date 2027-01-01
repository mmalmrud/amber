// Boot: link (real or mock), routing between tabs, rendering views, wiring effects and input.
import { store } from './store.js';
import { createLink } from './link.js';
import { fmtDb } from './dom.js';
import { focus } from './focus.js';
import { bindControls } from './controls.js';
import { applySettings, applyPower, fit, keepFocusVisible, motion } from './fx.js';
import { setupInput } from './input.js';
import { createNow } from './screens/now.js';
import { createSrc } from './screens/src.js';
import { createDsp } from './screens/dsp.js';
import { createSys } from './screens/sys.js';
import { createBrowse } from './screens/browse.js';
import { createQueue } from './screens/queue.js';
import { createBluetooth } from './screens/bluetooth.js';
import { btConfirm } from './screens/btconfirm.js';
import { attachBars } from './scrollbar.js';
import { t, tr, onLang, errText } from './i18n.js';
import { createWake } from './wake.js';

// A long touch must never open Chromium's context menu (kiosk panel): block it everywhere, before any other handler.
window.addEventListener('contextmenu', e => e.preventDefault(), true);

const $ = id => document.getElementById(id);
const params = new URLSearchParams(location.search);
const TABS = ['now', 'src', 'dsp', 'sys'];
const TAB_OF = { browse: 'src', bt: 'src', que: 'now' };   // browse/search and the Bluetooth screen live under SRC, the queue is a sub-screen of NOW
const route = { tab: 'now', sub: null };
const ui = { busy: false, afterBusy: null };

const link = params.get('mock') && params.get('mock') !== '0' ? (await import('./mock.js')).createMock(store) : createLink(store);
const ctx = {
  cmd: (n, a, t) => link.cmd(n, a, t),
  go, route, ui, home: () => go('now'),
  refresh: () => render(true),
  back: () => (views[route.tab]?.sheetOpen?.() && (route.tab === 'dsp' || route.tab === 'sys') ? views[route.tab].back() : route.tab === 'browse' ? views.browse.back(false) : route.tab === 'que' ? views.que.back() : route.tab === 'bt' ? views.bt.back() : route.sub ? go(route.tab, views[route.tab]?.parent?.(route.sub) ?? null) : go('now')),     // BACK: one level up (SYS > OUTPUTS > editor), else the tab's top
  longpress: () => (views[route.tab]?.onLong?.() ? null : views[route.tab]?.sheetOpen?.() && (route.tab === 'dsp' || route.tab === 'sys') ? views[route.tab].back() : route.tab === 'browse' ? views.browse.back(true) : route.tab === 'que' ? views.que.back() : route.tab === 'bt' ? views.bt.back() : route.tab === 'src' && route.sub ? go('src') : go('now')),   // encoder long-press: back inside browse/queue/SRC settings, else home
  // note(text): an ERROR state in the top bar's status area (a failed command, a backend problem). It has no timer: it stays until the user's next
  // action (any press or key) or the next screen. Not for information: say that inline where the action is (a disabled control with its reason,
  // a row subtitle, an empty-state line, a count). // impl-notes
  note: text => showNote(text),
  // fail(e): a user command failed. Shows `ERR <message>` as the same persistent error state. Silent while
  // the link is down: the NO LINK banner already says so. Use as `.catch(e => (ctx.fail || (() => {}))(e))`.
  fail: e => { if (store.connected) showNote(errText(e)); },     // impl-notes
  openQueue: () => go('que'),                     // the queue screen: a sub-screen of NOW (from NOW's QUEUE button)
  queueFrom: { tab: 'now', sub: null },          // where the queue was opened from (its BACK / encoder long-press returns there)
};
// impl-notes: the error state has no timer. It clears on the next user action (capture, so the action itself still runs) and on every screen change.
const noteEl = $('note');
function showNote(text) { noteEl.textContent = String(text || ''); noteEl.hidden = !noteEl.textContent; header(); }
function clearNote() { if (noteEl.hidden) return; noteEl.hidden = true; noteEl.textContent = ''; header(); }
for (const ev of ['pointerdown', 'keydown']) document.addEventListener(ev, clearNote, true);
// Backend notices that only repeat a state shown elsewhere (output, Bluetooth chip, sleep timer, queue count) are not shown at all.
const INFO_NOTICE = /^(HEADPHONES|SPEAKERS|SLEEP TIMER: STOPPED|(?!NO |.*\bNOT\b).+ (DIS)?CONNECTED|QUEUED \d+ OF \d+|ADDED \d+ TRACKS TO QUEUE)$/;
bindControls(ctx);
// The tabs are the head of the encoder ring (NAV mode): the item is the active tab, pushing it lets the turn cycle the tabs (kind 'edit').
focus.setTabs({ get el() { return document.querySelector('.tab.active'); }, kind: 'edit',
  step: d => { const i = TABS.indexOf(TAB_OF[route.tab] || route.tab); go(TABS[(i + Math.sign(d) + TABS.length) % TABS.length]); } });
// NAV never times out while a sheet / confirm page is open or a wizard asks for it (view.navSticky()).
focus.setSticky(() => !!document.querySelector('.sheetwrap, .confirm, .btconfirm') || !!views[route.tab]?.navSticky?.());
// impl-wake: boot + wake-from-standby animation. Off in mock mode unless ?wake=1, and with ?wake=0 (tests that drive the UI at once).
const wake = createWake({ enabled: params.get('wake') ? params.get('wake') !== '0' : !params.get('mock') || params.get('mock') === '0', onSkip: () => ctx.cmd('display.wake').catch(() => {}), holdMs: +params.get('wakehold') || undefined, revealMs: +params.get('wakereveal') || undefined, settleMs: params.get('wakesettle') ? +params.get('wakesettle') : undefined,
  log: (what, d) => { if (params.get('mock') && params.get('mock') !== '0') return; fetch('/api/log', { method: 'POST', keepalive: true, headers: { 'content-type': 'application/json' }, body: JSON.stringify({ kind: 'wake', what, ...d }) }).catch(() => {}); } });      // impl-wake-fix2: the journal shows what the kiosk saw
ctx.wake = wake;
const input = setupInput(ctx);
ctx.syncInput = () => input.sync();            // screens that fill their list after load tell the input layer to (un)grab the encoder
link.onopen = () => input.resend();
store.onEvent((name, d) => { if (name === 'notice') { if (!INFO_NOTICE.test(String(d.text || ''))) ctx.note(d.key ? t(d.key, d.params) : tr(String(d.text || ''))); } else if (name === 'volume') showVolume(); });   // impl-notes: INFO_NOTICE ones are not shown

const views = { now: createNow(ctx), src: createSrc(ctx, route), dsp: createDsp(ctx, route, ui), sys: createSys(ctx, route), browse: createBrowse(ctx), que: createQueue(ctx), bt: createBluetooth(ctx) };
let lastSig = null, lastKey = null;

function render(force) {
  if (!store.state) return;
  const v = views[route.tab], sig = route.tab + '/' + route.sub + '/' + v.sig();
  if (!force && sig === lastSig) { v.update?.(); return; }
  if (ui.busy) { ui.afterBusy = () => render(); return; }
  // Opt-in (`keepScroll()` on the view): a rebuild of the same screen (a state push changed something shown) keeps the scroll position. A view whose
  // content changes under the same tab/sub (wizard steps, search results ...) does not opt in and always starts at the top.
  const key = route.tab + '/' + route.sub, view = $('view'), keep = key === lastKey && v.keepScroll?.() ? view.querySelector('.scroll')?.scrollTop || 0 : 0;
  lastSig = sig; lastKey = key;
  const items = [], el = v.build(items);
  if (view.firstChild !== el) {
    view.replaceChildren(el);
    if (keep) { const sc = view.querySelector('.scroll'); if (sc) sc.scrollTop = keep; }
  }
  attachBars(el);
  v.update?.();
  focus.set(items); input.sync();
}
ui.afterBusy = null;
Object.defineProperty(ui, 'busy', { get() { return this._b; }, set(b) { this._b = b; if (!b && this.afterBusy) { const f = this.afterBusy; this.afterBusy = null; f(); } } });

function go(tab, sub = null) {
  const changedTab = tab !== route.tab;
  if (changedTab || sub !== route.sub) clearNote();      // impl-notes
  if (tab === 'que' && changedTab) ctx.queueFrom = { tab: route.tab, sub: route.sub };       // BACK returns to where the queue was opened from
  if (changedTab || sub !== route.sub) views[route.tab]?.leave?.();      // an open sheet does not follow to the next screen
  if (changedTab) focus.reset();
  else if (sub !== route.sub) focus.reset();
  route.tab = tab; route.sub = sub;
  const hl = TAB_OF[tab] || tab;
  document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b.dataset.tab === hl));
  placeHl();
  render(true);
  header();      // impl-nowpol: the top-bar MUTE chip depends on the tab
  if (changedTab && motion() === 'full' && document.body.dataset.power !== 'off') wipe();
}
// The tab highlight follows the active tab's real box. Tabs have one fixed width (--tab-w, wide enough for SPELAS NU), so they sit in the same place in every language.
function placeHl() {
  const b = document.querySelector('.tab.active'), hl = $('tabhl');
  if (!b) return;
  hl.style.width = b.offsetWidth + 'px'; hl.style.transform = `translateX(${b.offsetLeft - 12}px)`;
}
function wipe() {
  const w = $('wipe'), v = $('view');
  w.animate([{ transform: 'translateX(0)', opacity: 1 }, { transform: 'translateX(954px)', opacity: 1 }, { transform: 'translateX(954px)', opacity: 0 }], { duration: 280, easing: 'ease-out' });
  v.animate([{ clipPath: 'inset(0 100% 0 0)' }, { clipPath: 'inset(0 0 0 0)' }], { duration: 280, easing: 'ease-out' });
}
if (params.get('mock')) window.__amber = ctx;                    // the tests drive commands (and their error paths) through it
$('kbd').addEventListener('click', () => ctx.cmd('osk.toggle').catch(ctx.fail));
// UX2-29: KBD (TGB) exists only while a text field is on screen (search, SAVE AS, NAS wizard, Wi-Fi password ...): the corner is the status area's otherwise.
const kbdBtn = $('kbd'), syncKbd = () => { kbdBtn.hidden = !document.querySelector('#app input:not([type=hidden]), #app textarea'); };
new MutationObserver(syncKbd).observe($('app'), { childList: true, subtree: true }); syncKbd();
document.querySelectorAll('.tab').forEach(b => b.addEventListener('click', () => go(b.dataset.tab, b.dataset.tab === route.tab ? null : null)));

// Header status: while the volume changes (encoder, buttons, backend `volume` event) #st-vol shows VOL <dB> / MUTE in the top bar, in
// place, and goes away 1.5 s after the last change (no overlay, no toast).
const out = $('st-out'), stNet = $('st-net'), stBt = $('st-bt'), stPlay = $('st-play'), stVol = $('st-vol'); let volT;
function volText() { const v = store.state.volume; return v.muted ? t('MUTE') : t('VOL {db}', { db: fmtDb(v.db) }); }
function showVolume() {
  if (!store.state) return;
  stVol.hidden = false; setText(stVol, volText()); header();
  clearTimeout(volT); volT = setTimeout(() => { stVol.hidden = true; header(); }, 1500);
}
// Top bar: network (WIFI n% / ETH / OFFLINE), the connected Bluetooth device and play/pause of the current source. Volume shows here only
// briefly while it changes (#st-vol) and on the NOW screen; MUTE stays.
function netText(n) {
  if (n?.ethernet?.connected) return t('ETH');
  if (n?.wifi?.connecting) return t('WIFI CONNECTING...');
  if (n?.wifi?.state === 'connected') return n.wifi.signal == null ? t('WIFI') : t('WIFI {n}%', { n: n.wifi.signal });
  return t('OFFLINE');
}
function setText(el, s) { if (el.textContent !== s) { el.textContent = s; el.title = s; } }
// NAV / VOL chip: NAV (filled) while the knob moves the cursor; VOL for 1.5 s when it goes back to the volume.
const stMode = $('st-mode'); let modeT;
focus.onMode(m => {
  clearTimeout(modeT);
  stMode.hidden = false; stMode.dataset.mode = m; setText(stMode, t(m === 'nav' ? 'NAV' : 'VOL')); header();
  if (m === 'vol') modeT = setTimeout(() => { stMode.hidden = true; header(); }, 1500);
});
// The link banner (#nolink): NO LINK = a 28 px banner row above the view (BACK stays live, the rest dimmed); RESTARTING = the same element as a full-screen
// shield (over the tab bar too), so presses are not lost silently: a press on it only flashes it. Back to normal when the new backend's state arrives.
const linkEl = $('nolink');
linkEl.addEventListener('pointerdown', () => { if (linkEl.dataset.v === 'restarting') { linkEl.classList.add('tapped'); setTimeout(() => linkEl.classList.remove('tapped'), 250); } });
function paintLink() {
  const v = store.linkView(), key = (v || '') + ':' + document.documentElement.lang;
  linkEl.hidden = !v; linkEl.dataset.v = v || '';
  $('content').classList.toggle('nolink', !!v);
  document.body.classList.toggle('restarting', v === 'restarting');
  if (!v || linkEl.dataset.paint === key) return;
  linkEl.dataset.paint = key;
  if (v === 'nolink') linkEl.textContent = t('NO LINK TO AMBER · RETRYING');
  else {
    const b = document.createElement('b'), sp = document.createElement('span');
    b.textContent = t('RESTARTING…'); sp.textContent = t('PRESSES ARE PAUSED UNTIL AMBER IS BACK'); linkEl.replaceChildren(b, sp);
  }
}
function header() {
  const s = store.state;
  paintLink();                                                             // no link / restarting: one banner state over the dimmed, inert view (css #content.nolink)
  if (!s) return;
  $('st-clip').hidden = !s.dsp.clipped;
  const stHp = $('st-hp'); stHp.hidden = !s.output.headphones; if (s.output.headphones) setText(stHp, 'HP');     // impl-hp
  const dspDown = s.services?.camilladsp === false;                      // CamillaDSP is not reachable: the volume shown would be a guess
  $('st-dsp').hidden = !dspDown;
  $('st-mute').hidden = !s.volume.muted || dspDown || !stVol.hidden || route.tab === 'now';      // impl-nowpol: NOW has its own cue ([X] MUTE button + MUTE in the level bar); elsewhere the chip is the only one
  const showNoteNow = !noteEl.hidden;
  out.hidden = showNoteNow || !stVol.hidden || !!store.linkView();                          // without a link the status text is stale
  setText(stNet, netText(s.network));
  const bt = (s.bluetooth?.devices || []).find(d => d.connected);
  stBt.hidden = !bt; if (bt) setText(stBt, 'BT ' + String(bt.name || bt.addr).toUpperCase());
  stPlay.hidden = !s.now?.source || (!s.now.playing && !s.now.title); if (s.now?.source) setText(stPlay, s.now.playing ? '[>]' : '[||]');
  stPlay.dataset.state = s.now?.playing ? 'play' : 'pause';
  if (!stVol.hidden) setText(stVol, volText());
}

// Soloist (Spotify engine) builds expire 90 days after their build date: a chip in the top bar while fewer than 14 days are left or the
// last update check failed (details in SRC > SPOTIFY > SETTINGS).
function engineWarning(s) {
  const e = s.spotify?.engine, on = e && e.enabled && e.installed && e.warn;
  const chip = $('st-engine'); chip.hidden = !on;
  if (on) setText(chip, e.warn === 'expiring' ? (e.days_left < 0 ? t('ENGINE EXPIRED') : t('ENGINE {n}D', { n: e.days_left })) : t('ENGINE CHECK FAILED'));
}

// A language change re-renders everything that is on screen (tabs and chips from index.html are refreshed by i18n.js itself).
onLang(() => { btConfirm.relang(); placeHl(); if (stMode.dataset.mode) setText(stMode, t(stMode.dataset.mode === 'nav' ? 'NAV' : 'VOL')); if (!store.state) return; header(); engineWarning(store.state); if (!stVol.hidden) setText(stVol, volText()); render(true); });
// impl-wake-fix3: at boot and on every standby entry / wake nothing on screen may look selected: no encoder cursor (NAV ends, the turn is volume
// again) and no stuck pressed box (a touch whose pointerup never arrived while the panel was off).
let lastStandby = null;
function quietCursor(s) {
  if (lastStandby === !!s.standby) return;
  lastStandby = !!s.standby;
  focus.hide(); document.activeElement?.blur?.();
  document.querySelectorAll('.pressed').forEach(e => e.classList.remove('pressed'));
}
let started = false;
store.sub(kind => {
  if (kind === 'settings') { applySettings(); wake.settings(); }
  if (kind === 'state') { applyPower(); if (store.state) { wake.onState(store.state); quietCursor(store.state); } }
  header();
  const s = store.state; if (!s) return;
  if (kind === 'state') {
    btConfirm.sync(s, ctx);                                            // a phone is pairing: the passkey prompt on top of every screen
    reloadOnNewVersion(s.version);
    engineWarning(s);
    // impl-hp: plugging in never moves the user (a persistent chip in the top bar and a HEADPHONES entry on DSP show it); unplugging only
    // closes the headphone page when it is the one on screen.
    if (route.tab === 'dsp' && route.sub === 'headphones' && !s.output.headphones) go('dsp');
    if (route.sub === 'crossover' && s.output.mode === 'sub_off') go('dsp');
  }
  if (!started) { started = true; go(route.tab); signalReady(); wake.ready(); } else render();
});
// First render done: tell the boot watchdog (index.html) and, once the frame is painted, the backend (which makes the sway window
// visible: it starts at opacity 0 so Chromium's blank first frame is never shown). Falls back to a timer when no frame callback comes.
function signalReady() {
  let sent = false;
  const fire = () => { if (sent) return; sent = true; ctx.cmd('shell.ready').catch(() => {}).then(() => wake.revealed()); };      // impl-wake-fix: the window is visible once this is answered
  window.__amberBootReady?.();
  requestAnimationFrame(() => requestAnimationFrame(fire));
  setTimeout(fire, 500);
}
// A deploy restarts the backend with a new version: reload once so the page picks up the new files (no loops: once per version).
let seenVersion = null;
function reloadOnNewVersion(v) {
  if (!v || v === 'dev') return;
  let first = null;
  try { first = sessionStorage.getItem('amber.version'); } catch { /* storage blocked */ }
  if (first === null && seenVersion === null) { seenVersion = v; try { sessionStorage.setItem('amber.version', v); } catch { /* ignore */ } return; }
  const known = first ?? seenVersion;
  if (v === known) return;
  try { sessionStorage.setItem('amber.version', v); } catch { /* ignore */ }
  if (seenVersion === v) return;                                  // storage unavailable: already reloaded for this version in this page
  seenVersion = v;
  location.reload();
}
addEventListener('resize', fit); fit();
addEventListener('focusin', () => setTimeout(keepFocusVisible, 0));       // the keyboard may still be sliding in: also on every resize
window.visualViewport?.addEventListener('resize', keepFocusVisible);
applySettings();
wake.play({ wait: true });         // impl-wake: first load (its clock starts when the window is revealed)
link.start();
