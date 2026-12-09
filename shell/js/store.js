// Shared client state: latest snapshot, settings schema/values, link status.
const subs = new Set(), evSubs = new Set();

export const store = {
  state: null,
  stateAt: 0,                       // performance.now() when state arrived
  settings: { schema: {}, values: {} },
  queues: {},                       // source -> latest queue payload ({type:"queue"} messages and queue.get replies)
  connected: false,
  sub(fn) { subs.add(fn); return () => subs.delete(fn); },
  onEvent(fn) { evSubs.add(fn); },
  notify(kind) { for (const f of subs) f(kind); },
  event(name, data) { for (const f of evSubs) f(name, data || {}); },
  setState(s) { this.state = s; this.stateAt = performance.now(); this.notify('state'); },
  setSettings(s) { const sch = s.schema || {};              // the backend sends config/schema.json: {schema_version, keys: {...}}
    this.settings = { schema: sch.keys || sch, values: s.values || {} }; this.notify('settings'); },
  // `rev` (backend counter, taken when the payload's computation started): a slow queue.get reply must not replace a newer broadcast
  setQueue(q) {
    if (!q || !q.source) return;
    const old = this.queues[q.source];
    if (old && old.rev != null && q.rev != null && q.rev < old.rev) return;
    this.queues[q.source] = q; this.notify('queue');
  },
  setConnected(c) { if (c !== this.connected) { this.connected = c; this.notify('link'); } },
  get(key) { return key.split('.').reduce((o, k) => (o == null ? undefined : o[k]), this.settings.values); },
  setLocal(key, val) {              // optimistic update before the server echoes
    const parts = key.split('.'); let o = this.settings.values;
    for (const p of parts.slice(0, -1)) o = o[p] && typeof o[p] === 'object' ? o[p] : (o[p] = {});
    o[parts.at(-1)] = val; this.notify('settings');
  },
  schemaFor(key) { return this.settings.schema[key]; },
  keys(re) { const s = this.settings.schema; return Object.keys(s).filter(k => re.test(k) && s[k].ui !== false); },
};
