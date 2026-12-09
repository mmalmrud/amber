// Amber extension service worker: talks to the backend (the content script never does, so Spotify's
// CSP / CORS / private-network rules cannot get in the way) and applies tab zoom.
const BACKEND = 'http://127.0.0.1:8080';
const DEFAULTS = { filter: '', zoom: 1.0, zoom_mode: 'off', osk_on_focus: true };

async function api(path, body) {
  const res = await fetch(BACKEND + path, body ? {
    method: 'POST', headers: { 'Content-Type': 'text/plain' }, body: JSON.stringify(body),
  } : undefined);
  if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
  return res.json();
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  (async () => {
    if (msg.type === 'cmd') {
      console.log('[amber] cmd', msg.cmd);
      reply(await api('/api/cmd', { cmd: msg.cmd, args: {} }));
    } else if (msg.type === 'settings') {
      const s = { ...DEFAULTS, ...(await api('/api/apps/spotify')) };
      if (s.zoom_mode === 'tabs' && sender.tab) {
        await chrome.tabs.setZoom(sender.tab.id, Number(s.zoom) || 1);
        console.log('[amber] tab zoom', s.zoom);
      }
      reply(s);
    }
  })().catch(e => { console.warn('[amber]', e); reply({ error: String(e), ...(msg.type === 'settings' ? DEFAULTS : {}) }); });
  return true;                                   // async reply
});
