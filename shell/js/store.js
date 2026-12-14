// Shared client state: latest snapshot, settings schema/values, link status.
export const RESTART_MAX_MS = 60000;
const subs = new Set(), evSubs = new Set();

export const store = {
  state: null,
  stateAt: 0,                       // performance.now() when state arrived
  settings: { schema: {}, values: {} },
  queues: {},                       // source -> latest queue payload ({type:"queue"} messages and queue.get replies)
  connected: false,
  // Restarting: the backend is going down on purpose (a confirmed RESTART / REBOOT), or the socket was closed from the server side or lost
  // after having been up. One state with NO LINK: linkView() says which text the banner shows. It ends when the state of the new backend has
  // arrived; if the link stays down for RESTART_MAX_MS the plain NO LINK banner takes over (the backend may be dead), and a restart that
  // never drops the link is forgotten after the same time.
  restarting: false, restartAt: 0, dropped: false,
  sub(fn) { subs.add(fn); return () => subs.delete(fn); },
  onEvent(fn) { evSubs.add(fn); },
  notify(kind) { for (const f of subs) f(kind); },
  event(name, data) { for (const f of evSubs) f(name, data || {}); },
  setState(s) {
    if (this.restarting && this.dropped && this.connected) this.restarting = false;    // the new backend answered
    this.state = s; this.stateAt = performance.now(); this.notify('state'); },
  setSettings(s) { const sch = s.schema || {};              // the backend sends config/schema.json: {schema_version, keys: {...}}
    this.settings = { schema: sch.keys || sch, values: s.values || {} }; this.notify('settings'); },
  // `rev` (backend counter, taken when the payload's computation started): a slow queue.get reply must not replace a newer broadcast
  setQueue(q) {
    if (!q || !q.source) return;
    const old = this.queues[q.source];
    if (old && old.rev != null && q.rev != null && q.rev < old.rev) return;
    this.queues[q.source] = q; this.notify('queue');
  },
  setConnected(c) {
    if (c !== this.connected) { this.connected = c; if (!c && this.restarting) this.dropped = true; this.notify('link'); }
  },
  setRestarting(on) {
    if (!on) { if (this.restarting) { this.restarting = false; this.notify('link'); } return; }
    if (this.restarting) return;
    this.restarting = true; this.restartAt = performance.now(); this.dropped = !this.connected;
    setTimeout(() => this.notify('link'), RESTART_MAX_MS + 50);                             // re-evaluate linkView() when the time is up
    this.notify('link');
  },
  /** null (link fine) | 'restarting' | 'nolink' */
  linkView() {
    const old = this.restarting && performance.now() - this.restartAt >= RESTART_MAX_MS;
    if (old && this.connected && !this.dropped) this.restarting = false;                    // asked for, never happened
    if (this.restarting && !old) return 'restarting';
    return this.connected ? null : 'nolink';
  },
  get(key) { return key.split('.').reduce((o, k) => (o == null ? undefined : o[k]), this.settings.values); },
  setLocal(key, val) {              // optimistic update before the server echoes
    const parts = key.split('.'); let o = this.settings.values;
    for (const p of parts.slice(0, -1)) o = o[p] && typeof o[p] === 'object' ? o[p] : (o[p] = {});
    o[parts.at(-1)] = val; this.notify('settings');
  },
  schemaFor(key) { return this.settings.schema[key]; },
  keys(re) { const s = this.settings.schema; return Object.keys(s).filter(k => re.test(k) && s[k].ui !== false); },
};
