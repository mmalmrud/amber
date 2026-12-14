// What did not answer, in plain words, for a command that got no reply in time. The result is an English template key (translated by t()).
export function timeoutKey(cmd, args = {}) {
  const c = String(cmd || ''), src = String(args.source || ''), path = String(args.path || '');
  if (/^nas\./.test(c) || src === 'nas' || /^nas:/.test(path)) return 'NAS DID NOT ANSWER';
  if (src === 'youtube' || /^youtube:/.test(path) || /^youtube\./.test(c)) return 'YOUTUBE DID NOT ANSWER';
  if (/^spotify\./.test(c) || /^browse\./.test(c)) return 'SPOTIFY DID NOT ANSWER';
  if (/^net\./.test(c)) return 'NETWORK DID NOT ANSWER';
  if (/^bt\./.test(c)) return 'BLUETOOTH DID NOT ANSWER';
  return 'AMBER DID NOT ANSWER IN TIME';
}

// WebSocket link with reconnect/backoff. cmd() resolves with the reply result.
export function createLink(store) {
  let ws, nextId = 1, delay = 500;
  const pending = new Map();

  function connect() {
    ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
    ws.onopen = () => { delay = 500; store.setConnected(true); link.onopen?.(); };
    ws.onmessage = ev => {
      let m; try { m = JSON.parse(ev.data); } catch { return; }
      if (m.type === 'state') store.setState(m.data);
      else if (m.type === 'settings') store.setSettings(m.data);
      else if (m.type === 'queue') store.setQueue(m.data);
      else if (m.type === 'event') store.event(m.name, m.data);
      else if (m.type === 'reply') {
        const p = pending.get(m.id); if (!p) return; pending.delete(m.id);
        m.ok ? p.res(m.result) : p.rej(Object.assign(new Error(m.error || 'error'), { key: m.key, params: m.params }));
      }
    };
    ws.onclose = () => {
      if (store.connected) store.setRestarting(true);                       // a link that was up and is gone: the backend restarts (the server closes with 1001 first)
      store.setConnected(false);
      for (const p of pending.values()) p.rej(new Error('no link'));
      pending.clear();
      setTimeout(connect, delay); delay = Math.min(delay * 1.7, 5000);
    };
    ws.onerror = () => ws.close();
  }
  const link = {
    onopen: null,
    start: connect,
    cmd(cmd, args = {}, timeout = 8000) {
      return new Promise((res, rej) => {
        if (!ws || ws.readyState !== 1) return rej(new Error('no link'));
        const id = nextId++; pending.set(id, { res, rej });
        ws.send(JSON.stringify({ type: 'cmd', id, cmd, args }));
        setTimeout(() => { if (pending.delete(id)) { const key = timeoutKey(cmd, args); rej(Object.assign(new Error(key), { key, params: {}, timedOut: true })); }; }, timeout);
      });
    },
  };
  return link;
}
