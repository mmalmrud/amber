// Amber content script for Spotify pages: amber filter, optional CSS zoom, KBD/HOME buttons (the keyboard shows itself on focus via text-input-v3).
// To disable a feature: set apps.spotify.filter to "", apps.spotify.zoom_mode to "off".
(() => {
  const POS = { right: '0px', top: '45%' };       // edge-middle: clear of Spotify's top bar and player bar
  const SIZE = 60;                                // px, touch target
  const send = m => new Promise(res => chrome.runtime.sendMessage(m, r => res(r || {})));

  function buttons() {
    const host = document.createElement('div');
    host.id = 'amber-overlay';
    const root = host.attachShadow({ mode: 'closed' });
    root.innerHTML = `<style>
      div{position:fixed;right:${POS.right};top:${POS.top};z-index:2147483647;display:flex;flex-direction:column;gap:6px}
      button{width:${SIZE}px;height:${SIZE}px;font:bold 18px monospace;color:#FFB000;background:#000;
        border:2px solid #FFB000;border-radius:0;opacity:.85;touch-action:manipulation}
      button:active{background:#FFB000;color:#000}
    </style><div><button id="kbd">KBD</button><button id="home">HOME</button></div>`;
    // mousedown/pointerdown must not take focus away from a text field (that would hide the keyboard)
    root.querySelectorAll('button').forEach(b => b.addEventListener('mousedown', e => e.preventDefault()));
    root.getElementById('kbd').addEventListener('click', () => send({ type: 'cmd', cmd: 'osk.toggle' }));
    root.getElementById('home').addEventListener('click', () => send({ type: 'cmd', cmd: 'app.home' }));
    document.documentElement.appendChild(host);
  }

  async function init() {
    const s = await send({ type: 'settings' });
    console.log('[amber] settings', s);
    if (s.filter) document.documentElement.style.filter = s.filter;
    if (s.zoom_mode === 'css') document.documentElement.style.zoom = String(s.zoom);
  }

  const ready = () => { buttons(); };
  if (document.documentElement) ready(); else document.addEventListener('DOMContentLoaded', ready);
  init();
})();
