// Boot: link (real or mock), routing between tabs, rendering views, wiring effects and input.
import { store } from './store.js';
import { createLink } from './link.js';
import { fmtDb, h } from './dom.js';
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
import { attachBars } from './scrollbar.js';

const $ = id => document.getElementById(id);
const params = new URLSearchParams(location.search);
const TABS = ['now', 'src', 'dsp', 'sys'];
const TAB_PITCH = 136;                                  // 128 px tab + 8 px gap
const TAB_OF = { browse: 'src', bt: 'src', que: 'now' };   // browse/search and the Bluetooth screen live under SRC, the queue is a sub-screen of NOW
const route = { tab: 'now', sub: null };
const ui = { busy: false, afterBusy: null };

const link = params.get('mock') && params.get('mock') !== '0' ? (await import('./mock.js')).createMock(store) : createLink(store);
const toastEl = $('toast'); let toastT;
const ctx = {
  cmd: (n, a, t) => link.cmd(n, a, t),
  go, route, home: () => go('now'),
  refresh: () => render(true),
  back: () => (views[route.tab]?.sheetOpen?.() && (route.tab === 'dsp' || route.tab === 'sys') ? views[route.tab].back() : route.tab === 'browse' ? views.browse.back(false) : route.tab === 'que' ? views.que.back() : route.tab === 'bt' ? views.bt.back() : route.sub ? go(route.tab, views[route.tab]?.parent?.(route.sub) ?? null) : go('now')),     // BACK: one level up (SYS > OUTPUTS > editor), else the tab's top
  longpress: () => (views[route.tab]?.onLong?.() ? null : views[route.tab]?.sheetOpen?.() && (route.tab === 'dsp' || route.tab === 'sys') ? views[route.tab].back() : route.tab === 'browse' ? views.browse.back(true) : route.tab === 'que' ? views.que.back() : route.tab === 'bt' ? views.bt.back() : route.tab === 'src' && route.sub ? go('src') : go('now')),   // encoder long-press: back inside browse/queue/SRC settings, else home
  // toast(text[, {label, fn}]): with an action the toast has a 64 px button (e.g. VIEW QUEUE) and stays 4.5 s
  toast(text, action) { showToast(text, action, action ? 4500 : 2000); },
  // warn(text, label, key): a toast that stays until its DISMISS button is pressed (once per `key` and day; see engineWarning)
  warn(text, label, key) { warning = { text, label, key }; showWarning(); },
  openQueue: () => go('que'),                     // the queue screen: a sub-screen of NOW (from NOW's QUEUE button or a browse toast)
  queueFrom: { tab: 'now', sub: null },          // where the queue was opened from (its BACK / encoder long-press returns there)
};
let warning = null;
function hideToast() { toastEl.classList.remove('show', 'act', 'sticky'); }
function showToast(text, action, ms, sticky) {
  toastEl.replaceChildren(h('span', {}, text));
  toastEl.classList.toggle('act', !!action); toastEl.classList.toggle('sticky', !!sticky);
  if (action) toastEl.append(h('button', { class: 'btn big tbtn', onclick: () => { hideToast(); action.fn(); } }, action.label));
  toastEl.classList.add('show'); clearTimeout(toastT);
  if (!sticky) toastT = setTimeout(() => { hideToast(); showWarning(); }, ms);      // a pending warning comes back after a short toast
}
function showWarning() {
  if (!warning) return;
  const w = warning;
  showToast(w.text, { label: w.label || 'DISMISS', fn: () => { if (warning === w) warning = null; try { localStorage.setItem('amber.warn.' + w.key, new Date().toDateString()); } catch { /* storage blocked */ } } }, 0, true);
}
bindControls(ctx);
const input = setupInput(ctx);
ctx.syncInput = () => input.sync();            // screens that fill their list after load tell the input layer to (un)grab the encoder
link.onopen = () => input.resend();
store.onEvent((name, d) => { if (name === 'toast') ctx.toast(String(d.text || '')); else if (name === 'volume') showVolume(); });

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
  if (tab === 'que' && changedTab) ctx.queueFrom = { tab: route.tab, sub: route.sub };       // BACK returns to where the queue was opened from
  if (changedTab || sub !== route.sub) views[route.tab]?.leave?.();      // an open sheet does not follow to the next screen
  if (changedTab) focus.reset();
  else if (sub !== route.sub) focus.reset();
  route.tab = tab; route.sub = sub;
  const hl = TAB_OF[tab] || tab;
  $('tabhl').style.transform = `translateX(${TABS.indexOf(hl) * TAB_PITCH}px)`;
  document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b.dataset.tab === hl));
  render(true);
  if (changedTab && motion() === 'full' && document.body.dataset.power !== 'off') wipe();
}
function wipe() {
  const w = $('wipe'), v = $('view');
  w.animate([{ transform: 'translateX(0)', opacity: 1 }, { transform: 'translateX(954px)', opacity: 1 }, { transform: 'translateX(954px)', opacity: 0 }], { duration: 280, easing: 'ease-out' });
  v.animate([{ clipPath: 'inset(0 100% 0 0)' }, { clipPath: 'inset(0 0 0 0)' }], { duration: 280, easing: 'ease-out' });
}
$('kbd').addEventListener('click', () => ctx.cmd('osk.toggle').catch(() => {}));
document.querySelectorAll('.tab').forEach(b => b.addEventListener('click', () => go(b.dataset.tab, b.dataset.tab === route.tab ? null : null)));

// Header status + volume overlay
const out = $('st-out'), stLabel = $('st-label'), stVol = $('st-vol'), volEl = $('vol'); let volT;
const volPct = () => { const v = store.state.volume; return Math.round((v.db - v.min_db) / (v.max_db - v.min_db) * 100); };
function volText() { const v = store.state.volume; return v.muted ? 'MUTE' : `VOL [${'█'.repeat(Math.round(volPct() / 100 * 12)).padEnd(12, '░')}] ${fmtDb(v.db)}`; }
function showVolume() {
  if (!store.state) return;
  volEl.textContent = volText(); volEl.classList.add('show');
  clearTimeout(volT); volT = setTimeout(() => volEl.classList.remove('show'), 1500);
}
function header() {
  const s = store.state;
  $('st-link').hidden = store.connected;
  if (!s) return;
  $('st-clip').hidden = !s.dsp.clipped;
  const dspDown = s.services?.camilladsp === false;                      // CamillaDSP is not reachable: the volume shown would be a guess
  $('st-dsp').hidden = !dspDown; out.hidden = dspDown || !store.connected;      // without a link the output/volume text is stale
  const label = s.output.headphones ? 'HEADPHONES' : s.output.label, vol = ` · ${s.volume.muted ? 'MUTE' : 'VOL ' + fmtDb(s.volume.db)}`;
  if (stLabel.textContent !== label) { stLabel.textContent = label; stLabel.title = label; }
  if (stVol.textContent !== vol) stVol.textContent = vol;
  if (volEl.classList.contains('show')) volEl.textContent = volText();
}

// Soloist (Spotify engine) builds expire 90 days after their build date: warn when < 14 days are left or the last update check failed.
// Dismissed warnings stay away for the rest of the day (localStorage); a changed condition shows again.
function engineWarning(s) {
  const e = s.spotify?.engine, key = e && e.enabled && e.installed && e.warn ? 'engine-' + e.warn : null;
  if (!key) { if (warning?.key.startsWith('engine-')) { warning = null; hideToast(); } return; }
  let dismissed = false;
  try { dismissed = localStorage.getItem('amber.warn.' + key) === new Date().toDateString(); } catch { /* storage blocked */ }
  if (dismissed || (warning && warning.key === key)) return;
  const d = e.days_left;
  ctx.warn(e.warn === 'expiring' ? (d < 0 ? 'SPOTIFY ENGINE EXPIRED' : `SPOTIFY ENGINE EXPIRES IN ${d} DAY${d === 1 ? '' : 'S'}`) : 'SPOTIFY ENGINE UPDATE CHECK FAILED', 'DISMISS', key);
}

let hp = null, started = false;
store.sub(kind => {
  if (kind === 'settings') applySettings();
  if (kind === 'state') applyPower();
  header();
  const s = store.state; if (!s) return;
  if (kind === 'state') {
    reloadOnNewVersion(s.version);
    engineWarning(s);
    if (hp !== null && s.output.headphones !== hp) {                  // plug/unplug: show or leave the HEADPHONES screen
      if (s.output.headphones) route.tab === 'dsp' && !route.sub ? render(true) : go('dsp');
      else if (route.tab === 'dsp') go('now');
    } else if (hp === null && s.output.headphones) go('dsp');
    hp = s.output.headphones;
    if (route.sub === 'crossover' && s.output.mode === 'sub_off') go('dsp');
  }
  if (!started) { started = true; go(route.tab); } else render();
});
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
link.start();
