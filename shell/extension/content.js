// Amber content script for Spotify pages: amber filter, optional CSS zoom, collapsible KBD/HOME menu (the keyboard shows itself on focus via text-input-v3).
// To disable a feature: set apps.spotify.filter to "", apps.spotify.zoom_mode to "off".
(() => {
  const send = m => new Promise(res => chrome.runtime.sendMessage(m, r => res(r || {})));
  const COLLAPSE_MS = 4000;

  // Small handle on the left edge, vertically centred: clear of Spotify mobile's bottom tab bar and now-playing
  // controls. Tap expands a vertical KBD/HOME menu, which collapses after 4 s or after an action.
  function buttons() {
    const host = document.createElement('div');
    host.id = 'amber-overlay';
    const root = host.attachShadow({ mode: 'closed' });
    root.innerHTML = `<style>
      #w{position:fixed;left:0;top:50%;transform:translateY(-50%);z-index:2147483647;display:flex;flex-direction:column;gap:6px}
      button{font:bold 18px monospace;color:#FFB000;background:rgba(0,0,0,.6);border:2px solid #FFB000;border-left:0;
        border-radius:0;touch-action:manipulation;padding:0}
      #h{width:28px;height:72px}
      .m{width:56px;height:56px;background:#000}
      button:active{background:#FFB000;color:#000}
      #menu{display:none;flex-direction:column;gap:6px}
      #w.open #menu{display:flex} #w.open #h{display:none}
    </style><div id="w"><button id="h">\u2261</button>
      <div id="menu"><button class="m" id="kbd">KBD</button><button class="m" id="home">HOME</button></div></div>`;
    const w = root.getElementById('w');
    let timer;
    const collapse = () => { clearTimeout(timer); w.classList.remove('open'); };
    const expand = () => { w.classList.add('open'); clearTimeout(timer); timer = setTimeout(collapse, COLLAPSE_MS); };
    // mousedown/pointerdown must not take focus away from a text field (that would hide the keyboard)
    root.querySelectorAll('button').forEach(b => b.addEventListener('mousedown', e => e.preventDefault()));
    root.getElementById('h').addEventListener('click', expand);
    root.getElementById('kbd').addEventListener('click', () => { collapse(); send({ type: 'cmd', cmd: 'osk.toggle' }); });
    root.getElementById('home').addEventListener('click', () => { collapse(); send({ type: 'cmd', cmd: 'app.home' }); });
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
