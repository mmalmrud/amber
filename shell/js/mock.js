// In-page fake backend (?mock=1) speaking the same protocol. Dev keys: h headphones, n next track,
// d dim, o off, w on.
const TRACKS = [
  { title: 'Blue in Green', artist: 'Miles Davis', album: 'Kind of Blue · Columbia Records · New York · Recorded 1959', duration: 337, seed: 1 },
  { title: 'A Very Long Track Title That Needs To Scroll Across The Screen To Be Read', artist: 'The Artist With A Long Name And Several Guest Collaborators', album: 'An Equally Long Album Title For Testing', duration: 241, seed: 2 },
  { title: 'So What', artist: 'Miles Davis', album: 'Kind of Blue', duration: 562, seed: 3, noCover: true },
];
// Same keys and shapes as config/schema.json (trimmed); keep in sync when the schema changes.
const N = (min, max, step, unit, label, extra = {}) => ({ type: 'number', min, max, step, unit, label, ui: true, apply: 'live', ...extra });
const E = (values, label, extra = {}) => ({ type: 'enum', values, label, ui: true, apply: 'live', ...extra });
const SCHEMA = {
  'output.mode': E(['sub_off', 'sub_mono', 'sub_stereo'], 'Output mode', { value_labels: { sub_off: 'STEREO', sub_mono: '2.1 MONO SUB', sub_stereo: '2.2 STEREO SUB' } }),
  'sub.crossover_hz': N(40, 200, 5, 'Hz', 'Sub crossover'), 'sub.slope': E([12, 24], 'Crossover slope', { unit: 'dB/oct' }),
  'sub.level_db': N(-20, 10, 0.5, 'dB', 'Sub level'), 'sub.delay_ms': N(0, 30, 0.1, 'ms', 'Sub delay'),
  'sub.invert': { type: 'bool', label: 'Sub polarity inverted', ui: true, apply: 'live' },
  'sub.bass_management': { type: 'bool', label: 'High-pass mains at the crossover', ui: true, apply: 'live' },
  'dsp.bypass': { type: 'bool', label: 'DSP bypass', ui: true, apply: 'live' },
  'dsp.preset': { type: 'string', label: 'Preset', ui: true, apply: 'live' },
  'dsp.bands': { type: 'list', label: 'Parametric EQ', ui: true, apply: 'live' },
  'dsp.bass_db': N(-10, 10, 0.5, 'dB', 'Bass shelf'), 'dsp.treble_db': N(-10, 10, 0.5, 'dB', 'Treble shelf'), 'dsp.balance_db': N(-12, 12, 0.5, 'dB', 'Balance (+ = right)'),
  'dsp.presets': { type: 'object', label: 'Preset definitions', ui: false, apply: 'live' },
  'vu.reference_db': N(-30, -6, 1, 'dBFS', 'Meter reference level'), 'vu.tap': E(['pre', 'post'], 'Meter feed tap'),
  'audio.sample_rate': E([44100, 48000, 96000], 'Sample rate', { unit: 'Hz', apply: 'restart' }),
  'audio.resampler': E(['fast', 'balanced', 'high'], 'Resampler (only if rates differ)', { apply: 'restart' }),
  'audio.dither': E(['off', 'tpdf', 'shaped'], 'Dither', { apply: 'restart' }),
  'audio.limiter_db': N(-6, 0, 0.5, 'dBFS', 'Limiter ceiling', { apply: 'restart' }),
  'audio.max_volume_db': N(-60, 0, 1, 'dB', 'Max volume', { apply: 'restart' }), 'audio.startup_volume_db': N(-80, 0, 1, 'dB', 'Start volume', { apply: 'restart' }),
  'audio.volume_step_db': N(0.25, 3, 0.25, 'dB', 'Encoder step'),
  'headphones.volume_cap_db': N(-60, 0, 1, 'dB', 'Headphone volume cap'), 'headphones.start_db': N(-80, 0, 1, 'dB', 'Headphone start level'),
  'display.brightness': { type: 'int', min: 10, max: 100, step: 5, unit: '%', label: 'Brightness', ui: true, apply: 'live' },
  'display.glow': E(['off', 'low', 'medium', 'high'], 'Glow'), 'display.scanlines': E(['off', 'low', 'medium', 'high'], 'Scanlines'),
  'display.motion': E(['full', 'reduced', 'off'], 'Motion'),
  'display.dim_after_min': E([0, 1, 2, 5, 10, 15], 'Dim after', { unit: 'min' }), 'display.dim_level': E([10, 20, 35, 50, 70], 'Dim level', { unit: '%' }),
  'display.off_after_min': E([0, 1, 5, 10, 20, 30, 60], 'Screen off after', { unit: 'min' }),
  'display.standby_after_min': E([0, 10, 30, 60, 120, 240], 'Soft standby after', { unit: 'min' }),
  'hardware.dac_present': { type: 'bool', ui: false, apply: 'restart' },
};
const BANDS = [60, 250, 1000, 3500, 10000].map((freq, i) => ({ freq, gain_db: [2, -1, 0, 3, -2][i], q: 1 }));
const VALUES = {
  output: { mode: 'sub_mono' }, sub: { crossover_hz: 80, slope: 24, level_db: -3, delay_ms: 4, invert: false, bass_management: true },
  dsp: { bypass: false, preset: 'custom', bands: BANDS, bass_db: 2, treble_db: 0, balance_db: 0,
    presets: { flat: {}, warm: {}, bright: {}, vocal: {}, loudness: {} } },
  vu: { reference_db: -18, tap: 'post' },
  audio: { sample_rate: 48000, resampler: 'balanced', dither: 'tpdf', limiter_db: -1, max_volume_db: -6, startup_volume_db: -40, volume_step_db: 1 },
  headphones: { volume_cap_db: -20, start_db: -45 },
  display: { brightness: 100, glow: 'medium', scanlines: 'low', motion: 'full', dim_after_min: 2, dim_level: 35, off_after_min: 10, standby_after_min: 30 },
  hardware: { dac_present: false },
};
const LABEL = { sub_off: 'STEREO', sub_mono: '2.1 MONO SUB', sub_stereo: '2.2 STEREO SUB' };

function cover(seed) {                          // generated art so cover_url is a real image
  const c = document.createElement('canvas'); c.width = c.height = 300; const g = c.getContext('2d');
  const gr = g.createLinearGradient(0, 0, 300, 300); gr.addColorStop(0, ['#4a6', '#a64', '#46a'][seed % 3]); gr.addColorStop(1, '#112');
  g.fillStyle = gr; g.fillRect(0, 0, 300, 300);
  g.fillStyle = '#eee'; g.beginPath(); g.arc(110 + seed * 30, 130, 70, 0, 7); g.fill();
  g.fillStyle = '#222'; g.fillRect(0, 210, 300, 40); g.fillStyle = '#ccc'; g.fillRect(40, 220, 180, 12);
  return c.toDataURL('image/png');
}

export function createMock(store) {
  let ti = 0, grabbed = false, timer;
  const volDb = { speakers: -30, headphones: -45 };
  const st = {
    version: 'mock', now: { source: 'nas', title: '', artist: '', album: '', duration: 0, position: 0, updated_at: 0, playing: true, cover_url: null },
    volume: { db: -30, min_db: -80, max_db: -6, muted: false, output: 'speakers' },
    output: { mode: 'sub_mono', headphones: false, label: LABEL.sub_mono },
    dsp: { bypass: false, preset: 'custom', clipped: false, headroom_db: -3, state: 'running' },
    display: { power: 'on' }, standby: false, spotify: { signed_in: false, display_name: null },
    services: { camilladsp: true, mpd: true, bluetooth: false }, hardware: { dac_present: false, encoder: false, headphone_detect: false },
  };
  const settings = { schema: SCHEMA, values: structuredClone(VALUES) };
  const nowS = () => Date.now() / 1000;
  const covers = TRACKS.map(t => (t.noCover ? null : cover(t.seed)));

  function loadTrack(i) {
    ti = (i + TRACKS.length) % TRACKS.length; const t = TRACKS[ti];
    Object.assign(st.now, { title: t.title, artist: t.artist, album: t.album, duration: t.duration, position: 0, cover_url: covers[ti] });
  }
  function pos() { return st.now.position + (st.now.playing ? nowS() - st.now.updated_at : 0); }
  function sync(pushOnly) { if (!pushOnly) { st.now.position = Math.min(pos(), st.now.duration); } st.now.updated_at = nowS(); push(); }
  const push = () => store.setState(structuredClone(st));
  const pushSettings = () => store.setSettings(structuredClone(settings));
  const vol = () => store.event('volume', { db: st.volume.db });
  const setPath = (key, v) => { let o = settings.values; const p = key.split('.'); for (const k of p.slice(0, -1)) o = o[k] ??= {}; o[p.at(-1)] = v; };

  const handlers = {
    'spotify.login': () => { st.spotify = { signed_in: true, display_name: 'Mock User' }; push(); },
    'spotify.logout': () => { st.spotify = { signed_in: false, display_name: null }; push(); },
    'volume.set': a => { st.volume.db = Math.max(st.volume.min_db, Math.min(st.volume.max_db, a.db)); vol(); push(); },
    'volume.step': a => { handlers['volume.set']({ db: st.volume.db + a.steps }); },
    'volume.mute': a => { st.volume.muted = !!a.on; vol(); push(); },
    'transport.toggle': () => { st.now.position = pos(); st.now.playing = !st.now.playing; sync(true); },
    'transport.play': () => { st.now.playing = true; sync(); }, 'transport.pause': () => { st.now.playing = false; sync(); },
    'transport.next': () => { loadTrack(ti + 1); st.now.playing = true; sync(true); },
    'transport.prev': () => { loadTrack(ti - 1); st.now.playing = true; sync(true); },
    'source.select': a => { st.now.source = a.source; push(); },
    'settings.set': a => {
      setPath(a.key, a.value);
      if (a.key === 'output.mode') { st.output.mode = a.value; st.output.label = LABEL[a.value]; push(); }
      pushSettings(); return 'live';
    },
    'dsp.bypass': a => { st.dsp.bypass = !!a.on; push(); }, 'dsp.preset': a => { st.dsp.preset = a.name; push(); },
    'display.wake': () => { if (st.display.power !== 'on') { st.display.power = 'on'; push(); } },
    'display.sleep': () => { st.display.power = 'off'; push(); },
    'input.grab': a => { grabbed = !!a.on; },
    'app.launch': () => {}, 'app.home': () => {}, 'osk.toggle': () => {}, 'osk.show': () => {}, 'osk.hide': () => {},
    'system.poweroff': () => { setTimeout(() => { st.display.power = 'off'; push(); }, 1200); },
  };
  function setHeadphones(on) {
    st.output.headphones = on; st.output.label = on ? 'HEADPHONES' : LABEL[st.output.mode];
    volDb[st.volume.output] = st.volume.db; st.volume.output = on ? 'headphones' : 'speakers'; st.volume.db = volDb[st.volume.output];
    push();
  }
  addEventListener('keydown', e => {
    if (e.key === 'h') setHeadphones(!st.output.headphones);
    else if (e.key === 'n') handlers['transport.next']();
    else if (e.key === 'd') { st.display.power = 'dim'; push(); }
    else if (e.key === 'o') { st.display.power = 'off'; push(); }
    else if (e.key === 'w') { st.display.power = 'on'; push(); }
  });

  window.amberMock = { state: st, settings, push, pushSettings, setHeadphones, loadTrack: i => { loadTrack(i); sync(true); }, grabbed: () => grabbed };
  return {
    onopen: null,
    start() {
      loadTrack(0); st.now.position = 100; st.now.updated_at = nowS();
      store.setConnected(true); pushSettings(); push();
      timer = setInterval(() => { if (st.now.playing && pos() >= st.now.duration) { loadTrack(ti + 1); sync(true); } }, 500);
    },
    cmd(name, args = {}) {
      const f = handlers[name]; if (!f) return Promise.reject(new Error('unknown cmd ' + name));
      return Promise.resolve(f(args));
    },
  };
}
