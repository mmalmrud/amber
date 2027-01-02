// In-page fake backend (?mock=1) speaking the same protocol. Dev keys: h headphones, n next track,
// d dim, o off, w on.
import { timeoutKey } from './link.js';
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
  'dsp.bypass': { type: 'bool', label: 'DSP bypass', note: 'Level matched', ui: true, apply: 'live' },
  'dsp.preset': { type: 'string', label: 'Preset', ui: true, apply: 'live' },
  'dsp.bands': { type: 'list', label: 'Parametric EQ (5 bands)', ui: true, apply: 'live' },
  'dsp.bass_db': N(-10, 10, 0.5, 'dB', 'Bass shelf'), 'dsp.treble_db': N(-10, 10, 0.5, 'dB', 'Treble shelf'), 'dsp.balance_db': N(-12, 12, 0.5, 'dB', 'Balance (+ = right)'),
  'dsp.presets': { type: 'object', label: 'Preset definitions', ui: false, apply: 'live' },
  'vu.reference_db': N(-30, -6, 1, 'dBFS', 'Meter reference'), 'vu.tap': E(['pre', 'post'], 'Meter feed tap'),
  'audio.sample_rate': E([44100, 48000, 96000], 'Sample rate', { unit: 'Hz', apply: 'install' }),
  'audio.resampler': E(['fast', 'balanced', 'high'], 'Resampler', { apply: 'restart', note: 'Only used if the rates differ' }),
  'audio.dither': E(['off', 'tpdf', 'shaped'], 'Dither', { apply: 'restart' }),
  'audio.output_bits': E([16, 24], 'Output bit depth', { apply: 'restart' }), 'audio.limiter_enabled': { type: 'bool', label: 'Final limiter', ui: true, apply: 'restart' },
  'audio.limiter_db': N(-6, 0, 0.5, 'dBFS', 'Limiter ceiling', { apply: 'restart' }),
  'audio.max_volume_db': N(-60, 0, 1, 'dB', 'Max volume', { apply: 'restart' }), 'audio.startup_volume_db': N(-80, 0, 1, 'dB', 'Start volume', { apply: 'restart' }),
  'audio.volume_step_db': N(0.25, 3, 0.25, 'dB', 'Encoder step'),
  'headphones.volume_cap_db': N(-60, 0, 1, 'dB', 'Headphone volume cap'), 'headphones.start_db': N(-80, 0, 1, 'dB', 'Headphone start'),
  'display.language': E(['en', 'sv'], 'Language / Språk', { value_labels: { en: 'ENGLISH', sv: 'SVENSKA' } }),
  'display.brightness': { type: 'int', min: 10, max: 100, step: 5, unit: '%', label: 'Brightness', ui: true, apply: 'live' },
  'display.glow': E(['off', 'low', 'medium', 'high'], 'Glow'), 'display.scanlines': E(['off', 'low', 'medium', 'high'], 'Scanlines'),
  'display.high_contrast': { type: 'bool', label: 'High contrast', note: 'Glow and scanlines off, brighter borders', ui: true, apply: 'live' },
  'display.motion': E(['full', 'reduced', 'off'], 'Motion'),
  'display.encoder_nav': { type: 'bool', label: 'Encoder navigation', note: 'Off: turn is volume, push is play/pause, hold is standby', ui: true, apply: 'live' },
  'display.cover_style': E(['dither', 'duotone', 'color'], 'Cover art', { value_labels: { dither: 'AMBER DITHER', duotone: 'AMBER DUOTONE', color: 'FULL COLOUR' } }),
  'display.dim_after_min': E([0, 1, 2, 5, 10, 15], 'Dim after', { unit: 'min' }), 'display.dim_level': E([10, 20, 35, 50, 70], 'Dim level', { unit: '%' }),
  'display.blank_mode': E(['dim', 'off'], 'Blank screen'),
  'display.off_after_min': E([0, 1, 5, 10, 20, 30, 60], 'Screen off after', { unit: 'min' }),
  'display.standby_after_min': E([0, 10, 30, 60, 120, 240], 'Standby after', { unit: 'min', note: 'Screen off and outputs muted after this long without playback' }),
  'hardware.dac_present': { type: 'bool', ui: false, apply: 'restart' },
  'bluetooth.enabled': { type: 'bool', label: 'Bluetooth input', note: 'A2DP sink: a phone plays through Amber', ui: true, apply: 'restart' },
  'bluetooth.device_name': { type: 'string', label: 'Bluetooth name', ui: true, apply: 'live', min_len: 1, max_len: 32 },
  'bluetooth.pair_window_s': { type: 'int', min: 30, max: 300, step: 10, unit: 's', label: 'Pairing window', ui: true, apply: 'live' },
  'bluetooth.absolute_volume': { type: 'bool', label: 'Phone volume control', note: 'The phone\'s volume slider follows and controls Amber\'s volume', ui: true, apply: 'live' },
  'bluetooth.auto_source': { type: 'bool', label: 'Auto-switch to Bluetooth', note: 'Switch when a phone starts playing', ui: true, apply: 'live' },
  'room_correction.enabled': { type: 'bool', label: 'Room correction', ui: true, apply: 'live' },
  'room_correction.target': E(['flat', 'warm', 'harman'], 'Target', { value_labels: { flat: 'FLAT', warm: 'WARM (+2 DB BASS)', harman: 'FULL BASS (+4 DB)' } }),
  'room_correction.max_boost_db': N(0, 6, 0.5, 'dB', 'Max boost'), 'room_correction.min_hz': N(20, 60, 5, 'Hz', 'Low limit'),
  'room_correction.max_hz': N(100, 500, 25, 'Hz', 'High limit'), 'room_correction.sweep_db': N(-40, -6, 1, 'dBFS', 'Sweep level'),
  'room_correction.positions': { type: 'int', min: 3, max: 5, step: 1, label: 'Positions', ui: true, apply: 'live' },
  'room_correction.mic_device': { type: 'string', label: 'Microphone', note: 'ALSA card id, empty = automatic', ui: true, apply: 'live' },
  'room_correction.cal_file': { type: 'string', label: 'Calibration file', note: 'Optional', ui: true, apply: 'live' },
  'youtube.default_mode': E(['video', 'audio'], 'YouTube default mode'), 'youtube.max_height': E([480, 540, 720], 'YouTube resolution', { unit: 'p', note: 'Highest resolution played' }),
  'usb.auto_threshold_db': N(-70, -10, 1, 'dBFS', 'USB signal threshold'), 'usb.auto_hold_s': N(1, 30, 1, 's', 'USB signal hold'),
  'system.auto_update': { type: 'bool', label: 'Automatic updates', ui: true, apply: 'live' },
  // outputs (schema 3): objects {device, channels, trim_db, delay_ms, mute}; vu, extra_enabled, bridge_latency_ms, multi_device and the registry are not editable (ui:false)
  devices: { type: 'object', check: 'devices', ui: false, apply: 'live', label: 'Audio device registry' },
  'outputs.mains': { type: 'object', check: 'output2', ui: true, apply: 'live', label: 'Main speakers output' },
  'outputs.vu': { type: 'object', check: 'output2', ui: false, apply: 'live', label: 'VU feed output' },
  'outputs.sub': { type: 'object', check: 'output12', ui: true, apply: 'live', label: 'Subwoofer output' },
  'outputs.headphones': { type: 'object', check: 'output2', ui: true, apply: 'live', label: 'Headphones output' },
  'outputs.extra': { type: 'object', check: 'extra_outputs', ui: true, apply: 'live', label: 'Extra speaker outputs' },
  'outputs.extra_enabled': { type: 'bool', ui: false, apply: 'live', label: 'Extra outputs master switch' },
  'outputs.bridge_latency_ms': N(0, 500, 1, 'ms', 'Delay on the primary outputs while extra outputs run', { ui: false }),
  'outputs.multi_device': { type: 'string', ui: false, apply: 'live', label: 'ALSA playback device when extra outputs are rendered' },
};
const PRIMARY = 'alsa:sndrpihifiberry', CODEC = 'usb:08bb:2902@usb1/1-2';
const outObj = (device, channels, trim_db = 0, delay_ms = 0, mute = false) => ({ device, channels, trim_db, delay_ms, mute });
// Same rules as settings._check_output (messages included)
function checkOutput(v, lo, hi) {
  const isnum = x => typeof x === 'number' && Number.isFinite(x);
  if (!v || typeof v !== 'object' || Object.keys(v).sort().join() !== 'channels,delay_ms,device,mute,trim_db') return 'needs exactly device, channels, trim_db, delay_ms, mute';
  if (typeof v.device !== 'string' || !/^(usb:[0-9a-f]{4}:[0-9a-f]{4}(:\S+|@\S+)|alsa:\S+)$/.test(v.device)) return 'device must be a registry id';
  const ch = v.channels;
  if (!Array.isArray(ch) || !ch.every(c => Number.isInteger(c) && c >= 0 && c < 64) || new Set(ch).size !== ch.length) return 'channels must be a list of distinct zero-based channel numbers';
  if (ch.length < lo || ch.length > hi) return lo === hi ? `needs ${lo} channel(s)` : `needs ${lo}..${hi} channels`;
  if (!isnum(v.trim_db) || v.trim_db < -40 || v.trim_db > 12) return 'trim_db must be a number in -40..12';
  if (!isnum(v.delay_ms) || v.delay_ms < 0 || v.delay_ms > 500) return 'delay_ms must be a number in 0..500';
  if (typeof v.mute !== 'boolean') return 'mute must be true or false';
  return null;
}
const FREQS = [60, 250, 1000, 3500, 10000];
const bandsOf = gains => FREQS.map((freq, i) => ({ freq, gain_db: gains[i], q: 1 }));
const BANDS = bandsOf([2, -1, 0, 3, -2]);
// Same built-ins as config/defaults.json
const PRESETS = {
  flat: { bands: bandsOf([0, 0, 0, 0, 0]), bass_db: 0, treble_db: 0 }, warm: { bands: bandsOf([0, 0, 0, 0, 0]), bass_db: 3, treble_db: -2 },
  bright: { bands: bandsOf([0, 0, 0, 0, 0]), bass_db: -1, treble_db: 3 }, vocal: { bands: bandsOf([0, -1.5, 0, 2.5, 0]), bass_db: 0, treble_db: 0 },
  loudness: { bands: bandsOf([0, 0, -1, 0, 0]), bass_db: 4, treble_db: 3 },
};
const VALUES = {
  output: { mode: 'sub_mono' }, sub: { crossover_hz: 80, slope: 24, level_db: -3, delay_ms: 4, invert: false, bass_management: true },
  dsp: { bypass: false, preset: 'custom', bands: BANDS, bass_db: 2, treble_db: 0, balance_db: 0, presets: structuredClone(PRESETS) },
  vu: { reference_db: -18, tap: 'post' },
  audio: { sample_rate: 48000, resampler: 'balanced', dither: 'tpdf', output_bits: 24, limiter_enabled: true, limiter_db: -1, max_volume_db: -6, startup_volume_db: -40, volume_step_db: 1 },
  headphones: { volume_cap_db: -20, start_db: -45 },
  display: { language: 'en', brightness: 100, glow: 'medium', scanlines: 'low', high_contrast: false, motion: 'full', cover_style: 'dither', encoder_nav: true, dim_after_min: 2, dim_level: 35, off_after_min: 10, blank_mode: 'off', standby_after_min: 30 },
  hardware: { dac_present: false },
  bluetooth: { enabled: true, device_name: 'Amber', pair_window_s: 120, auto_source: true, absolute_volume: true },
  youtube: { default_mode: 'video', max_height: 720 },
  usb: { inputs: {}, auto_threshold_db: -45, auto_hold_s: 3 },
  system: { auto_update: false },
  room_correction: { enabled: true, target: 'flat', max_boost_db: 3, min_hz: 25, max_hz: 300, positions: 3, sweep_db: -20, mic_device: '', cal_file: '' },
  outputs: { mains: outObj(PRIMARY, [0, 1]), vu: outObj(PRIMARY, [2, 3]), sub: outObj(PRIMARY, [4, 5]), headphones: outObj(PRIMARY, [6, 7]),
    extra: {}, extra_enabled: true, bridge_latency_ms: 15, multi_device: 'amber_multi' },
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


// ---- fake Spotify library for the browse/search screens (same Page/Item shapes as backend/browse.py)
const ARTISTS = ['Miles Davis', 'John Coltrane', 'Bill Evans', 'Nina Simone', 'Pink Floyd', 'Khruangbin', 'Sade',
  'A Very Long Artist Name With Several Guest Collaborators And Orchestra'];
const ALBUMS = ['Kind of Blue', 'A Love Supreme', 'Waltz for Debby', 'I Put a Spell on You', 'The Dark Side of the Moon', 'Con Todo El Mundo',
  'Promise', 'An Extraordinarily Long Album Title That Will Never Fit In One Row Of The List'];
const PLAYLISTS = [['chill', 'Chill', 60], ['jazz', 'Evening Jazz', 42], ['run', 'Morning Run', 25], ['focus', 'Deep Focus', 80], ['road', 'Road Trip', 33],
  ['long', 'A Playlist With A Really Long Name That Must Truncate Properly In The List', 12], ['kids', 'Kids Dance Party', 18],
  ['soul', 'Sunday Soul', 30], ['rock', 'Classic Rock', 70], ['ambient', 'Ambient Nights', 55], ['bossa', 'Bossa Nova', 24], ['piano', 'Piano Bar', 16]];
// favourites: the first 7 playlists unless ?favs=none; kept in localStorage so a reload keeps them (the backend keeps data/spotify-favourites.json)
const FAV_KEY = 'amber.mock.favs';
function favLoad() {
  try { const v = JSON.parse(localStorage.getItem(FAV_KEY)); if (Array.isArray(v)) return v; } catch { /* none yet */ }
  return new URLSearchParams(location.search).get('favs') === 'none' ? [] : PLAYLISTS.slice(0, 7).map(p => 'spotify:playlist:' + p[0]);
}
const favSave = l => { try { localStorage.setItem(FAV_KEY, JSON.stringify(l)); } catch { /* private mode */ } };
const PL_PAGE = 8;
const WORDS = ['Blue', 'Green', 'Moon', 'River', 'Night', 'Train', 'Waltz', 'Autumn', 'Summer', 'Sky', 'Dream', 'Fire', 'Rain', 'Street', 'Light', 'Ocean'];
let coverCache = {};
const cv = seed => (coverCache[seed % 6] ??= cover(seed % 6));
const mk = (type, id, name, subtitle, seed, extra = {}) => ({ id: `spotify:${type}:${id}`, uri: `spotify:${type}:${id}`, type, name, subtitle, image: cv(seed),
  duration_ms: null, browsable: type !== 'track', playable: true, ...extra });
const trk = (i, art = ARTISTS[i % 5]) => mk('track', 't' + i, `${WORDS[i % 16]} ${WORDS[(i * 7 + 3) % 16]}${i % 11 === 4 ? ' (Live At The Village Vanguard, Extended Remastered Version)' : ''}`,
  `${art} · ${ALBUMS[i % 5]}`, i, { duration_ms: 90000 + ((i * 37919) % 300000) });
const tracks = (n, art) => Array.from({ length: n }, (_, i) => trk(i, art));
const albumItem = i => mk('album', 'al' + i, ALBUMS[i], ARTISTS[i % 5 === 3 ? 3 : i % 8] + ' · ' + (1955 + i * 6), i);
const playlistItem = ([id, name, n], i) => mk('playlist', id, name, `Mock User · ${n} tracks`, i + 2);
const favItems = favs => favs.map(u => PLAYLISTS.findIndex(p => 'spotify:playlist:' + p[0] === u)).filter(i => i >= 0).map(i => ({ ...playlistItem(PLAYLISTS[i], i), favourite: true }));
const artistItem = i => mk('artist', 'ar' + i, ARTISTS[i], i % 2 ? 'jazz, bebop' : 'rock, psychedelic', i, {});
const slice = (all, offset, n = 50) => ({ items: all.slice(offset, offset + n), next_offset: offset + n < all.length ? offset + n : null });
// ---- fake NAS: one SMB library (also used for NFS) and one DLNA server, same Page/Item shapes as backend/nas_browse.py
const LIB = { 'Miles Davis': { 'Kind of Blue': ['So What', 'Freddie Freeloader', 'Blue in Green', 'All Blues', 'Flamenco Sketches'], 'Sketches of Spain': ['Concierto de Aranjuez', 'Will o the Wisp'] },
  Sade: { 'Love Deluxe': ['No Ordinary Love', 'Cherish the Day', 'Pearls', 'Bullet Proof Soul'] }, Khruangbin: { 'Con Todo El Mundo': ['Maria Tambien', 'Evan Finds the Third Room'] } };
const ENC = encodeURIComponent;
const NAME_OF = { smb: 'SAMBA', nfs: 'NFS', dlna: 'DLNA' };
const nasMk = (type, uri, name, subtitle, extra = {}) => ({ id: uri, uri, type, name, subtitle, image: null, duration_ms: null, browsable: type !== 'track', playable: true, ...extra });
const nasTrack = (sid, ar, al, t, i) => nasMk('track', `nas:file:${sid}:${ENC(ar)}/${ENC(al)}/${ENC(t)}.flac`, t, ar, { duration_ms: 180000 + i * 17000, image: cv(i) });
const nasAlbum = (sid, ar, al) => nasMk('album', `nas:album:${sid}:${ENC(ar)}:${ENC(al)}`, al, ar);
const nasAlbumTracks = (sid, ar, al) => LIB[ar][al].map((t, i) => nasTrack(sid, ar, al, t, i));
const DLNA_TRACKS = sid => ["Moment's Notice", 'Locomotion'].map((t, i) => nasMk('track', `nas:item:${sid}:64$1$${i + 1}`, t, 'John Coltrane · Blue Train', { browsable: false, duration_ms: 545000, image: cv(i + 2) }));
// the tracks behind a nas: uri (what browse.play adds to the queue)
function nasTracksOf(uri) {
  const [, kind, sid, a1, a2] = uri.split(':').map(decodeURIComponent);
  if (kind === 'file') { const t = a1.split('/'); return [nasMk('track', uri, t[2].replace(/\.flac$/, ''), t[0], { browsable: false, duration_ms: 200000, image: cv(1) })]; }
  if (kind === 'album') return nasAlbumTracks(sid, a1, a2);
  if (kind === 'artist') return Object.keys(LIB[a1] || {}).flatMap(al => nasAlbumTracks(sid, a1, al));
  if (kind === 'dlna' || kind === 'item') return DLNA_TRACKS(sid);
  if (kind === 'dir') return Object.keys(LIB).flatMap(ar => Object.keys(LIB[ar]).flatMap(al => nasAlbumTracks(sid, ar, al)));
  return [];
}
function nasPage(path, offset, st) {
  const [, kind, sid, a1, a2] = path.split(':').map(decodeURIComponent);
  const servers = st.nas.servers;
  if (kind === 'home') {
    if (!servers.length) return { title: 'NAS', items: [], next_offset: null, sections: [{ title: 'NAS NOT CONFIGURED', items: [], notice: true }] };
    if (servers.length > 1) return { title: 'NAS', next_offset: null, items: servers.map(s => nasMk('folder', `nas:server:${s.id}`, s.name.toUpperCase(), NAME_OF[s.type] + (s.status === 'ok' ? '' : ' · ' + s.status.toUpperCase()))) };
    return nasPage('nas:server:' + servers[0].id, offset, st);
  }
  const srv = servers.find(x => x.id === sid);
  if (!srv) throw new Error('THAT SERVER IS NOT CONFIGURED');
  if (srv.status !== 'ok') throw new Error((srv.name + ': ' + (srv.error || 'OFFLINE')).toUpperCase());
  if (srv.type === 'dlna') {
    if (kind === 'server') return { title: srv.name, next_offset: null, items: [nasMk('folder', `nas:dlna:${sid}:64`, 'Albums', '1 ITEMS')] };
    if (a1 === '64') return { title: 'Albums', next_offset: null, items: [nasMk('album', `nas:dlna:${sid}:64$1`, 'Blue Train', 'John Coltrane')] };
    return { title: 'Blue Train', next_offset: null, header: nasMk('album', `nas:dlna:${sid}:64$1`, 'Blue Train', 'John Coltrane'), items: DLNA_TRACKS(sid) };
  }
  if (kind === 'server') return { title: srv.name, next_offset: null, items: [nasMk('folder', `nas:artists:${sid}`, 'ARTISTS', 'FROM THE LIBRARY TAGS', { label: true }), nasMk('folder', `nas:albums:${sid}`, 'ALBUMS', 'FROM THE LIBRARY TAGS', { label: true }), nasMk('folder', `nas:dir:${sid}:`, 'FOLDERS', 'AS THEY ARE ON THE SHARE', { label: true })] };
  if (kind === 'artists') return { title: 'ARTISTS', next_offset: null, items: Object.keys(LIB).sort().map(n => nasMk('artist', `nas:artist:${sid}:${ENC(n)}`, n, '')) };
  if (kind === 'albums') return { title: 'ALBUMS', next_offset: null, items: Object.entries(LIB).flatMap(([ar, als]) => Object.keys(als).map(al => nasAlbum(sid, ar, al))) };
  if (kind === 'artist') return { title: a1, next_offset: null, header: nasMk('artist', `nas:artist:${sid}:${ENC(a1)}`, a1, ''), items: Object.keys(LIB[a1] || {}).map(al => nasAlbum(sid, a1, al)) };
  if (kind === 'album') return { title: a2, next_offset: null, header: { ...nasAlbum(sid, a1, a2), image: cv(1) }, items: nasAlbumTracks(sid, a1, a2) };
  if (kind === 'dir') return { title: srv.name, next_offset: null, items: Object.keys(LIB).map(ar => nasMk('folder', `nas:dir:${sid}:${ENC(ar)}`, ar, '')) };
  throw new Error('bad NAS path');
}
function nasSearch(q, types, offset, st) {
  const title = 'SEARCH: ' + q.toUpperCase();
  if (!st.nas.servers.length) return { title, items: [], next_offset: null, sections: [{ title: 'NAS NOT CONFIGURED', items: [], notice: true }] };
  const sid = st.nas.servers[0].id, ql = q.toLowerCase(), all = { track: [], album: [], artist: [] };
  for (const [ar, als] of Object.entries(LIB)) {
    if (ar.toLowerCase().includes(ql)) all.artist.push(nasMk('artist', `nas:artist:${sid}:${ENC(ar)}`, ar, ''));
    for (const [al, ts] of Object.entries(als)) {
      if (al.toLowerCase().includes(ql)) all.album.push(nasAlbum(sid, ar, al));
      ts.forEach((t, i) => { if (t.toLowerCase().includes(ql)) all.track.push(nasTrack(sid, ar, al, t, i)); });
    }
  }
  const ts = types?.length ? types : ['track', 'album', 'artist'];
  if (ts.length === 1) return { title, items: all[ts[0]].slice(offset, offset + 10), next_offset: null };
  return { title, items: [], next_offset: null, sections: ts.map(t => ({ title: t.toUpperCase() + 'S', items: all[t].slice(0, 10) })).filter(x => x.items.length) };
}

function browsePage(path, offset, mockState) {
  const [ns, what, id] = path.split(':');
  if (ns === 'nas') return nasPage(path, offset, mockState.st);
  const unav = mockState.unavailable;
  if (what === 'home') {
    const secs = [{ title: 'RECENTLY PLAYED', path: 'spotify:recent', items: [albumItem(0), playlistItem(PLAYLISTS[0], 0), albumItem(4), albumItem(1), artistItem(3), albumItem(2)] },
      { title: 'LIBRARY', items: [{ id: 'spotify:saved_tracks', uri: 'spotify:saved_tracks', type: 'folder', name: 'LIKED SONGS', label: true, subtitle: 'YOUR SAVED TRACKS', image: null, browsable: true, playable: false },
        { id: 'spotify:artists', uri: 'spotify:artists', type: 'folder', name: 'FOLLOWED ARTISTS', label: true, subtitle: 'ARTISTS YOU FOLLOW', image: null, browsable: true, playable: false }] },
      { title: 'YOUR PLAYLISTS', path: 'spotify:playlists', items: favItems(mockState.favs).length ? favItems(mockState.favs) : [{ id: 'spotify:playlists', uri: 'spotify:playlists', type: 'folder', name: 'ADD FAVOURITE PLAYLISTS', label: true, subtitle: 'CHOOSE WHICH PLAYLISTS SHOW HERE', image: null, browsable: true, playable: false }] },
      ...(unav.includes('saved_albums') ? [] : [{ title: 'SAVED ALBUMS', path: 'spotify:saved_albums', items: ALBUMS.map((_, i) => albumItem(i)) }])];
    return { title: 'SPOTIFY', items: [], next_offset: null, sections: secs, unavailable: unav };
  }
  if (what === 'playlists') return { title: 'PLAYLISTS', items: favItems(mockState.favs), next_offset: null, view: 'tiles', add_path: 'spotify:playlists_all', unavailable: unav };
  if (what === 'playlists_all') {
    const p = slice(PLAYLISTS.map((x, i) => ({ ...playlistItem(x, i), browsable: false, favourite: mockState.favs.includes('spotify:playlist:' + x[0]) })), offset, PL_PAGE);
    return { title: 'ADD PLAYLISTS', ...p, picker: true, unavailable: unav };
  }
  if (what === 'playlist') {
    const p = PLAYLISTS.find(x => x[0] === id) || PLAYLISTS[0];
    return { title: p[1], header: { ...playlistItem(p, 0), favourite: mockState.favs.includes('spotify:playlist:' + p[0]) }, ...slice(tracks(p[2]), offset), unavailable: unav };
  }
  if (what === 'album') { const i = +id.slice(2) || 0; return { title: ALBUMS[i], header: albumItem(i), ...slice(tracks(9, ARTISTS[i % 8]).map((t, k) => ({ ...t, subtitle: ARTISTS[i % 8] })), offset), unavailable: unav }; }
  if (what === 'artist') { const i = +id.slice(2) || 0; return { title: ARTISTS[i], header: artistItem(i), ...slice(ALBUMS.map((_, k) => albumItem(k)), offset), unavailable: unav }; }
  if (what === 'saved_tracks') return { title: 'LIKED SONGS', ...slice(tracks(mockState.huge ? 1200 : 120), offset), unavailable: unav };
  if (what === 'saved_albums') return { title: 'SAVED ALBUMS', ...slice(unav.includes('saved_albums') ? [] : ALBUMS.map((_, i) => albumItem(i)), offset), unavailable: unav };
  if (what === 'artists') return { title: 'FOLLOWED ARTISTS', ...slice(ARTISTS.map((_, i) => artistItem(i)), offset), unavailable: unav };
  if (what === 'recent') return { title: 'RECENTLY PLAYED', ...slice([albumItem(0), playlistItem(PLAYLISTS[0], 0), albumItem(4)], offset), unavailable: unav };
  throw new Error('unknown browse target ' + path);
}
// ---- fake YouTube search (same shapes as backend/youtube.py: videos, 10 per page, 30 in all)
const ytVid = n => 'mockvid' + String(n).padStart(4, '0');            // 11 characters, like a video id
const ytItem = (q, i) => ({ id: 'youtube:video:' + ytVid(i), uri: 'youtube:video:' + ytVid(i), type: 'track', kind: 'video', name: `${q.toUpperCase()} VIDEO ${i}`,
  subtitle: 'MOCK CHANNEL', image: null, duration_ms: (180 + i) * 1000, browsable: false, playable: true });
const ytSeen = new Map();
function youtubeSearch(q, types, offset) {
  const items = Array.from({ length: 10 }, (_, k) => ytItem(q, offset + k)), _ = items.forEach(t => ytSeen.set(t.uri, t)), next = offset + 10 < 30 ? offset + 10 : null, title = 'SEARCH: ' + q.toUpperCase();
  return types && types.length ? { title, items, next_offset: next } : { title, items: [], next_offset: next, sections: [{ title: 'VIDEOS', items }] };
}
function searchPage(q, types, offset) {
  const all = {
    track: tracks(25).map((t, i) => ({ ...t, name: `${q.toUpperCase()} ${t.name}`.slice(0, 70) })),
    album: ALBUMS.map((_, i) => albumItem(i)), artist: ARTISTS.map((_, i) => artistItem(i)).slice(0, 4), playlist: PLAYLISTS.map(playlistItem).slice(0, 3),
  };
  if (/^(zzz|nothing)/i.test(q)) return { title: 'SEARCH: ' + q.toUpperCase(), items: [], next_offset: null, sections: [] };
  const ts = types?.length ? types : ['track', 'album', 'artist', 'playlist'];
  const secs = ts.map(t => ({ title: t.toUpperCase() + 'S', items: all[t].slice(offset, offset + 10), next: offset + 10 < all[t].length ? offset + 10 : null }));
  const more = secs.some(x => x.next != null);
  const title = 'SEARCH: ' + q.toUpperCase();
  if (ts.length === 1) return { title, items: secs[0].items, next_offset: secs[0].next };
  return { title, items: [], next_offset: more ? offset + 10 : null, sections: secs.map(({ title: t, items }) => ({ title: t, items })) };
}

// ---- fake queues (same payload as backend/queue.py). Spotify: three groups, no remove/move/clear; NAS: MPD's queue (everything allowed, editable).
const CAPS = { spotify: { remove: false, move: false, clear: false, jump: true, add: true }, nas: { remove: true, move: true, clear: true, jump: true, add: true } };
const queueRow = (t, origin, index, id) => ({ ...t, id: id || t.uri + '#' + index, origin, index, jumpable: true, browsable: false, playable: true });
function freshSpotifyQueue(empty) {
  if (empty) return { queued: [], context: [], autoplay: [], contextName: 'Kind of Blue', contextUri: 'spotify:album:al0' };
  return { queued: [trk(21, 'Khruangbin'), trk(24, 'Sade'), trk(4)], context: tracks(9, 'Miles Davis').slice(3).map(t => ({ ...t, subtitle: 'Miles Davis · Kind of Blue' })),
    autoplay: [trk(30, 'Bill Evans'), trk(31, 'John Coltrane')], contextName: 'Kind of Blue', contextUri: 'spotify:album:al0' };
}

// state.spotify as the backend sends it: Web API account + the engine (Soloist build). Tests change fields on window.amberMock.state.
const spotifyState = signed => ({ signed_in: signed, display_name: signed ? 'Mock User' : null, needs_reauth: false, auth: signed ? 'ok' : 'signed_out', online: true,
  engine: { enabled: true, installed: true, version: '0.9.0', build_date: '20261101', expires: Math.floor(Date.now() / 1000) + 63 * 86400, days_left: 63,
    checked: Math.floor(Date.now() / 1000) - 86400, check_ok: true, restart_pending: false, warn: null } });

export function createMock(store) {
  let ti = 0, grabbed = false, timer;
  const volDb = { speakers: -30, headphones: -45 };
  const st = {
    version: 'mock', audio: { running: {} }, now: { source: 'nas', title: '', artist: '', album: '', duration: 0, position: 0, updated_at: 0, playing: true, cover_url: null },
    volume: { db: -30, min_db: -80, max_db: -6, muted: false, output: 'speakers' },
    output: { mode: 'sub_mono', headphones: false, label: LABEL.sub_mono },
    dsp: { bypass: false, preset: 'custom', clipped: false, clip: { count: 0, last_at: null }, user_presets: [], headroom_db: 3, state: 'running' },
    display: { power: 'on' }, sleep: { minutes: 0, remaining_s: 0 }, standby: false,
    spotify: spotifyState(new URLSearchParams(location.search).get('signed') !== '0'),
    bluetooth: { available: true, pairing: { active: false, until: null }, confirm: null, connected: false, playing: false,
      devices: [{ addr: 'AA:BB:CC:00:11:22', name: 'Mock Phone', paired: true, connected: false, trusted: true }, { addr: 'AA:BB:CC:33:44:55', name: 'Kitchen Tablet With A Rather Long Name', paired: true, connected: false, trusted: true }] },
    nas: { servers: [], scanning: false, discovering: false, discovered: [] }, youtube: { available: true, running: false, video: false, video_hidden: false },
    usb: { available: false, state: 'idle', error: null, device: null, name: null, level_db: null, inputs: [] },
    update: { status: 'idle', current: 'a44826f', current_date: '2026-12-09', available: null, behind: 0, last_checked: null, error: null, changelog: [],
      os: { status: 'idle', checked_at: null, security: 0, other: 0, held: [], held_n: 0, total: 0, reboot_required: new URLSearchParams(location.search).get('os') === 'reboot', error: null, last_install: null } },
    // ?net=off: no NetworkManager, ?net=eth: Ethernet only, ?net=none: nothing connected
    network: null,
    roomcorr: null,
    services: { camilladsp: true, mpd: true, bluetooth: true, spotify: true, spotify_paired: true }, hardware: { dac_present: false, encoder: false, headphone_detect: false },
  };
  const settings = { schema: SCHEMA, values: structuredClone(VALUES) };
  // state.audio.running: what every restart / reboot / install level setting runs with. A restart or reboot makes the saved values the running ones;
  // the installed sample rate (48000 here) changes only when the install finishes.
  const getPath = k => k.split('.').reduce((o, x) => o?.[x], settings.values);
  const runNow = () => { for (const [k, sk] of Object.entries(SCHEMA)) if (sk.apply === 'restart' || sk.apply === 'reboot') st.audio.running[k] = structuredClone(getPath(k)); push(); };
  for (const [k, sk] of Object.entries(SCHEMA)) if (sk.apply === 'restart' || sk.apply === 'reboot') st.audio.running[k] = structuredClone(getPath(k));
  st.audio.running['audio.sample_rate'] = 48000;
  // ?outputs=extra: the CODEC is mapped as the extra output "rear" (bridges running). ?outputs=missing: the same, but the CODEC is unplugged.
  const scenario = new URLSearchParams(location.search).get('outputs');
  st.devices = [
    { id: PRIMARY, name: 'DAC8x', card_id: 'sndrpihifiberry', channels: 8, rates: [44100, 48000, 88200, 96000, 176400, 192000], formats: ['S32_LE'], connected: true, role: 'primary', kind: 'platform', capture: false, outputs: [], bridge: null },
    { id: CODEC, name: 'Behringer CODEC', card_id: 'CODEC', channels: 2, rates: [32000, 44100, 48000], formats: ['S16_LE'], connected: scenario !== 'missing', role: 'extra', kind: 'usb', capture: true, outputs: [], bridge: null },
    { id: 'alsa:vc4hdmi0', name: 'HDMI', card_id: 'vc4hdmi0', channels: 2, rates: [44100, 48000, 96000, 192000], formats: ['S16_LE', 'S32_LE'], connected: true, role: null, kind: 'hdmi', capture: false, outputs: [], bridge: null },
  ];
  if (scenario === 'extra' || scenario === 'missing') settings.values.outputs.extra.rear = { ...outObj(CODEC, [0, 1], -3, 4), source: 'mains' };
  // routing and bridge status follow the mapping (the backend's devices_state / BridgeManager.status), recomputed after every outputs change
  function syncDevices() {
    const o = settings.values.outputs, all = { mains: o.mains, vu: o.vu, sub: o.sub, headphones: o.headphones, ...Object.fromEntries(Object.entries(o.extra).sort()) };
    const mapped = new Set(Object.values(o.extra).map(x => x.device)), on = o.extra_enabled && st.devices.some(d => mapped.has(d.id) && d.connected);
    for (const d of st.devices) {
      d.outputs = Object.entries(all).filter(([, x]) => x.device === d.id).map(([k]) => k);
      const unit = 'amber-bridge@' + d.id.toLowerCase().replace(/[^a-z0-9]+/g, '-') + '.service';
      d.bridge = d.role === 'primary' ? (on ? { unit, rate: 48000, state: 'running' } : null)
        : mapped.has(d.id) && o.extra_enabled ? (d.connected ? { unit, rate: 48000, state: 'running' } : { unit, rate: 48000, state: 'stopped', reason: 'disconnected' }) : null;
    }
  }
  syncDevices();
  const nowS = () => Date.now() / 1000;
  const covers = TRACKS.map(t => (t.noCover ? null : cover(t.seed)));

  function loadTrack(i) {
    ti = (i + TRACKS.length) % TRACKS.length; const t = TRACKS[ti];
    Object.assign(st.now, { title: t.title, artist: t.artist, album: t.album, duration: t.duration, position: 0, cover_url: covers[ti] });
    // impl-jump: the Spotify now fragment carries album_uri and artist_uri (backend/spotify.py); the mock tracks are Miles Davis / Kind of Blue (ar0, al0) and the long-named artist / album (ar7, al7)
    Object.assign(st.now, { album_uri: 'spotify:album:al' + (ti === 1 ? 7 : 0), artist_uri: 'spotify:artist:ar' + (ti === 1 ? 7 : 0) });
  }
  function pos() { return st.now.position + (st.now.playing ? nowS() - st.now.updated_at : 0); }
  function sync(pushOnly) { if (!pushOnly) { st.now.position = Math.min(pos(), st.now.duration); } st.now.updated_at = nowS(); push(); }
  const push = () => { if (st.now.source !== 'usb' && st.usb.state === 'running') Object.assign(st.usb, { state: 'idle', level_db: null }); store.setState(structuredClone(st)); };
  const pushSettings = () => store.setSettings(structuredClone(settings));
  const vol = () => store.event('volume', { db: st.volume.db });
  const setPath = (key, v) => { let o = settings.values; const p = key.split('.'); for (const k of p.slice(0, -1)) o = o[k] ??= {}; o[p.at(-1)] = v; };

  const params = new URLSearchParams(location.search);
  if (params.get('source') === 'spotify') st.now.source = 'spotify';
  // ?source=bluetooth: a phone is connected and playing (AVRCP metadata, no cover). &bt=none: nothing paired is connected, &bt=off: no adapter.
  // USB inputs (backend/usbin.py): ?usb=none (no capture card), ?usb=two (a second card), ?usb=busy (the second is held by room correction).
  // window.amberMock.dev.usbCalls records the commands; usbUnplug() removes the playing card as a hot-unplug does.
  const usbMode = params.get('usb'), USB_ID = 'usb:08bb:2902@usb1/1-2', USB_ID2 = 'usb:0d8c:0014@usb1/1-3';
  const usbIn = (id, name, state) => ({ id, name, state, trim_db: 0, auto_switch: false });
  const usbRefresh = () => { const u = st.usb; u.available = u.inputs.length > 0; const p = u.inputs.find(i => i.state === 'playing'); Object.assign(u, { device: p?.id || null, name: p?.name || null }); };
  if (usbMode !== 'none') st.usb.inputs = [usbIn(USB_ID, 'USB Audio CODEC', 'available'), ...(usbMode === 'two' || usbMode === 'busy' ? [usbIn(USB_ID2, 'USB PnP Sound Device', usbMode === 'busy' ? 'busy' : 'available')] : [])];
  usbRefresh();
  let usbTimer = 0;
  const usbPlay = id => {
    const i = st.usb.inputs.find(x => x.id === id) || st.usb.inputs.find(x => x.state !== 'busy');
    if (!i || i.state === 'busy') throw new Error('INPUT NOT AVAILABLE');
    st.usb.inputs.forEach(x => { if (x.state === 'playing') x.state = 'available'; });
    i.state = 'playing'; Object.assign(st.usb, { state: 'running', error: null }); usbRefresh();
    Object.assign(st.now, { source: 'usb', title: 'USB · ' + i.name.toUpperCase(), artist: '', album: '', duration: 0, position: 0, playing: true, cover_url: null, device: i.name });
    clearInterval(usbTimer); let t = 0;
    usbTimer = setInterval(() => { if (st.usb.state !== 'running') return clearInterval(usbTimer); t += 0.4; st.usb.level_db = Math.round((-24 + 14 * Math.sin(t) + i.trim_db) * 10) / 10; push(); }, 400);
    st.usb.level_db = -24 + i.trim_db;
  };
  const btMode = params.get('bt');
  const btSync = () => { const b = st.bluetooth; b.connected = b.devices.some(d => d.connected); st.services.bluetooth = b.available; if (!b.connected) b.playing = false; };
  function btNow() {
    const dev = st.bluetooth.devices.find(d => d.connected);
    Object.assign(st.now, { source: 'bluetooth', device: dev ? dev.name : null, cover_url: null, position: 0, updated_at: nowS(),
      ...(dev && st.bluetooth.playing ? { title: 'Mock Stream', artist: dev.name, album: 'Bluetooth', duration: 240, playing: true } : { title: '', artist: '', album: '', duration: 0, playing: false }) });
  }
  if (btMode === 'off') { st.bluetooth.available = false; st.bluetooth.devices = []; }
  else if (params.get('source') === 'bluetooth' && btMode !== 'none') { st.bluetooth.devices[0].connected = true; st.bluetooth.playing = true; }
  btSync();
  // ?nas=1: a SAMBA server and a DLNA server are configured (&nas=smb: only the first, &nas=offline: the first one is offline)
  const nasMode = params.get('nas');
  if (nasMode) {
    st.nas.servers.push({ id: 'fileserver', name: 'Fileserver', type: 'smb', host: '192.168.1.20', detail: 'Music', status: nasMode === 'offline' ? 'offline' : 'ok', ...(nasMode === 'offline' ? { error: 'CANNOT REACH THE SERVER' } : {}) });
    if (nasMode === '1') st.nas.servers.push({ id: 'minidlna', name: 'MiniDLNA', type: 'dlna', host: '192.168.1.50', detail: '', status: 'ok' });
  }
  const mq = { spotify: freshSpotifyQueue(params.get('queue') === 'empty'), nas: { list: [], cur: null, random: false, repeat: 'off', n: 0 }, youtube: { list: [], cur: null } };
  function queuePayload(src) {
    if (src === 'nas') {
      const q = mq.nas, rowOf = (t, i, o) => ({ ...t, subtitle: t.subtitle.includes(' · ') || !nasAlbumOf(t.uri) ? t.subtitle : t.subtitle + ' · ' + nasAlbumOf(t.uri) /* impl-jump: the backend subtitle is artist · album */, id: t.qid, origin: 'queue', index: i, jumpable: true, browsable: false, playable: true, ...o });
      const cur = q.cur == null ? null : rowOf(q.list[q.cur], null);
      return { source: 'nas', current: cur, previous: q.cur == null ? [] : q.list.slice(0, q.cur).map((t, i, a) => rowOf(t, i - a.length)),
        upcoming: q.list.slice(q.cur == null ? 0 : q.cur + 1).map((t, i) => rowOf(t, i)), capabilities: CAPS.nas, modes: { random: q.random, repeat: q.repeat } };
    }
    if (src === 'youtube') {
      const q = mq.youtube, rowOf = (t, i) => ({ ...t, id: t.uri + '#' + i, origin: 'queue', index: i, jumpable: true });
      return { source: 'youtube', current: q.cur == null ? null : { ...rowOf(q.list[q.cur], null), jumpable: false }, previous: q.cur == null ? [] : q.list.slice(0, q.cur).map((t, i, a) => rowOf(t, i - a.length)),
        upcoming: q.list.slice(q.cur == null ? 0 : q.cur + 1).map((t, i) => rowOf(t, i)), capabilities: { remove: false, move: false, clear: false, jump: false, add: true } };
    }
    if (src !== 'spotify') return { source: src, current: null, previous: [], upcoming: [], capabilities: { remove: false, move: false, clear: false, jump: false, add: false }, note: 'NO QUEUE FOR THIS SOURCE' };
    const q = mq.spotify, n = st.now;
    let i = 0;
    const up = [...q.queued.map(t => queueRow(t, 'queue', i++)), ...q.context.map(t => queueRow(t, 'context', i++)), ...q.autoplay.map(t => queueRow(t, 'autoplay', i++))];
    const cur = n.title ? { id: 'cur', uri: 'spotify:track:cur', type: 'track', name: n.title, subtitle: n.artist, image: n.cover_url, duration_ms: n.duration * 1000, origin: 'context', index: null, jumpable: false } : null;
    return { source: 'spotify', current: cur, previous: [], upcoming: up, capabilities: CAPS.spotify, context: { uri: q.contextUri, name: q.contextName } };
  }
  const pushQueue = src => store.setQueue(queuePayload(src));
  const dev = { usbCalls: [], seekCalls: [], volCalls: [], favs: favLoad(), favCalls: [], netCalls: [], unavailable: [], plays: [], searches: [], recent: [], recentYt: [], fail: null, timeout: null, delay: 0, queueCalls: [], nasCalls: [], btCalls: [], dspCalls: [], sets: [], outputCalls: [], updateCalls: [], systemCalls: [], rcCalls: [], wakes: 0, sleepCalls: [] };
  let btTimer = 0;
  const NETS = { 'Mock Home': [82, 'WPA2', 'mockpassword'], 'Neighbour': [45, 'WPA2', 'neighbourpw'], 'Cafe Guest': [30, '', ''], 'Far Away': [12, 'WPA1 WPA2', 'farawaypw'] };
  if (params.get('nets') === 'many') Object.assign(NETS, { 'Upstairs AP': [74, 'WPA2', 'upstairspw'], 'Guest House': [66, 'WPA2', 'guestpw'], 'Telia-4F2A': [58, 'WPA2', 'teliapw'], 'Library': [38, '', ''], 'Garage': [24, 'WPA3', 'garagepw'], 'Hotspot': [18, 'WPA2', 'hotspotpw'] });   // impl-wifi: ?nets=many for a long scan list
  const netIp = { wifi: { method: 'dhcp', ip: '192.168.1.50', prefix: 24, gateway: '192.168.1.1', dns: ['192.168.1.1'] }, ethernet: { method: 'dhcp', ip: '192.168.1.60', prefix: 24, gateway: '192.168.1.1', dns: ['192.168.1.1'] } };
  const nm = { connecting: null, error: null, avail: true, wifiOn: true, ssid: 'Mock Home', eth: false, known: ['Mock Home'] };
  const netMode = params.get('net');
  if (netMode === 'off') { nm.avail = false; nm.wifiOn = false; nm.ssid = null; nm.known = []; }
  else if (netMode === 'eth') { nm.ssid = null; nm.eth = true; }
  else if (netMode === 'none') nm.ssid = null;
  const netBuild = () => {
    const on = nm.wifiOn && NETS[nm.ssid], none = { method: null, ip: null, prefix: null, gateway: null, dns: [] };
    st.network = { available: nm.avail, known: [...nm.known],
      wifi: { present: true, enabled: nm.wifiOn, state: nm.connecting ? 'connecting' : on ? 'connected' : nm.wifiOn ? 'disconnected' : 'unavailable', connecting: !!nm.connecting, error: on && nm.error?.ssid === nm.ssid ? null : nm.error, connection: on ? nm.ssid : null, ssid: on ? nm.ssid : null,
        signal: on ? NETS[nm.ssid][0] : null, mac: 'AA:BB:CC:DD:EE:01', ...(on ? netIp.wifi : none) },
      ethernet: { present: true, connected: nm.eth, state: nm.eth ? 'connected' : 'disconnected', connection: nm.eth ? 'Wired connection 1' : null, mac: 'AA:BB:CC:DD:EE:02', ...(nm.eth ? netIp.ethernet : none) } };
  };
  const netSync = () => { netBuild(); push(); };
  netBuild();
  const needNet = () => { if (!nm.avail) throw new Error('NETWORK MANAGER NOT AVAILABLE'); };
  // a phone asks to pair: the passkey prompt (window.amberMock.btPrompt(); the backend drops it after 30 s, or when the phone cancels: btPromptCancel())
  let btPromptTimer = 0;
  const btPromptCancel = () => { clearTimeout(btPromptTimer); st.bluetooth.confirm = null; push(); };
  const btPrompt = (name = 'Mock Visitor', passkey = '123456') => { clearTimeout(btPromptTimer); st.bluetooth.confirm = { addr: 'DD:EE:FF:33:44:55', name, passkey, until: nowS() + 30 }; btPromptTimer = setTimeout(btPromptCancel, 30000); push(); };
  const btPairEnd = () => { clearTimeout(btTimer); st.bluetooth.pairing = { active: false, until: null }; push(); };
  const sp = (name, f) => (a = {}) => {                       // browse commands: honour sign-in, a forced failure and a fake latency
    if (!st.spotify.signed_in && !/^(nas|youtube):/.test(String(a.path || '')) && a.source !== 'nas' && a.source !== 'youtube') throw new Error('not signed in to Spotify');
    if (dev.fail) { const m = dev.fail; dev.fail = null; throw new Error(m); }
    const r = f(a);
    return dev.delay ? new Promise(res => setTimeout(() => res(r), dev.delay)) : r;
  };
  const nasQ = (a, f) => { f(mq.nas); sync(true); pushQueue('nas'); };
  const nasIdx = (q, a) => { const s0 = q.cur == null ? 0 : q.cur + 1; const k = a.id != null ? q.list.findIndex(t => t.qid === a.id) : s0 + a.index; if (k < 0) throw new Error('that track is no longer in the queue'); return k; };
  const nasAlbumOf = uri => { const p = decodeURIComponent(String(uri).split(':').slice(3).join(':')).split('/'); return p.length === 3 ? p[1] : ''; };      // impl-jump: nas:file:<sid>:<artist>/<album>/<track>
  const nasShow = () => { const q = mq.nas, t = q.cur == null ? null : q.list[q.cur]; Object.assign(st.now, { source: 'nas', title: t ? t.name : '', artist: t ? t.subtitle.split(' · ')[0] : '', album: t ? nasAlbumOf(t.uri) : '', duration: t ? t.duration_ms / 1000 : 0, position: 0, playing: !!t, cover_url: t ? t.image : null }); };
  function nasPlay(a, uri) {
    const tracks = nasTracksOf(uri).map(t => ({ ...t, qid: 'q' + (++mq.nas.n) })), q = mq.nas;
    if (!tracks.length) throw new Error('NOTHING TO PLAY HERE');
    if (a.action === 'next' || a.action === 'queue') {
      q.list.splice(a.action === 'next' && q.cur != null ? q.cur + 1 : q.list.length, 0, ...tracks);
      pushQueue('nas'); return { action: a.action, added: tracks.length, capped: false };
    }
    q.list = tracks; q.random = !!a.shuffle; q.cur = 0;
    if (a.action === 'from_here') { const k = tracks.findIndex(t => t.uri === a.from_item_id); q.cur = Math.max(0, k); }
    nasShow(); sync(true); pushQueue('nas');
    return a.action === 'from_here' ? { action: 'from_here', mode: 'queue' } : { action: 'now', added: tracks.length };
  }
  // ---- room correction mock: state, timers, curves
  let rcUndo = null, rcUndoMode = null, rcTimers = [];
  const rcProfiles = {};                         // output mode -> the active profile (one correction per mode, as the backend)
  const rcMode = new URLSearchParams(location.search).get('rc');
  const rcCall = (cmd, a) => dev.rcCalls.push(a && Object.keys(a).length ? { cmd, ...a } : cmd);
  const rcStopTimers = () => { rcTimers.forEach(t => { clearInterval(t); clearTimeout(t); }); rcTimers = []; };
  const rcDevices = () => (rcMode === 'nomic' ? [] : [{ id: 'UMIK1', name: 'miniDSP UMIK-1' }, { id: 'CODEC', name: 'USB Audio CODEC' }]);
  function rcState() {
    if (!st.roomcorr) {
      st.roomcorr = { available: true, step: 'idle', position: 0, positions: settings.values.room_correction.positions, next_position: 1, done: [], channel: null, progress: 0, phase: '', error: null,
        warnings: [], outliers: [], preview: 'off', mic: { level: 'none', peak_db: null, rms_db: null, error: null, device: null, name: null, present: false, devices: [], selected: '' },
        checks: { mic: false, audio_stopped: true, cal: false, blocker: null, can_start: false },
        cal: { active: rcMode === 'cal' ? 'umik1-7012345-0deg.txt' : null, files: rcMode === 'cal' ? [{ name: 'umik1-7012345-0deg.txt', serial: '7012345', orientation: '0', f_lo: 20, f_hi: 20000 }] : [],
          window: { open: false, remaining_s: 0 }, lan: rcMode === 'nolan' ? [] : ['http://10.10.30.17:8081/cal', 'http://amber.local:8081/cal'], pending: null, error: null },
        active: { mode: st.output.mode, has: false, enabled: true, bands: 0, created: null, limit_hz: null, target: null, positions: null, preamp_db: 0, uncalibrated: false },
        can_undo: false, result: null };
      if (rcMode === 'cal') settings.values.room_correction.cal_file = 'umik1-7012345-0deg.txt';
      rcRefresh();
    }
    return st.roomcorr;
  }
  function rcReset() {
    Object.assign(rcState(), { position: 0, next_position: 1, done: [], channel: null, progress: 0, phase: '', error: null, warnings: [], outliers: [], preview: 'off', result: null });
  }
  function rcRefresh() {                         // devices, selected mic, checks (as the backend's state() derives them)
    const R = st.roomcorr, devs = rcDevices(), sel = settings.values.room_correction.mic_device;
    const d = sel ? devs.find(x => x.id === sel) : devs[0];
    Object.assign(R.mic, { devices: devs, selected: sel, present: !!d, device: d?.id || null, name: d?.name || null });
    R.cal.active = settings.values.room_correction.cal_file || null;
    R.checks = { mic: !!d, audio_stopped: !dev.rcPlaying, cal: !!R.cal.active, blocker: null, can_start: !!d && !dev.rcPlaying };
    R.active = rcProfiles[st.output.mode] || { mode: st.output.mode, has: false, enabled: true, bands: 0, created: null, limit_hz: null, target: null, positions: null, preamp_db: 0, uncalibrated: false };
    R.active.others = Object.keys(rcProfiles).filter(m => m !== st.output.mode);
    R.can_undo = R.can_undo && !!rcUndoMode && rcUndoMode === st.output.mode;
    if (R.step === 'setup' || R.step === 'idle') R.positions = settings.values.room_correction.positions;
  }
  function rcMeter() {
    const R = rcState();
    const tick = () => { if (R.step !== 'setup') return; const quiet = rcMode === 'quiet'; R.mic.level = R.mic.present ? 'ok' : 'none'; R.mic.rms_db = R.mic.present ? (quiet ? -82 : -52) : null; R.mic.peak_db = R.mic.present ? (quiet ? -69.5 : -40) : null; rcRefresh(); push(); };
    tick(); rcTimers.push(setInterval(tick, 400));
  }
  function rcSweep(pos) {
    const R = rcState(); Object.assign(R, { step: 'measure', position: pos, error: null, progress: 0, channel: 'L', phase: 'SWEEP L' });
    let n = 0; push();
    const t = setInterval(() => {
      n++; R.progress = (n % 5) / 5 || 0.99;
      if (n === 5) { R.channel = 'R'; R.phase = 'SWEEP R'; R.progress = 0; }
      if (n === 5 && rcMode === 'weak' && !dev.rcWeakDone) { dev.rcWeakDone = true; clearInterval(t); R.error = 'SIGNAL TOO WEAK (SNR 12 DB): RAISE THE VOLUME OR THE MIC GAIN'; R.phase = 'ERROR'; R.mic.level = 'low'; push(); return; }
      if (n >= 10) { clearInterval(t); rcAfter(pos); return; }
      push();
    }, 60);
    rcTimers.push(t);
  }
  function rcAfter(pos) {
    const R = rcState(); R.done[pos - 1] = true; R.channel = null; R.progress = 1;
    const missing = R.done.map((d, i) => (d ? 0 : i + 1)).filter(Boolean);
    if (missing.length) { R.step = 'move'; R.next_position = missing[0]; push(); return; }
    R.step = 'design'; R.phase = 'DESIGNING'; push();
    rcTimers.push(setTimeout(rcDesign, 150));
  }
  function rcDesign() {
    const R = rcState(), rc = settings.values.room_correction;
    const freqs = Array.from({ length: 120 }, (_, i) => +(20 * 2 ** (i / 12)).toFixed(1));
    const mode = (f, f0, g, w) => g * Math.exp(-((Math.log2(f / f0)) ** 2) / (2 * w * w));
    const measured = freqs.map(f => +(mode(f, 45, 8, 0.12) + mode(f, 110, 5, 0.15) + mode(f, 70, -4, 0.1)).toFixed(1));
    const corrected = freqs.map((f, i) => +(f > rc.max_hz ? measured[i] : measured[i] * 0.2).toFixed(1));
    const flat = rcMode === 'flat';                       // ?rc=flat: already within tolerance, the design finds nothing to correct
    const bands = flat ? [] : [{ freq: 45, q: 3.2, gain: -6.4 }, { freq: 110, q: 2.4, gain: -4 }, { freq: 70, q: 1.5, gain: 2.2 }];
    R.result = { freqs, measured, corrected, target: freqs.map(() => 0), bands, preamp_db: flat ? 0 : -1.5, outliers: [], issues: [], level_match_db: -1.2, limit_hz: rc.max_hz, target_name: rc.target,
      positions: R.positions, uncalibrated: !rc.cal_file, min_hz: rc.min_hz, max_boost_db: rc.max_boost_db };
    R.warnings = rc.cal_file ? [] : ['UNCALIBRATED MIC'];
    R.step = 'result'; R.phase = ''; R.preview = 'on'; push();
  }
  const handlers = {
    'net.scan': a => {
      dev.netCalls.push({ cmd: 'scan', ...a }); needNet();
      if (!nm.wifiOn) throw new Error('WI-FI IS OFF');
      return Object.entries(NETS).map(([ssid, [signal, security]]) => ({ ssid, signal, security, known: nm.known.includes(ssid), active: nm.ssid === ssid }))
        .sort((x, y) => y.signal - x.signal);
    },
    'net.connect': async a => {
      dev.netCalls.push({ cmd: 'connect', ...a }); needNet();
      if (a.iface === 'ethernet') { nm.eth = true; return netSync(); }
      const n = NETS[a.ssid]; if (!n) throw new Error('NETWORK NOT FOUND');
      nm.error = null;
      if (dev.netDelay) { nm.connecting = a.ssid; netSync(); await new Promise(r => setTimeout(r, dev.netDelay)); nm.connecting = null; }   // dev.netDelay: a slow attempt (the top bar shows WIFI CONNECTING...)
      if (!nm.known.includes(a.ssid)) {
        if (n[1] && a.psk !== n[2]) { nm.error = { ssid: a.ssid, reason: 'WRONG PASSWORD' }; netSync(); throw new Error('WRONG PASSWORD'); }
        nm.known.push(a.ssid);
      }
      nm.ssid = a.ssid; netSync();
    },
    'net.forget': a => { dev.netCalls.push({ cmd: 'forget', ...a }); needNet(); nm.known = nm.known.filter(x => x !== a.ssid); if (nm.ssid === a.ssid) nm.ssid = null; netSync(); },
    'net.disconnect': a => { dev.netCalls.push({ cmd: 'disconnect', ...a }); needNet(); if (a.iface === 'ethernet') nm.eth = false; else nm.ssid = null; netSync(); },
    'net.wifi_enabled': a => { dev.netCalls.push({ cmd: 'wifi_enabled', ...a }); needNet(); nm.wifiOn = !!a.on; if (!a.on) nm.ssid = null; netSync(); },
    'net.ipconfig': a => {
      dev.netCalls.push({ cmd: 'ipconfig', ...a }); needNet();
      const k = a.iface === 'ethernet' ? 'ethernet' : 'wifi';
      if (k === 'wifi' && !nm.ssid) throw new Error('CONNECT TO A WI-FI NETWORK FIRST');
      if (a.method === 'dhcp') netIp[k] = { method: 'dhcp', ip: k === 'wifi' ? '192.168.1.50' : '192.168.1.60', prefix: 24, gateway: '192.168.1.1', dns: ['192.168.1.1'] };
      else netIp[k] = { method: 'static', ip: a.address, prefix: a.prefix, gateway: a.gateway || null, dns: a.dns || [] };
      netSync();
    },
    'browse.open': sp('open', a => browsePage(a.path, a.offset || 0, { ...dev, st })),
    'browse.search': sp('search', a => { dev.searches.push({ ...a }); return a.source === 'youtube' ? youtubeSearch(a.q, a.types, a.offset || 0) : a.source === 'nas' ? nasSearch(a.q, a.types, a.offset || 0, st) : searchPage(a.q, a.types, a.offset || 0); }),
    'browse.play': a => {
      dev.plays.push({ ...a });
      const uri = a.uri || a.path;
      if (String(uri).startsWith('nas:')) return nasPlay(a, uri);
      if (String(uri).startsWith('youtube:')) {
        const q = mq.youtube, t = ytSeen.get(uri) || ytItem('mock', +String(uri).slice(-4));
        if (a.action === 'next' || a.action === 'queue') { if (q.cur != null) { q.list.splice(a.action === 'next' ? q.cur + 1 : q.list.length, 0, t); pushQueue('youtube'); return { action: a.action, added: 1, audio: !!a.audio }; } }
        q.list = [t]; q.cur = 0;
        Object.assign(st.now, { source: 'youtube', title: t.name, artist: t.subtitle, album: '', duration: t.duration_ms / 1000, position: 0, playing: true, cover_url: null, uri });
        sync(true); pushQueue('youtube'); return { action: 'now', added: 1, audio: !!a.audio };
      }
      if (a.action === 'next' || a.action === 'queue') {
        const n = /^spotify:(album|playlist):/.test(uri) ? (uri.includes('chill') ? 60 : 9) : 1;
        mq.spotify.queued.push(...Array.from({ length: Math.min(n, 50) }, (_, k) => trk(40 + mq.spotify.queued.length + k)));
        pushQueue('spotify');
        return { action: a.action, added: Math.min(n, 50), capped: n > 50 };
      }
      st.now.source = 'spotify'; st.now.playing = true; sync(true);
      return a.action === 'from_here' ? { action: 'from_here', mode: 'context' } : { action: 'now' };
    },
    'browse.favourite': a => {
      dev.favCalls.push({ ...a });
      if (!/^spotify:playlist:[A-Za-z0-9]+$/.test(a.uri || '')) throw new Error('not a Spotify playlist: ' + a.uri);
      const on = a.on == null ? !dev.favs.includes(a.uri) : !!a.on;
      dev.favs = dev.favs.filter(u => u !== a.uri);
      if (on) dev.favs.push(a.uri);
      favSave(dev.favs);
      return { favourite: on, count: dev.favs.length };
    },
    'browse.recent_queries': a => {
      const q = (a.add || '').trim(), k = a.source === 'youtube' ? 'recentYt' : 'recent', cap = k === 'recentYt' ? 20 : 8;     // impl-lib: YouTube keeps its own 20
      if (a.clear) dev[k] = [];
      if (q) dev[k] = [q, ...dev[k].filter(x => x.toLowerCase() !== q.toLowerCase() && !q.toLowerCase().startsWith(x.toLowerCase()))].slice(0, cap);
      return [...dev[k]];
    },
    'youtube.stop': () => { Object.assign(mq.youtube, { list: [], cur: null }); Object.assign(st.now, { title: '', artist: '', playing: false }); sync(true); pushQueue('youtube'); },
    'youtube.video': () => { st.youtube.video_hidden = false; push(); },
    'queue.get': a => queuePayload(a.source || st.now.source),
    'queue.jump': a => {
      dev.queueCalls.push({ cmd: 'jump', ...a });
      if ((a.source || st.now.source) === 'nas') return nasQ(a, q => { q.cur = nasIdx(q, a); nasShow(); });
      const q = mq.spotify;
      const row = queuePayload('spotify').upcoming.find(r => r.id === a.id || r.index === a.index);
      if (!row) throw new Error('that track is no longer in the queue');
      const all = [...q.queued, ...q.context, ...q.autoplay], t = all[row.index];       // Soloist: index + 1 skip_next commands, queued tracks first
      const nq = Math.min(q.queued.length, row.index + 1), nc = Math.min(q.context.length, Math.max(0, row.index + 1 - q.queued.length));
      q.queued = q.queued.slice(nq); q.context = q.context.slice(nc);
      Object.assign(st.now, { title: t.name, artist: String(t.subtitle || '').split(' · ')[0], duration: Math.round(t.duration_ms / 1000), position: 0, playing: true, source: 'spotify' });
      sync(true); pushQueue('spotify');
    },
    'queue.remove': a => { dev.queueCalls.push({ cmd: 'remove', ...a }); nasQ(a, q => { const k = nasIdx(q, a); q.list.splice(k, 1); if (q.cur != null && k < q.cur) q.cur--; }); },
    'queue.move': a => { dev.queueCalls.push({ cmd: 'move', ...a }); nasQ(a, q => { const s0 = q.cur == null ? 0 : q.cur + 1, [t] = q.list.splice(s0 + a.from, 1); q.list.splice(s0 + a.to, 0, t); }); },
    'queue.clear': a => { dev.queueCalls.push({ cmd: 'clear', ...a }); nasQ(a, q => { q.list.length = q.cur == null ? 0 : q.cur + 1; }); },
    'queue.shuffle': a => { dev.queueCalls.push({ cmd: 'shuffle', ...a }); nasQ(a, q => { q.random = !!a.on; }); },
    'queue.repeat': a => { dev.queueCalls.push({ cmd: 'repeat', ...a }); nasQ(a, q => { q.repeat = a.mode; }); },
    'nas.discover': a => {
      dev.nasCalls.push({ cmd: 'discover', ...a });
      const found = { smb: [{ type: 'smb', name: 'FILESERVER', host: '192.168.1.20' }, { type: 'smb', name: 'PI NAS', host: '192.168.1.30' }], nfs: [{ type: 'nfs', name: 'NFS BOX', host: '192.168.1.40' }],
        dlna: [{ type: 'dlna', name: 'Living Room MiniDLNA', host: '192.168.1.50', udn: 'uuid:abc-123', location: 'http://192.168.1.50:8200/rootDesc.xml' }] }[a.type];
      if (!found) throw new Error('TYPE MUST BE SMB, NFS OR DLNA');
      return { servers: dev.nasNone ? [] : found, message: null };
    },
    'nas.shares': a => {
      dev.nasCalls.push({ cmd: 'shares', ...a });
      if (a.type === 'smb') { if (a.password === 'wrong') throw new Error('WRONG USERNAME OR PASSWORD'); return [{ name: 'Music', comment: 'Family music' }, { name: 'photos', comment: '' }]; }
      return [{ path: '/export/music', clients: '192.168.1.0/24' }, { path: '/export/video', clients: '*' }];
    },
    'nas.test': a => {
      dev.nasCalls.push({ cmd: 'test', ...a });
      if (a.password === 'wrong') throw new Error('WRONG USERNAME OR PASSWORD');
      if (a.host === 'bad') throw new Error('CANNOT REACH THE SERVER');
      return { ok: true, message: a.type === 'dlna' ? 'MEDIA SERVER FOUND' : a.type === 'nfs' ? 'EXPORT FOUND' : 'SHARE OPENED' };
    },
    'nas.add': a => {
      dev.nasCalls.push({ cmd: 'add', ...a });
      if (a.host === 'bad') throw new Error('CANNOT REACH THE SERVER');
      const name = a.name || a.share || a.host || 'NAS', id = String(name).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || a.type;
      st.nas.servers.push({ id, name, type: a.type, host: a.host || '192.168.1.50', detail: a.share || a.path || '', status: 'ok' });
      push(); return { id };
    },
    'nas.remove': a => { dev.nasCalls.push({ cmd: 'remove', ...a }); st.nas.servers = st.nas.servers.filter(s => s.id !== a.id); push(); },
    'nas.rescan': a => { dev.nasCalls.push({ cmd: 'rescan', ...a }); return { started: a.id ? 1 : st.nas.servers.length }; },
    'spotify.login': () => { st.spotify = { ...st.spotify, ...spotifyState(true), engine: st.spotify.engine }; dev.logins = (dev.logins || 0) + 1; push(); },
    'spotify.logout': () => { st.spotify = { ...st.spotify, ...spotifyState(false), engine: st.spotify.engine }; push(); },
    'volume.set': a => { dev.volCalls.push({ cmd: 'set', db: a.db }); st.volume.db = Math.max(st.volume.min_db, Math.min(st.volume.max_db, a.db)); vol(); push(); },
    'volume.step': a => { dev.volCalls.push({ cmd: 'step', steps: a.steps }); handlers['volume.set']({ db: st.volume.db + a.steps }); },
    'volume.mute': a => { st.volume.muted = !!a.on; vol(); push(); },
    'transport.seek': a => { if (!['spotify', 'youtube', 'nas'].includes(st.now.source)) throw new Error('seek is only available for Spotify, YouTube and NAS'); dev.seekCalls.push(a.position); st.now.position = a.position; sync(true); },
    'transport.toggle': () => { st.now.position = pos(); st.now.playing = !st.now.playing; if (st.now.source === 'bluetooth') st.bluetooth.playing = st.now.playing; sync(true); },
    'transport.play': () => { st.now.playing = true; sync(); }, 'transport.pause': () => { st.now.playing = false; sync(); },
    'transport.next': () => { if (st.now.source === 'bluetooth') return; loadTrack(ti + 1); st.now.playing = true; sync(true); },
    'transport.prev': () => { if (st.now.source === 'bluetooth') return; loadTrack(ti - 1); st.now.playing = true; sync(true); },
    'source.select': a => { if (a.source === 'usb') { if (!st.usb.available) throw new Error('NO USB AUDIO INPUTS'); dev.usbCalls.push({ cmd: 'select', ...a }); usbPlay(a.device); } else if (a.source === 'bluetooth') btNow(); else { if (st.now.source === 'bluetooth' || st.now.source === 'usb') Object.assign(st.now, { device: undefined, title: '', artist: '', album: '', duration: 0, playing: false }); st.now.source = a.source; } push(); pushQueue(a.source); },
    'bt.pair_start': a => {
      if (!st.bluetooth.available) throw new Error('BLUETOOTH NOT AVAILABLE');
      dev.btCalls.push({ cmd: 'pair_start', ...a });
      const secs = a.seconds || settings.values.bluetooth.pair_window_s;
      clearTimeout(btTimer); btTimer = setTimeout(btPairEnd, secs * 1000);
      st.bluetooth.pairing = { active: true, until: nowS() + secs }; push(); return { until: st.bluetooth.pairing.until };
    },
    'bt.pair_confirm': a => {
      const c = st.bluetooth.confirm; dev.btCalls.push({ cmd: 'pair_confirm', ...a });
      if (!c) throw new Error('NO PAIRING TO CONFIRM');
      clearTimeout(btPromptTimer); st.bluetooth.confirm = null;
      if (a.accept) { st.bluetooth.devices.push({ addr: c.addr, name: c.name, paired: true, connected: false, trusted: true }); btPairEnd(); } else push();
    },
    'bt.pair_cancel': () => { dev.btCalls.push({ cmd: 'pair_cancel' }); btPairEnd(); },
    'usb.play': a => { dev.usbCalls.push({ cmd: 'play', ...a }); if (!st.usb.inputs.some(i => i.id === a.device)) throw new Error('NO SUCH USB INPUT'); usbPlay(a.device); push(); },
    'usb.set_input': a => {
      dev.usbCalls.push({ cmd: 'set_input', ...a }); const i = st.usb.inputs.find(x => x.id === a.device); if (!i) throw new Error('NO SUCH USB INPUT');
      if ('trim_db' in a) { if (!(a.trim_db >= -12 && a.trim_db <= 12)) throw new Error('trim_db must be a number in -12..12'); i.trim_db = +a.trim_db; }
      if ('auto_switch' in a) i.auto_switch = !!a.auto_switch;
      setPath('usb.inputs', Object.fromEntries(st.usb.inputs.filter(x => x.trim_db || x.auto_switch).map(x => [x.id, { trim_db: x.trim_db, auto_switch: x.auto_switch }]))); pushSettings(); push();
      return { device: i.id, trim_db: i.trim_db, auto_switch: i.auto_switch };
    },
    'bt.forget': a => { dev.btCalls.push({ cmd: 'forget', ...a }); const b = st.bluetooth; b.devices = b.devices.filter(d => d.addr !== a.addr); btSync(); if (st.now.source === 'bluetooth') btNow(); push(); },
    'bt.connect': a => { dev.btCalls.push({ cmd: 'connect', ...a }); const d = st.bluetooth.devices.find(x => x.addr === a.addr); if (!d) throw new Error('COULD NOT CONNECT'); d.connected = true; btSync(); if (st.now.source === 'bluetooth') btNow(); push(); },
    'bt.disconnect': a => { dev.btCalls.push({ cmd: 'disconnect', ...a }); const d = st.bluetooth.devices.find(x => x.addr === a.addr); if (!d) throw new Error('COULD NOT DISCONNECT'); d.connected = false; btSync(); if (st.now.source === 'bluetooth') btNow(); push(); },
    'settings.set': a => {
      if (a.key.startsWith('outputs.')) {                      // ui:false keys are refused for the UI (settings.stage_value, origin ui) and the value is checked like the backend does
        const sc = SCHEMA[a.key];
        if (!sc || sc.ui === false) throw new Error(`${a.key} cannot be changed from the UI`);
        const err = sc.check === 'output2' ? checkOutput(a.value, 2, 2) : sc.check === 'output12' ? checkOutput(a.value, 1, 2) : null;
        if (err) throw new Error(`${a.key}: ${err}`);
        const cur = settings.values.outputs[a.key.slice(8)];      // mains / sub / headphones: device and channels are locked (settings.stage_value)
        if (cur && (a.value.device !== cur.device || JSON.stringify(a.value.channels) !== JSON.stringify(cur.channels))) throw new Error(`${a.key}: device and channels are fixed (only trim, delay and mute can be changed)`);
      }
      const sk = SCHEMA[a.key];
      if (sk?.type === 'string' && (typeof a.value !== 'string' || (sk.max_len && a.value.length > sk.max_len) || (sk.min_len && a.value.length < sk.min_len))) throw new Error(`${a.key}: invalid text`);
      dev.sets.push({ key: a.key, value: a.value });
      const prev = a.key.split('.').reduce((o, k) => o?.[k], settings.values);
      setPath(a.key, a.value);
      if (a.key.startsWith("room_correction.")) { rcState(); rcRefresh(); push(); }
      if (a.key === 'output.mode') { st.output.mode = a.value; st.output.label = LABEL[a.value]; if (st.roomcorr) rcRefresh(); push(); }
      if (a.key === 'dsp.bypass') { st.dsp.bypass = !!a.value; push(); }
      if (['dsp.bands', 'dsp.bass_db', 'dsp.treble_db'].includes(a.key)) {         // hand edits make the preset "custom" (or one it now equals)
        const d = settings.values.dsp, cur = JSON.stringify({ bands: d.bands, bass_db: d.bass_db, treble_db: d.treble_db });
        d.preset = st.dsp.preset = Object.keys(d.presets).find(n => JSON.stringify({ bands: d.presets[n].bands, bass_db: d.presets[n].bass_db, treble_db: d.presets[n].treble_db }) === cur) || 'custom';
        push();
      }
      if (a.key.startsWith('outputs.')) { syncDevices(); push(); }
      pushSettings(); return sk?.apply || 'live';
    },
    // same rules as controller.set_extra_output / remove_extra_output
    'outputs.set_extra': a => {
      dev.outputCalls.push({ cmd: 'set_extra', ...a });
      const o = settings.values.outputs, cur = o.extra[a.name];
      if (!/^[a-z][a-z0-9_]{0,15}$/.test(a.name || '') || ['mains', 'vu', 'sub', 'headphones'].includes(a.name)) throw new Error(`extra output name ${JSON.stringify(a.name)} must be lowercase a-z 0-9 _ (max 16) and not a fixed output`);
      const nw = { device: a.device ?? cur?.device, channels: a.channels ?? cur?.channels, trim_db: a.trim_db ?? cur?.trim_db ?? 0, delay_ms: a.delay_ms ?? cur?.delay_ms ?? 0, mute: a.mute ?? cur?.mute ?? false };
      const source = a.source ?? cur?.source ?? 'mains';
      if (!['mains', 'sub', 'headphones'].includes(source)) throw new Error("source must be one of ['mains', 'sub', 'headphones']");
      if (nw.device == null || nw.channels == null) throw new Error('outputs.set_extra needs device and channels for a new output');
      const d = st.devices.find(x => x.id === nw.device && x.role);
      if (!d) throw new Error(`${JSON.stringify(nw.device)} is not a known device (plug the card in once so it is registered)`);
      if (d.role === 'primary') throw new Error('extra outputs go to other cards than the primary; use the fixed outputs for the primary');
      if (Array.isArray(nw.channels) && nw.channels.length && Math.max(...nw.channels) >= d.channels) throw new Error(`${d.name} has ${d.channels} output channel(s)`);
      const err = checkOutput(nw, 1, 2); if (err) throw new Error(`${a.name}: ${err}`);
      if (!cur && Object.keys(o.extra).length >= 4) throw new Error('at most 4 extra outputs');
      const all = { mains: o.mains, vu: o.vu, sub: o.sub, headphones: o.headphones, ...o.extra, [a.name]: nw };
      for (const [k, x] of Object.entries(all)) if (k !== a.name && x.device === nw.device && x.channels.some(c => nw.channels.includes(c))) throw new Error(`outputs ${JSON.stringify(k)} and ${JSON.stringify(a.name)} share a channel of ${nw.device}`);
      nw.source = source; o.extra[a.name] = nw; syncDevices(); pushSettings(); push();
      return { name: a.name, output: nw };
    },
    'outputs.remove_extra': a => {
      dev.outputCalls.push({ cmd: 'remove_extra', ...a });
      const o = settings.values.outputs;
      if (!o.extra[a.name]) throw new Error(`no extra output ${JSON.stringify(a.name)}`);
      delete o.extra[a.name]; syncDevices(); pushSettings(); push();
      return { name: a.name };
    },
    'dsp.bypass': a => { st.dsp.bypass = settings.values.dsp.bypass = !!a.on; pushSettings(); push(); },
    'dsp.preset': a => {
      const p = settings.values.dsp.presets[a.name]; if (!p) throw new Error('unknown preset ' + JSON.stringify(a.name));
      Object.assign(settings.values.dsp, structuredClone(p)); st.dsp.preset = a.name; pushSettings(); push();
    },
    // same rules as backend settings.normalize_preset_name; a preset holds bands, bass and treble only
    'dsp.preset_save': a => {
      dev.dspCalls.push({ cmd: 'preset_save', ...a });
      const name = String(a.name ?? '').trim().replace(/ +/g, ' ').toUpperCase(), d = settings.values.dsp;
      if (!name) throw new Error('preset name is empty');
      if (name.length > 16) throw new Error('preset name is longer than 16 characters');
      if (!/^[A-Z0-9][A-Z0-9 .+_-]*$/.test(name)) throw new Error('preset name may only use A-Z 0-9 space . + - _');
      if (Object.keys(PRESETS).some(n => n.toUpperCase() === name)) throw new Error(name + ' is a built-in preset and cannot be overwritten');
      const replaced = st.dsp.user_presets.includes(name);
      if (!replaced && st.dsp.user_presets.length >= 20) throw new Error('at most 20 saved presets');
      d.presets[name] = { bands: structuredClone(d.bands), bass_db: d.bass_db, treble_db: d.treble_db };
      if (!replaced) st.dsp.user_presets.push(name);
      d.preset = st.dsp.preset = name; pushSettings(); push(); return { name, replaced };
    },
    'dsp.preset_delete': a => {
      dev.dspCalls.push({ cmd: 'preset_delete', ...a });
      const name = String(a.name ?? '').trim().toUpperCase();
      if (Object.keys(PRESETS).some(n => n.toUpperCase() === name)) throw new Error(name + ' is a built-in preset and cannot be deleted');
      if (!st.dsp.user_presets.includes(name)) throw new Error('unknown preset ' + JSON.stringify(name));
      delete settings.values.dsp.presets[name]; st.dsp.user_presets = st.dsp.user_presets.filter(n => n !== name);
      if (st.dsp.preset === name) st.dsp.preset = settings.values.dsp.preset = 'custom';
      pushSettings(); push(); return { name };
    },
    'dsp.clip_reset': () => { dev.dspCalls.push({ cmd: 'clip_reset' }); st.dsp.clip = { count: 0, last_at: null }; st.dsp.clipped = false; push(); },
    'display.wake': () => { dev.wakes++; if (st.display.power !== 'on') { st.display.power = 'on'; push(); } },
    'display.sleep': () => { st.display.power = 'off'; push(); },
    'display.standby': () => { st.standby = true; st.display.power = 'off'; push(); },
    // sleep timer: remaining_s is as of the push (the shell counts down from there); window.amberMock.expireSleep() lets it run out
    'sleep.set': a => {
      const m = Number(a.minutes); if (!(m >= 0 && m <= 480)) throw new Error('minutes must be 0..480');
      dev.sleepCalls.push(m); st.sleep = { minutes: m, remaining_s: m * 60 }; push(); return { minutes: m };
    },
    'input.grab': a => { grabbed = !!a.on; },
    'app.home': () => {}, 'shell.ready': () => { dev.shellReady = (dev.shellReady || 0) + 1; }, 'osk.toggle': () => {}, 'osk.show': () => {}, 'osk.hide': () => {},
    // ?update=available|offline|fail: what the next CHECK finds (offline/fail: status failed). window.amberMock.dev.updateCalls records the commands.
    'update.check': async () => {
      dev.updateCalls.push('check'); st.update.status = 'checking'; st.update.error = null; push();
      await new Promise(r => setTimeout(r, 300));
      const mode = new URLSearchParams(location.search).get('update');
      if (mode === 'offline') { st.update.status = 'failed'; st.update.error = 'cannot reach the update server (offline?)'; }
      else { Object.assign(st.update, mode === 'available' ? { status: 'available', behind: 2, available: 'b123456', changelog: ['Fix the NAS add flow', 'Bigger NOW text'] } : { status: 'up_to_date', behind: 0, available: null, changelog: [] }, { last_checked: nowS(), error: null }); }
      push(); return { current: st.update.current, available: st.update.available, behind: st.update.behind, checked_at: st.update.last_checked };
    },
    'update.apply': () => {
      if (st.update.status !== 'available') throw new Error('no update available: run CHECK FOR UPDATES first');
      dev.updateCalls.push('apply'); st.update.status = 'applying'; push();
      if (new URLSearchParams(location.search).get('update') === 'fail') setTimeout(() => { st.update.status = 'failed'; st.update.error = 'the update failed (exit-code, exit 1); see: journalctl -u amber-update.service'; push(); }, 600);
    },
    // OS updates (apt). ?os=waiting: the next OS check finds 3 security, 4 other and 2 held-back packages; ?os=offline: it fails; ?os=playing: refused
    // (playback); ?os=reboot: starts with a reboot needed; ?os=ifail: the install fails. window.amberMock.dev.updateCalls gets 'os_check' / 'os_install'.
    'update.os_check': async () => {
      const q = new URLSearchParams(location.search).get('os'), o = st.update.os;
      dev.updateCalls.push('os_check');
      if (q === 'playing') throw new Error('PLAYBACK IS RUNNING: CHECK WHEN IT HAS STOPPED');
      o.status = 'checking'; o.error = null; push();
      await new Promise(r => setTimeout(r, 300));
      if (q === 'offline') { o.status = 'failed'; o.error = 'Temporary failure resolving deb.debian.org'; }
      else Object.assign(o, q === 'waiting' ? { security: 3, other: 4, held: ['linux-image-rpi-2712', 'pipewire'], held_n: 2, total: 9 } : {}, { status: 'idle', checked_at: nowS(), error: null });
      push(); return { ...o };
    },
    'update.os_install': () => {
      const o = st.update.os;
      if (!o.total) throw new Error('no OS updates waiting: run CHECK FOR UPDATES first');
      dev.updateCalls.push('os_install'); o.status = 'applying'; o.error = null; push();
      setTimeout(() => {
        if (new URLSearchParams(location.search).get('os') === 'ifail') { o.status = 'failed'; o.error = 'dpkg was interrupted'; o.last_install = { at: nowS(), ok: false, n: 0, auto: false, error: 'dpkg was interrupted' }; }
        else { o.last_install = { at: nowS(), ok: true, n: o.total, auto: false, error: null }; Object.assign(o, { status: 'idle', security: 0, other: 0, held: [], held_n: 0, total: 0, reboot_required: o.held_n > 0 }); }
        push();
      }, 600);
    },
    // update.install: the installer on the current checkout (APPLY for the sample rate). ?update=fail: it fails after 600 ms. dev.updateCalls gets 'install'.
    'update.install': () => {
      if (st.update.status === 'applying') throw new Error('an update is already being installed');
      dev.updateCalls.push('install'); st.update.status = 'applying'; st.update.error = null; push();
      if (new URLSearchParams(location.search).get('update') === 'fail') setTimeout(() => { st.update.status = 'failed'; st.update.error = 'the update failed (exit-code, exit 1); see: journalctl -u amber-update.service'; push(); }, 600);
      else if (!dev.holdInstall) setTimeout(() => { st.audio.running['audio.sample_rate'] = settings.values.audio.sample_rate; st.update.status = 'up_to_date'; push(); }, 300);   // the installer finished; the backend re-read the rate
    },
    // both lists are read by tests: dev.systemCalls (update screen), dev.sysCalls (apply sub-menu); a restart / reboot makes the saved values the running ones
    'system.reboot': () => { dev.systemCalls.push('reboot'); dev.sysCalls = (dev.sysCalls || []).concat('reboot'); runNow(); },
    'system.restart': () => { dev.systemCalls.push('restart'); dev.sysCalls = (dev.sysCalls || []).concat('restart'); runNow(); },
    // ---- room correction wizard (SYS > ROOM CORRECTION). ?rc=nomic: no capture device, ?rc=quiet: an uncabled input's noise floor, ?rc=nolan: no network address, ?rc=weak: the first sweep is too quiet, ?rc=cal: a calibration file is active, ?rc=flat: the result has no bands (nothing to correct).
    // window.amberMock.dev.rcCalls records the commands; a sweep takes 300 ms per channel here; dev.rcPlaying = true simulates other audio playing.
    'rc.status': () => rcState(),
    'rc.devices': () => { rcCall('devices'); rcRefresh(); push(); return rcDevices(); },
    'rc.start': () => {
      rcCall('start'); rcStopTimers(); const R = rcState(); rcReset(); R.step = 'setup'; R.positions = settings.values.room_correction.positions; rcRefresh(); rcMeter(); push();
    },
    'rc.next': () => {
      rcCall('next'); const R = rcState();
      if (R.step === 'setup') { if (!R.checks.can_start) throw new Error(R.mic.present ? 'STOP THE OTHER AUDIO FIRST' : 'NO CAPTURE DEVICE'); rcStopTimers(); R.done = Array(R.positions).fill(false); rcSweep(1); }
      else if (R.step === 'move') rcSweep(R.next_position);
      else throw new Error('NOTHING TO CONTINUE');
    },
    'rc.measure': a => {
      rcCall('measure', a); const R = rcState();
      if (!['measure', 'move', 'result'].includes(R.step)) throw new Error('NOTHING TO MEASURE');
      const p = a.position || (R.step === 'move' ? R.next_position : R.position) || 1;
      if (p < 1 || p > R.positions) throw new Error('NO SUCH POSITION');
      R.done[p - 1] = false; R.result = null; rcSweep(p);
    },
    'rc.cancel': () => { rcCall('cancel'); rcStopTimers(); rcReset(); rcState().step = 'idle'; push(); },
    'rc.preview': a => {
      rcCall('preview', a); const R = rcState();
      if (!['result', 'applied'].includes(R.step)) throw new Error('NO CORRECTION TO COMPARE');
      R.preview = (a.on === undefined ? R.preview !== 'on' : !!a.on) ? 'on' : 'off'; push(); return R.preview;
    },
    'rc.apply': () => {
      rcCall('apply'); const R = rcState();
      if (R.step !== 'result') throw new Error('NOTHING TO APPLY');
      const r = R.result;
      if (!r.bands.length && !(r.preamp_db < -0.05)) throw new Error('NOTHING TO CORRECT: WITHIN TOLERANCE OF THE TARGET');
      rcUndo = { ...R.active }; rcUndoMode = st.output.mode;
      R.step = 'applied'; R.preview = 'on'; R.can_undo = true;
      R.active = rcProfiles[st.output.mode] = { mode: st.output.mode, has: true, enabled: true, bands: r.bands.length, created: nowS(), limit_hz: r.limit_hz, target: r.target_name, positions: r.positions, preamp_db: r.preamp_db, uncalibrated: r.uncalibrated };
      settings.values.room_correction.enabled = true; pushSettings(); push(); return { bands: r.bands.length, mode: st.output.mode };
    },
    'rc.discard': () => { rcCall('discard'); const R = rcState(); if (R.step !== 'result') throw new Error('NOTHING TO DISCARD'); rcReset(); R.step = 'idle'; push(); },
    'rc.done': () => { rcCall('done'); const R = rcState(); if (R.step !== 'applied') throw new Error('NOTHING TO FINISH'); rcReset(); R.step = 'idle'; push(); },
    'rc.undo': () => {
      rcCall('undo'); const R = rcState(); if (!R.can_undo) throw new Error('NOTHING TO UNDO');
      if (rcUndo && rcUndo.has) rcProfiles[st.output.mode] = rcUndo; else delete rcProfiles[st.output.mode];
      R.can_undo = false; rcReset(); R.step = 'idle'; rcRefresh(); push();
    },
    'rc.disable': () => { rcCall('disable'); settings.values.room_correction.enabled = false; rcState().active.enabled = false; Object.values(rcProfiles).forEach(p => { p.enabled = false; }); pushSettings(); push(); },
    'rc.cal_open': () => { rcCall('cal_open'); const c = rcState().cal; if (!c.lan.length) throw new Error('NO NETWORK ADDRESS: CONNECT WI-FI OR ETHERNET'); c.pending = null; c.error = null; c.window = { open: true, remaining_s: 120 }; push(); return { seconds: 120, urls: c.lan }; },
    'rc.cal_close': () => { rcCall('cal_close'); rcState().cal.window = { open: false, remaining_s: 0 }; push(); },
    'rc.cal_accept': a => {
      rcCall('cal_accept', a); const c = rcState().cal, p = c.pending;
      if (!p) throw new Error('NO FILE WAITING');
      if (!['0', '90'].includes(a.orientation)) throw new Error('ORIENTATION MUST BE 0 OR 90');
      if (p.serial_mismatch && a.confirm !== true) throw new Error('SERIAL ' + p.serial + ' IS NOT THE CONNECTED MIC (' + p.mic_serial + '): CONFIRM');
      const name = `umik1-${p.serial}-${a.orientation}deg.txt`;
      c.files = c.files.filter(f => f.name !== name).concat({ name, serial: p.serial, orientation: a.orientation, f_lo: p.f_lo, f_hi: p.f_hi });
      c.active = name; settings.values.room_correction.cal_file = name; c.pending = null; rcRefresh(); pushSettings(); push(); return { name };
    },
    'rc.cal_reject': () => { rcCall('cal_reject'); const c = rcState().cal; c.pending = null; c.error = null; push(); },
    'rc.cal_select': a => {
      rcCall('cal_select', a); const c = rcState().cal;
      if (!c.files.some(f => f.name === a.name)) throw new Error('NO SUCH CALIBRATION FILE');
      c.active = a.name; settings.values.room_correction.cal_file = a.name; rcRefresh(); pushSettings(); push();
    },
    'rc.cal_delete': a => {
      rcCall('cal_delete', a); const c = rcState().cal; c.files = c.files.filter(f => f.name !== a.name);
      if (c.active === a.name) { c.active = null; settings.values.room_correction.cal_file = ''; } rcRefresh(); pushSettings(); push();
    },
    // SYS > SYSTEM INFO: dev.statsCalls counts the polls; dev.stats (a test can replace it) is merged over the generated values; ?stats=data lists a second filesystem, ?stats=notemp has no thermal zone.
    'system.stats': () => {
      const n = dev.statsCalls = (dev.statsCalls || 0) + 1, q = new URLSearchParams(location.search).get('stats'), G = 1024 ** 3;
      const out = { cpu: 8 + (n * 7) % 50 + 0.4, temp: q === 'notemp' ? null : 51.3, mem: { total: 7.9 * G, used: (1.6 + (n % 5) / 10) * G, available: 5 * G },
        storage: [{ name: 'root', path: '/', total: 58 * G, used: 11.4 * G, free: 44 * G }], uptime: 3 * 86400 + 4 * 3600 + 12 * 60 + n * 2, version: 'a44826f' };
      if (q === 'data') out.storage.push({ name: 'data', path: '/home/amber/amber/data', total: 931 * G, used: 402 * G, free: 529 * G });
      return Object.assign(out, dev.stats || {});
    },
    'system.poweroff': () => { setTimeout(() => { st.display.power = 'off'; push(); }, 1200); },
  };
  function setHeadphones(on) {
    st.output.headphones = on; st.output.label = on ? 'HEADPHONES' : LABEL[st.output.mode];
    volDb[st.volume.output] = st.volume.db; st.volume.output = on ? 'headphones' : 'speakers'; st.volume.db = volDb[st.volume.output];
    push();
  }
  addEventListener('keydown', e => {
    if (e.target?.tagName === 'INPUT' || e.target?.tagName === 'TEXTAREA') return;      // typing in a field is not a dev key
    if (e.key === 'h') setHeadphones(!st.output.headphones);
    else if (e.key === 'n') handlers['transport.next']();
    else if (e.key === 'd') { st.display.power = 'dim'; push(); }
    else if (e.key === 'o') { st.display.power = 'off'; push(); }
    else if (e.key === 'w') { st.display.power = 'on'; push(); }
  });

  const usbUnplug = () => {
    const p = st.usb.inputs.find(i => i.state === 'playing'); st.usb.inputs = [];
    if (p) { Object.assign(st.usb, { state: 'error', error: p.name.toUpperCase() + ' UNPLUGGED', level_db: null }); st.now.playing = false; st.now.device = null; }
    usbRefresh(); push();
  };
  const expireSleep = () => { if (!st.sleep.minutes) return; st.sleep = { minutes: 0, remaining_s: 0 }; st.now.playing = false; store.event('notice', { text: 'SLEEP TIMER: STOPPED' }); sync(true); };
  window.amberMock = { btPrompt, btPromptCancel, expireSleep, usbUnplug, handlers, queue: mq, pushQueue, event: (n, d) => store.event(n, d), dev, state: st, settings, push, pushSettings, setHeadphones, loadTrack: i => { loadTrack(i); sync(true); }, grabbed: () => grabbed };
  return {
    onopen: null,
    start() {
      rcState(); loadTrack(0); st.now.position = 100; st.now.updated_at = nowS();
      if (params.get('source') === 'bluetooth') { btNow(); st.now.position = 42; }
      store.setConnected(true); pushSettings(); push();
      timer = setInterval(() => { if (st.now.source !== 'bluetooth' && st.now.source !== 'usb' && st.now.playing && pos() >= st.now.duration) { loadTrack(ti + 1); sync(true); } }, 500);
    },
    cmd(name, args = {}) {
      const f = handlers[name]; if (!f) return Promise.reject(new Error('unknown cmd ' + name));
      if (dev.timeout && (dev.timeout === true || dev.timeout === name)) { const key = timeoutKey(name, args); return Promise.reject(Object.assign(new Error(key), { key, params: {}, timedOut: true })); }   // dev.timeout: a command that gets no answer (as link.js reports it)
      try { return Promise.resolve(f(args)); } catch (e) { return Promise.reject(e); }
    },
  };
}
