# Amber streamer: implementation contract

This file is the contract between the parts of the codebase. The design rationale lives in
the design plan ("Pi 5 Hifi Streamer: Amber UI Design Plan"); this file pins the concrete
names, paths, APIs and protocols. If you need to change something here, say so in your
report instead of silently diverging.

## Decisions taken for implementation (resolving open items)

- **Repo / clone path:** the repo is `amber`; it is cloned to `~/amber` on the Pi. Nothing may
  hard-code that path: installed files use the template variables `{{AMBER_ROOT}}`,
  `{{AMBER_USER}}`, `{{AMBER_UID}}`, `{{AMBER_HOME}}`, filled in by the installer.
- **Python package:** `src/amber/` (import name `amber`). Run with
  `.venv/bin/python -m amber.<module>`; `PYTHONPATH={{AMBER_ROOT}}/src` is set by the units.
  Python >= 3.11 (Pi OS Bookworm has 3.11, Trixie 3.13). Tests: `pytest` under `tests/`.
- **Target OS:** Raspberry Pi OS Lite 64-bit, Bookworm or Trixie. Preflight detects which and
  warns (does not fail) on anything else unless it is not aarch64 or not Debian-based.
- **Compositor:** `sway` (no bar, no wallpaper). IPC via `swaymsg`. Started by autologin on tty1
  from the login user's `~/.bash_profile` hook (`exec sway` only on tty1 and only when
  `$WAYLAND_DISPLAY` is unset).
- **Shell:** Chromium in `--app` mode (not `--kiosk`, which forces fullscreen and hides the keyboard) at `http://127.0.0.1:8080/`, launched by sway's
  config (`exec`). Chromium profile: `{{AMBER_ROOT}}/data/chromium-profile`, disk cache in `/tmp`.
- **Volume:** applied in CamillaDSP (main volume fader). The DAC8x has no hardware mixer.
  The backend keeps one remembered volume per output (speakers, headphones) and sets the
  CamillaDSP main volume when the output changes.
- **Audio routing:** every player (Chromium, mpv, Bluetooth, MPD) plays into PipeWire. The
  PipeWire default sink is the ALSA loopback `hw:Loopback,0`; CamillaDSP captures from
  `hw:Loopback,1` and plays to the DAC. MPD uses its `pipewire` output (not direct ALSA) so it
  never fights PipeWire for the loopback. Fixed sample rate from settings (default 44100, so Spotify lossless and CD rips are not resampled; PipeWire and CamillaDSP are templated from `audio.sample_rate`; a `data/settings.json` override wins).
- **No DAC yet:** `hardware.dac_present` (default `false` until the board arrives). When false,
  CamillaDSP's playback device is `type: File` writing to `/dev/null`, so the whole chain runs and
  CamillaDSP reports levels. When true, playback is the ALSA primary device of the device registry (default
  `hw:sndrpihifiberry`, see "Output model and devices"), 8 channels.
  Analog loopback rig (no DAC): `hardware.test_output.{enabled,device,pair,format}` makes playback a
  2-channel ALSA device (default `hdmi:CARD=vc4hdmi0,DEV=0`) fed by a final N->2 mixer that selects one
  output (`pair` is a logical output name); the 8-channel processing is unchanged. It stays a separate switch, not a registry device. See `tools/measure/README.md`.
- **CamillaDSP:** v3.x pinned release binary (aarch64) in `deps/binaries.json`, installed to
  `/usr/local/bin/camilladsp`. Websocket on `127.0.0.1:1234`. Started with
  `-p 1234 -a 127.0.0.1 -s {{AMBER_ROOT}}/data/camilladsp-statefile.yml`; the statefile points
  at `data/generated/active.yml`.
- **Hardware inputs:** encoder via `rotary-encoder` overlay (evdev, `REL_X`), push via
  `gpio-key` (evdev `KEY_PLAYPAUSE`), headphone detect via `gpio-key` (evdev switch
  `SW_HEADPHONE_INSERT`). The backend reads evdev with `python-evdev`; missing devices are
  normal (log once, keep running).
- **GPIO map (BCM):** the DAC8x/ADC8x combination uses GPIO 18-27 for the sound interface, so every Amber pin sits outside it.

| GPIO | Header pin | Use |
|---|---|---|
| 0, 1 | 27, 28 | HAT ID EEPROM (reserved) |
| 2, 3 | 3, 5 | I2C (reserved) |
| 5 | 29 | encoder A |
| 6 | 31 | encoder B |
| 12 | 32 | VU backlight PWM (hardware PWM0 channel 0; overlay `pwm,pin=12,func=4` only when `hardware.vu_backlight_present` is true) |
| 13 | 33 | spare hardware PWM |
| 14, 15 | 8, 10 | UART console (kept free) |
| 16 | 36 | headphone detect |
| 17 | 11 | encoder push |
| 18-27 | 12, 35, 38, 40, 15, 16, 18, 22, 37, 13 | reserved: HiFiBerry DAC8x, and a possible ADC8x add-on, use these for the I2S clocks and 4 data-out + 4 data-in lanes |

The pins are `hardware.gpio.*` in `config/defaults.json`. The settings check refuses a pin in 0-3 or 18-27, two functions on one pin, and a
backlight pin without hardware PWM (12 or 13); the installer warns if an old override sits on such a pin.

## Repo layout (who owns what)

```
amber/
├─ install.sh                 # [installer] bootstrap
├─ deps/apt.txt               # [installer]
├─ deps/requirements.txt      # [installer] (backend agent tells installer agent what it needs)
├─ deps/binaries.json         # [installer]
├─ system/                    # [installer] mirrors target FS; files are templates
│   ├─ etc/...
│   ├─ home/.bash_profile.d/amber.sh   # installed into the login user's home (see installer)
│   ├─ home/.config/systemd/user/      # amber-soloist.service, -update.service, -update.timer
│   └─ boot-config.block      # config.txt snippet (disable_splash=1; the installer also adds quiet-boot tokens to cmdline.txt; shell/index.html paints black inline: no white frame from power-on to the UI)
├─ config/defaults.json       # [core]
├─ config/schema.json         # [core]
├─ config/migrations/         # [core] m0002_*.py, m0003_*.py ... (N -> N+1)
├─ src/amber/paths.py         # [core]
├─ src/amber/jsonio.py        # [core] atomic write
├─ src/amber/settings.py      # [core]
├─ src/amber/camilla_gen.py   # [core]
├─ src/amber/backend/         # [core] aiohttp app
├─ src/amber/installer/       # [installer]
├─ shell/                     # [shell] the web UI, no build step
├─ tests/                     # each owner adds tests for its part
└─ docs/
```

`.venv/` and `data/` are gitignored. Line endings are LF everywhere (`.gitattributes`).

## Python API between installer and core

`amber.paths` (all `pathlib.Path`, derived from the package location, overridable with env
`AMBER_ROOT`):
`ROOT, CONFIG_DIR, DEFAULTS, SCHEMA, MIGRATIONS_DIR, DATA, SETTINGS, STATE, GENERATED,
ROOM_CORRECTION, BACKUPS, INSTALL_STATE, SHELL_DIR`.

`amber.jsonio`: `read_json(path, default=None)`, `atomic_write_json(path, obj)` (temp file,
fsync, rename, fsync dir).

`amber.settings`:
- `load_defaults() -> dict`, `load_schema() -> dict`, `load_user() -> dict`
- `effective() -> dict` (deep merge defaults <- user overrides)
- `get(key: str)` dotted key, from effective
- `set_value(key, value, *, origin="ui"|"cli") -> str` validates, refuses non-`ui` keys when
  origin is `ui` (raises `SettingsError`), stores only overrides, returns the `apply` level
  (`live` | `restart` | `reboot` | `install`)
- `validate(user: dict) -> list[str]` (errors)
- `needs_migration() -> bool`
- `migrate(ask=None, answers: dict|None=None) -> MigrationReport` backs up, runs
  `config/migrations/mNNNN_*.py` in order (each has `def migrate(data: dict, ctx) -> dict`;
  `ctx.ask(id, prompt, choices, default)` returns an answer), validates, writes atomically.
  `ask` is a callable the installer provides for interactive questions; without one, answers
  come from `answers` or defaults, and a required answer with no default raises.
- `missing_required() -> list[dict]` settings with `"required": true` in the schema and no
  value; each `{key, prompt, type, choices?, default?}` so the installer can ask.
- `SettingsError(Exception)`

`amber.camilla_gen`:
- `render(effective: dict, mode: str, *, headphones: bool=False) -> dict` (CamillaDSP v3 config)
- `write_all() -> list[Path]` renders every output mode into `data/generated/<mode>.yml` and
  `data/generated/active.yml` (the current mode), each with a `# GENERATED by amber - do not edit`
  header. Returns changed files (only rewrites when content differs).
- `MODES = ("sub_off", "sub_mono", "sub_stereo")`, plus headphone variant `"<mode>+hp"` is not a
  file: headphone muting is done with mixer/gain changes at runtime by the backend (see below).

The installer calls, in this order: `settings.migrate(ask=...)`, then asks
`settings.missing_required()`, then `camilla_gen.write_all()`.

## Settings file format

`config/defaults.json`: nested object; `"hardware"` section holds build-specific values
(`dac_present`, `dac_overlay` = `"hifiberry-dac8x"`, `vu_backlight_present` (default `false`), `test_output`, GPIO pins for encoder A/B, push,
headphone detect and the VU backlight, see "GPIO map"; the DAC device and channel map moved to `devices`/`outputs` in schema 3). Every other setting has a default.

`config/schema.json`:
```json
{ "schema_version": 1,
  "keys": {
    "display.glow": {"type": "enum", "values": ["off","low","medium","high"], "ui": true, "apply": "live"},
    "audio.sample_rate": {"type": "enum", "values": [44100, 48000, 96000], "ui": true, "apply": "restart"},
    "hardware.dac_present": {"type": "bool", "ui": false, "apply": "restart"}
  } }
```
Types: `bool`, `int`, `number`, `string`, `enum`, `object`, `list`. `min`/`max`/`step`/`unit`
for numbers, `label` for display. `data/settings.json` = `{"schema_version": N, "values": {...nested overrides...}}`.

## Backend (aiohttp on 127.0.0.1:8080; /cal alone on the LAN while the upload window is open)

- `GET /` and static files: `shell/`.
- `GET /api/state` -> state snapshot (same as WS `state.data`).
- `GET /api/settings` -> `{"schema": ..., "values": <effective>}`.
- `GET /api/dsp-stats` -> `{sent, skipped, restarts, ducks, last_ms}`: counters of the DSP apply strategy since backend start (verification aid).
- `GET /ws` websocket, JSON messages.
- `POST /api/log` the shell's boot watchdog reports why it is about to reload (`{kind:"boot", why, detail, attempt, ms}`); one `WARNING amber.app: shell boot: ...` journal line (same-origin only, 4 KB, 30 per minute, 204).
- `GET /nas/art?s=<server id>&u=<ref>` cover art of a NAS track (MPD `albumart`, then `readpicture`; DLNA: the item's `albumArtURI`, only from the server's own host), 404 without a picture.
- `GET/POST /cal` the microphone-calibration upload page, only while the wizard's two-minute window is open (`rc.cal_open`); 404 otherwise. One multipart text file (max 200 KB), then the window closes; the file is only parsed as numbers. The wizard's CANCEL kills the player and the recorder at once (`AlsaAudio.play_record`).

### WebSocket protocol

Each incoming `cmd` runs as its own task (`app._run_message`), so one command that hangs never blocks later commands on the same connection; the tasks are cancelled when the socket closes, a reply to a closed socket is dropped, and a command still running after 10 s is logged as a warning. Commands may therefore overlap: volume writes (`volume.set`, `volume.step`, `volume.mute`) are serialized by a lock in the controller so the DSP ends at the final state value, the others are independent or absolute. Every MPD await (`call`, `poll`, `command`) has a timeout and drops the connection on expiry.

Server -> client:
- `{"type":"state","data":{...}}` full snapshot, sent on connect and whenever anything changes
  (throttled to <= 10/s; position is interpolated client-side from `position` + `updated_at`).
- `{"type":"settings","data":{"schema":{...},"values":{...}}}` on connect and after any change.
- `{"type":"event","name":"...","data":{...}}` transient events:
  `volume` (the top bar shows `VOL -32 dB` or `MUTE` in `#st-vol` for 1.5 s after the last change, updated in place; no overlay; while mpv is fullscreen the shell is hidden, so there is no volume feedback on screen during video), `wake`, `sleep`, `dim`, `undim`, `notice` `{text, key?, params?}` (a short global message for the top bar; action confirmations are separate, see the in-view confirmation line; `key` is the English template with `{name}` placeholders and `params` its values, sent when the message has a variable part so the shell can translate it, see "Language"), `home`,
  `encoder` `{delta}` (only forwarded when the shell has "grabbed" the encoder, see `input.grab`),
  `encoder_push`, `encoder_long`.
- `{"type":"queue","data":Queue}` the queue of one source changed (S4; see "Queue screen"); sent to every client, not part of the state
  snapshot and not sent on connect (the shell asks with `queue.get`).
- `{"type":"reply","id":n,"ok":true,"result":...}` / `{"type":"reply","id":n,"ok":false,"error":"..."}`

Client -> server: `{"type":"cmd","id":n,"cmd":"<name>","args":{...}}`

| cmd | args | effect |
|---|---|---|
| `volume.set` | `{db}` | set current output volume, clamped to max/cap |
| `volume.step` | `{steps}` | +/- steps of `audio.volume_step_db` |
| `volume.mute` | `{on}` | |
| `transport.toggle` / `.play` / `.pause` / `.next` / `.prev` | | current source (MPD; Soloist when the source is `spotify` and Amber is the active Connect device, else ignored; AVRCP to the phone when it is `bluetooth`) |
| `transport.seek` | `{position}` (s) | Spotify, YouTube, NAS (MPD `seekcur`, clamped to the duration, then an immediate poll). Bluetooth and USB: error |
| `spotify.play` | `{uri}` | `spotify:track|album|playlist|episode:<id>` via Soloist; selects source `spotify` (for browse screens) |
| `spotify.auth_status` / `spotify.login` / `spotify.logout` | | Web API account: `{signed_in, display_name, scopes, unavailable, endpoints}`; login opens the sign-in window on the panel; logout deletes the token file |
| `browse.open` | `{path, offset?}` | shared browser page `{title, items, next_offset, sections?, header?, unavailable?}`, see Browse below |
| `browse.search` | `{q, source: spotify\|nas, types?, offset?}` | same Page shape (NAS: MPD `search` over the mounts + ContentDirectory `Search`) |
| `browse.play` | `{path or uri, action?: now\|next\|queue\|from_here, shuffle?: bool, from_item_id?, index?}` | Spotify, see "Browse UI and queues (S3)": `now` = Soloist `play {uri}` (+ `set_shuffle` when `shuffle` is given); `next`/`queue` = `add_to_queue` (tracks; albums/playlists add their tracks, first 50; result `{added, capped}`); `from_here` = play the context `path`, skip to track `from_item_id` (`index` = its position), result `{mode: context\|alone}`. Without `action`, `from_item_id` alone plays that track |
| `browse.favourite` | `{uri: spotify:playlist:<id>, on?: bool (omitted: toggle), name?, subtitle?, image?}` | add / remove a favourite playlist (per Spotify account, cached name and cover url); result `{favourite, count}`; error for a non-playlist uri or beyond 200 favourites |
| `browse.recent_queries` | `{add?: q, clear?: true}` | the last 8 search queries, newest first (kept in `state.json`); `add` drops an entry the new one extends |
| `queue.get` | `{source?}` | the Queue payload of `source` (default: the current source), see "Queue screen (S4)" |
| `queue.jump` / `queue.remove` | `{index or id, source?}` | by position in `upcoming` or by item id; "not supported for Spotify" where the capability is false |
| `queue.move` | `{from, to, source?}` | indexes in `upcoming` |
| `queue.clear` | `{source?}` | NAS: removes what comes after the playing song |
| `queue.shuffle` | `{on: bool, source?}` | NAS (MPD `random`) |
| `queue.repeat` | `{mode: off\|all\|one, source?}` | NAS (MPD `repeat` + `single`) |
| `nas.discover` | `{type: smb\|nfs\|dlna}` | find servers: `avahi-browse -rtp _smb._tcp` / `_nfs._tcp`, SSDP M-SEARCH `MediaServer:1` + device description; result `{servers: [{type, name, host, udn?, location?}], message?}`, also stored in `state.nas.discovered` |
| `nas.shares` | `{type: smb\|nfs, host, username?, password?}` | the shares (`smbclient -L -g`, password in the environment, not argv) or exports (`showmount -e`) for the picker |
| `nas.test` | `{type, host, share\|path\|udn+location, username?, password?, name?}` | check before saving (smbclient opens the share / the export is listed / the DLNA description answers); never touches the registry. Result `{ok, message}` or an error text |
| `nas.add` | same fields | validates, stores the record (`data/nas.json`) and the password (`data/secrets/nas.json`), mounts the share in MPD and starts a scan; result `{id}` |
| `nas.remove` | `{id}` | unmounts, deletes the record and the password |
| `nas.rescan` | `{id?}` | `update nas-<id>` for one or all servers (DLNA: re-check); result `{started}` |
| `browse.play` (youtube) | `{uri: youtube:video:<id>, action?: now\|next\|queue, audio?: bool}` | YouTube, see "YouTube (yt-dlp + mpv)"; `audio` omitted = setting `youtube.default_mode`; result `{action, added, audio}` |
| `youtube.stop` / `youtube.video` | | quit mpv (queue and window gone) / bring the video back after HOME turned it off |
| `usb.play` / `usb.set_input` | `{device}` / `{device, trim_db?, auto_switch?}` | USB inputs, see "USB inputs" |
| `source.select` | `{source, device?}` | `nas` / `spotify` / `bluetooth` / `youtube` / `usb` (`device`: the registry id of the input); leaving `spotify` pauses Soloist, leaving `bluetooth` pauses the phone over AVRCP (see "Bluetooth source") |
| `bt.pair_start` | `{seconds?}` (5..600, default `bluetooth.pair_window_s`) | open the pairing window (Discoverable + Pairable); result `{until}` (epoch s); again = restart the window |
| `bt.pair_cancel` | | close the window |
| `bt.forget` / `bt.connect` / `bt.disconnect` | `{addr}` (MAC) | unpair / connect / disconnect a paired device; error `COULD NOT <ACTION>` when BlueZ refuses or the device is unknown |
| `net.scan` | `{rescan?}` (default true) | the Wi-Fi networks in range: `[{ssid, signal 0..100, security ("" = open), known, active}]`, one per SSID, strongest first, hidden (empty) SSIDs left out; a rescan slower than 6 s falls back to NetworkManager's cached list |
| `net.connect` | `{iface?: "wifi"\|"ethernet", ssid?, psk?}` (psk 8..63 characters) | `iface:"ethernet"`: bring the Ethernet device up. Wi-Fi (default): a saved network: activate its profile (a given `psk` replaces the saved one first); a new one: create it and connect (no `psk` for an open network). Waits up to 30 s, and once more 30 s when that runs out (a stalled DHCP after a Wi-Fi flap; the shell uses a 95 s timeout). Errors `WRONG PASSWORD`, `NETWORK NOT FOUND`, `TIMED OUT`; a profile created by a failed attempt is deleted again. Only Wi-Fi profiles are matched, activated, modified or deleted (by UUID), never an Ethernet or VPN profile of the same name. The password is an nmcli argument (new network: `device wifi connect ... password`, saved network: `connection modify ... wifi-sec.psk`), visible in `ps` while the command runs |
| `net.forget` | `{ssid}` | delete the saved Wi-Fi profile; error `NOT A SAVED NETWORK` |
| `net.disconnect` | `{iface?: "wifi"\|"ethernet"}` (default wifi) | disconnect that device |
| `net.ipconfig` | `{iface, method: "dhcp"\|"static", address?, prefix?, gateway?, dns?}` | IPv4 configuration of the connection that is active on the interface (`nmcli connection modify` + `connection up`). Static: `address` dotted quad (not 0/127/multicast/link-local, not the network or broadcast address), `prefix` 1..30, optional `gateway` inside the subnet, `dns` list (or a string separated by spaces/commas) of up to 3 addresses; DHCP clears the static values. Errors `BAD ADDRESS`, `PREFIX MUST BE 1-30`, `GATEWAY NOT IN THE SUBNET`, `BAD DNS`, `CONNECT TO A WI-FI NETWORK FIRST` (Wi-Fi acts only on the active or activating Wi-Fi profile, by UUID; Ethernet also on a saved Ethernet profile bound to the device or to no interface, so a static address can be set on a cable without DHCP; Ethernet without carrier is saved only; wired activation does not wait for DHCP) |
| `net.wifi_enabled` | `{on}` | Wi-Fi radio on/off |

All `net.*` commands answer `NETWORK MANAGER NOT AVAILABLE` when `nmcli` is missing or NetworkManager is not running (`network.available` false). The shell asks for confirmation before anything that may cut the connection (DISCONNECT, FORGET of the active network, Wi-Fi OFF, switching network): the Pi is usually administered over Wi-Fi.

All `bt.*` commands answer the error `BLUETOOTH NOT AVAILABLE` when the service is off (`bluetooth.enabled` false) or BlueZ is absent, and count as activity (wake the screen).
| `settings.set` | `{key, value}` | origin `ui`; reply result = apply level |
| `dsp.bypass` | `{on}` | level-matched bypass |
| `dsp.preset` | `{name}` | apply a preset (built-in or saved): bands, bass, treble |
| `dsp.preset_save` | `{name}` | save the current bands, bass and treble as a preset (result `{name, replaced}`; the name is normalised to the stored form) and select it; see "DSP screen and apply strategy" |
| `dsp.preset_delete` | `{name}` | delete a saved preset (result `{name}`); the current preset becomes `custom` if it was that one |
| `dsp.clip_reset` | | zero the clip counter (ours and CamillaDSP's) |
| `display.wake` / `display.sleep` | | |
| `display.standby` | | enter soft standby now (the shell sends it for a long push when `display.encoder_nav` is off) |
| `sleep.set` | `{minutes}` | sleep timer: 0 cancels, 1..480 starts it (the panel offers 15, 30, 60, 90); counts as activity; result `{minutes}` |
| `shell.ready` | | the page painted its first frame: `Desktop.reveal_shell` makes the shell window visible (sway `opacity 1`); see "Boot" |
| `input.grab` | `{on}` | when on, encoder rotate/push go to the page as events instead of volume/play-pause |
| `app.home` | | hide the keyboard, focus the shell window (encoder long-press does the same; also closes the sign-in window's focus) |
| `osk.show` / `osk.hide` / `osk.toggle` | | on-screen keyboard (squeekboard) |
| `system.poweroff` | `{confirm:true}` | mute, stop, `systemctl poweroff` |
| `system.reboot` | | same steps as poweroff, then `systemctl reboot` (login1, polkit rule `50-amber-power.rules`); the shell asks first (SYS > UPDATE > REBOOT, and SYS > SYSTEM INFO > REBOOT) |
| `system.stats` | | read-only resource monitor: `{cpu, temp, mem:{total,used,available}, storage:[{name:root\|data,path,total,used,free}], uptime, version}` (bytes, % 0-100, Celsius, seconds; a value is null when unreadable). `backend/sysstats.py`: CPU is the busy share of `/proc/stat` between this call and the previous one (the first call samples 0.25 s), RAM from `/proc/meminfo` (used = total - MemAvailable), `os.statvfs` for `/` and for the data dir when that is on another filesystem, `thermal_zone0`, `/proc/uptime`. No psutil, no activity() (polling never wakes the screen) |
| `system.restart` | | reply first, then (0.5 s later) the backend stops itself with SIGTERM; `amber-backend.service` has `Restart=always`, so systemd brings it back (a plain `on-failure` would not restart a clean exit). The shell reconnects. The stop is bounded: websockets are closed first with 1001 (`on_shutdown`), aiohttp's `shutdown_timeout` is 3 s, every `Controller.stop` step has a 3 s limit (`STOP_STEP_S`, slow steps are logged) and `__main__` leaves with `os._exit(0)` after the cleanup so a worker thread stuck in a blocking call cannot hold the exit (it took 32 s on 2026-12-14) |
| `rc.start` | | enter the room-correction wizard at SETUP (also REDO); starts the mic level meter |
| `rc.next` | | SETUP -> first sweep; MOVE MIC -> the next position's sweep. Refused while other audio plays, muted, headphones in, standby, no capture device |
| `rc.measure` | `{position?}` | (re)measure one position (after an error, an outlier, or from the result screen) |
| `rc.cancel` / `rc.discard` | | abort the run / drop the previewed result; both restore the normal DSP rendering |
| `rc.preview` | `{on?}` | A/B: corrected or bypassed (level-matched by the preamp); toggles without `on` |
| `rc.apply` | | guard-rail check again (and refuses with NOTHING TO CORRECT when the result has no PEQ bands and no preamp cut), write `data/room-correction/<mode>.json`, `room_correction.enabled` true |
| `rc.undo` / `rc.done` / `rc.disable` / `rc.status` / `rc.devices` | | undo the last apply (from `<mode>.prev.json`) / leave the APPLIED screen / correction off, file kept / the state / capture cards |
| `rc.cal_open` / `rc.cal_close` / `rc.cal_accept` `{orientation: "0"\|"90", confirm?}` / `rc.cal_reject` / `rc.cal_select` `{name}` / `rc.cal_delete` `{name}` | | microphone calibration file: window, accept an uploaded file, choose the active one |
| `update.check` | | `git fetch` + compare with the tracked upstream; result `{current, available, behind, checked_at}`; offline or no upstream: state `update.status` becomes `failed` with `error` (the command still replies ok) |
| `update.apply` | | only when `update.status` is `available`: starts `amber-update.service` (`systemctl start --no-block`, polkit rule `53-amber-update.rules`, that one unit and verb only) and returns at once; see "Updates" |
| `update.os_check` | | OS packages: runs `apt-get update` through `amber-osupdate@check.service` (refused during playback, rate-limited: 1 min on request, 6 h automatic) and recounts; result in `state.update.os` |
| `update.os_install` | | OS packages: `amber-osupdate@install.service` (apt `full-upgrade`, everything incl. the held-back packages); progress and result in `state.update.os` |

### State snapshot

```json
{
  "version": "git-rev-or-dev",
  "now": {"source":"nas","title":"","artist":"","album":"","duration":0,"position":0,
          "updated_at":0,"playing":false,"cover_url":null},
  "volume": {"db":-30.0,"min_db":-80.0,"max_db":0.0,"muted":false,"output":"speakers"},
  "output": {"mode":"sub_off","headphones":false,"label":"STEREO"},
  "dsp": {"bypass":false,"preset":"flat","clipped":false,"clip":{"count":0,"last_at":null},"user_presets":[],
          "headroom_db":0.0,"state":"running"},
  "display": {"power":"on"},
  "sleep": {"minutes":0,"remaining_s":0},
  "standby": false,
  "spotify": {"signed_in":false,"display_name":null,"needs_reauth":false,"auth":"signed_out","online":null,
              "engine":{"enabled":true,"installed":true,"version":"0.9.0","build_date":"20261101","expires":0,"days_left":63,
                        "checked":0,"check_ok":true,"restart_pending":false,"warn":null}},
  "services": {"camilladsp":true,"mpd":false,"bluetooth":false,"spotify":false,"spotify_paired":null},
  "bluetooth": {"available":false,"pairing":{"active":false,"until":null},
                "devices":[{"addr":"AA:BB:CC:00:11:22","name":"Phone","paired":true,"connected":false,"trusted":true}],
                "connected":false,"playing":false},
  "nas": {"servers":[{"id":"fileserver","name":"Fileserver","type":"smb","host":"nas.lan","detail":"Music","status":"ok"}],
          "scanning":false,"discovering":false,"discovered":[]},
  "youtube": {"available":true,"running":false,"video":false,"video_hidden":false,"error":null},
  "usb": {"available":true,"state":"idle","error":null,"device":null,"name":null,"level_db":null,
          "inputs":[{"id":"usb:08bb:2902@usb1/1-2","name":"USB Audio CODEC","state":"available","trim_db":0.0,"auto_switch":false}]},
  "update": {"status":"idle","current":"a44826f","current_date":"2026-12-09","available":null,"behind":0,
             "last_checked":null,"error":null,"changelog":[]},
  "network": {"available":true,
              "wifi":{"present":true,"enabled":true,"state":"connected","connection":"Home","ssid":"Home","signal":82,"method":"dhcp",
                      "ip":"192.168.1.50","prefix":24,"gateway":"192.168.1.1","dns":["192.168.1.1"],"mac":"AA:BB:CC:DD:EE:01"},
              "ethernet":{"present":true,"connected":false,"state":"disconnected","connection":null,"method":null,"ip":null,"prefix":null,
                          "gateway":null,"dns":[],"mac":"AA:BB:CC:DD:EE:02"},"known":["Home"]},
  "roomcorr": {"available":true,"step":"idle","...":"see Room correction"},
  "devices": [{"id":"alsa:sndrpihifiberry","name":"HiFiBerry DAC8x","card_id":"sndrpihifiberry","channels":8,
               "rates":[44100,48000],"formats":["S32_LE"],"connected":false,"role":"primary","kind":"platform",
               "capture":false,"outputs":["mains","vu","sub","headphones"]}],
  "hardware": {"dac_present":false,"encoder":false,"headphone_detect":false}
}
```
`devices` (see "Output model and devices"): the registry plus every present card that is not registered; `role` is `primary | extra | null`
(null: HDMI and other cards that are only listed), `kind` `usb | hdmi | platform`, `connected` = present in the last scan, `outputs` = the logical
outputs routed to it.
`services.bluetooth` = `bluetooth.available` (BlueZ reachable). `bluetooth` (B1) is the service snapshot without the AVRCP player: `pairing.until` is epoch s (the shell
computes the countdown), `devices` are the paired ones, `playing` = a phone is streaming. While the source is `bluetooth`, `now` carries the AVRCP data:
`title/artist/album`, `duration`, `position` valid at `updated_at` (epoch s, like Spotify), `cover_url: null`, `playing`, plus `device` (name of the connected phone, `null` without one).
Error states (S5): `services.spotify` = Soloist's websocket is connected, `services.spotify_paired` = Soloist's `auth_state.logged_in` (`null`
unknown), `services.camilladsp` false = "DSP OFFLINE". `spotify.auth` = `ok | signed_out | expired` (Spotify revoked the refresh token) `| reauth`
(token lacks the player scopes, or a call answered 403 "Insufficient client scope"; player refusals such as NO_NEXT_TRACK are not reauth, see `reauth_403`) `| refresh_failed` (the token endpoint refused a refresh: not offline, not revoked); `spotify.online` = the last Web API request
reached Spotify (`null`: none yet). `spotify.engine` (backend/engine.py) is read from `install-state.json` section `soloist` (and `soloist --version` when it has
no expiry) every 10 min in a thread: `days_left` is whole days from `expires` (negative = expired), `warn` = `expiring` (< 14 days) | `check_failed` (the last
update run failed, `check_ok: false`, or none ran for 21 days) | `null`. `soloist_update` and the installer step write `checked`, `check_ok`, `check_error`.
`display.power` is `on` | `dim` | `off`. The shell renders a black page for `off`, a dim layer
for `dim`, and plays the power-on sweep on `on` after `off`. The idle timers live in the backend
(they must work while Chromium shows Spotify); the shell reports touches with
`{"type":"cmd","cmd":"display.wake"}` and swallows the first touch while `off`. The backend only sees commands, so
shell/js/input.js sends `display.wake` for every interaction (pointerdown/mousedown, a drag or scroll while a pointer is
down, wheel, touchstart/move, keydown), at most once a second; that restarts the whole dim, sleep and standby chain
(`IdleMachine.activity()`), undims a dimmed screen and wakes a sleeping one (the first touch of a sleeping screen is
still swallowed). Playback keep-awake rules are unchanged: while playing the screen still only dims, counted from the
last activity.

**Real blanking** (`display.blank_mode`, `dim` | `off`, default `dim` until the WaveShare panel is confirmed to cut its backlight on signal loss). The black page alone leaves the panel backlight on (the WaveShare
panel exposes no `/sys/class/backlight`, no DDC/I2C). With `off`, the controller (`_apply_display`, called from `dispatch_idle`, `tick` and
`after_setting`) calls `Desktop.display(on)` = `swaymsg output * power off|on` (DPMS: the HDMI signal stops and the panel cuts its backlight)
whenever the idle machine's `power` becomes or stops being `off` (timer, `display.sleep`, soft standby; wake on touch, encoder, push, remote,
Bluetooth, playback start). Only changes call sway; a failed call (sway not up yet at boot: no `sway-ipc` socket, `SwayUnavailable`, no swaymsg process is spawned) is retried with a backoff of 1, 2, 4 ... 30 s and logged once (a touch retries at once); switching to `dim` while blank powers the
outputs back on. The touch device stays a sway input while the output is off, Chromium gets the touch and the shell sends `display.wake`
and swallows that tap (input.js). Fallback if DPMS cannot wake on touch: deep sleep (suspend) is not implemented.

## Output model and devices (schema 3)

Today's fixed 8-channel model became a **device registry** plus **logical outputs**; the main CamillaDSP still renders everything.

**Devices** (`devices`, schema key `devices`, written by the backend): `{<id>: {name, card_id, channels, rates, formats, role, last_seen[, kind]}}`.
The id never uses the ALSA card index: `usb:VID:PID:SERIAL` when the USB device has a serial, else `usb:VID:PID@usbBUS/PORT` (e.g.
`usb:08bb:2902@usb1/1-2`, the Behringer: no serial, so identical cards differ by port), else `alsa:<card id>`. `card_id` gives the ALSA name
`hw:CARD=<card_id>`. `role`: `primary` (exactly one, the clock master, the DAC8x `alsa:sndrpihifiberry`: 8 channels, rates 44.1-192 kHz,
S32_LE; its entry is never rewritten by a scan except `last_seen`) or `extra`. `last_seen` is an ISO UTC time stamped on connect/disconnect.

**Outputs** (`outputs.mains`, `outputs.vu`, `outputs.sub`, `outputs.headphones`, `outputs.extra.<name>`): each
`{device: <registry id>, channels: [zero-based, on that device], trim_db (-40..12), delay_ms (0..500), mute}`. mains, vu, headphones need 2
channels, sub 1-2, extras 1-2 (at most 4, names `[a-z][a-z0-9_]*`, e.g. `extra1` = a stereo pair of more speakers in the room). Defaults: the
factory layout on the primary, mains 1-2, VU 3-4, sub 5-6, headphones 7-8 (`outputs.extra` empty). Other keys: `outputs.extra_enabled`
(true; the MASTER SWITCH: off, extras are never rendered and no bridge runs; on, they run by themselves while an extra output is mapped to a
connected card, see "Output bridges"), `outputs.multi_device` (`amber_multi`, base name of the ALSA multi PCMs), `outputs.bridge_latency_ms`
(15, delay added to the primary's outputs while extras run).

**Locked fixed outputs, extras as copies.** mains, vu, sub and headphones belong to the primary DAC8x inside the enclosure (mains 1-2, VU 3-4, sub
5-6, headphones 7-8; the sockets on the enclosure are labelled): `settings.stage_value` refuses a UI `settings.set outputs.mains|sub|headphones`
that changes `device` or `channels` ("device and channels are fixed"; `outputs.vu` is `ui: false`). Only the CLI/internal origin can move them (the
HDMI test output as primary keeps working, defaults and the m0003 migration are unchanged). An extra output (a USB card) carries a COPY of one fixed
signal: `outputs.extra.<name>.source` = `mains | sub | headphones` (optional in the stored object, a missing one means `mains`, so no schema bump and no
migration; `outputs.set_extra` always writes it). Only trim, delay and mute are per output; EQ, volume and the Aux gates are shared. Output modes `sub_off|sub_mono|sub_stereo` are a recipe over the
`mains`/`sub` outputs (a one-channel sub always gets the mono sum). Everything validates without the hardware present: an output whose device
is unplugged is just disconnected, and outputs on a device that is not active (see below) are skipped by the generator.

**Generator** (`camilla_gen.layout`, `render`): the destination array has `primary.channels` channels (8) at `0..N-1`; every other device that has an
output AND is in the `active` set passed to `render` gets a block of 2 channels after it (in order of the output names; only the first two channels
of an extra card can be mapped). `active=None` means none. The mixer is `to<N>` (`to8` today), the playback has N channels; with blocks it is the ALSA
multi PCM `<outputs.multi_device>_<primary channels>_<extra cards>` (see "Output bridges"), and with the HDMI test output the `test_out` mixer
passes the blocks through behind its 2-channel mixdown. Per output: `out_<name>_trim` (Gain with `mute`) and `out_<name>_delay` (Delay),
emitted only when not neutral, after the speaker/headphone gate and before limiter and dither. A copy is the signal sent to its source output before per-output
trim: `mains` -> L/R to the card's channels 1-2 (one channel: mono sum) with the mains' room correction, the bass-management high-pass `mains_hp`
(when a sub mode is on) and the speaker gate (Aux1); `sub` -> the sub's mixer sources (sub_stereo on two channels: L and R, otherwise the -6 dB
mono sum; sub_off: silent) through `sub_lp`, `sub_gain` (level, invert), `sub_delay`, the sub room correction and the speaker gate; `headphones` ->
L/R through the headphone gate (Aux2). The static `headphones=True` mute applies to mains and sub copies like to the speakers. Filters are shared
by name with the source (same crossover, level and EQ), trim/delay/mute are the copy's own. Trim, delay and mute changes touch only filters and the pipeline, never `devices:`, so they are
applied in place (see "DSP screen and apply strategy"). With today's settings (no extra mapped) the YAML is byte-identical to the one before schema 3:
`tests/core/test_render_regression.py` compares it with `tests/fixtures/render_baseline.json`, rendered by the pre-refactor code (f79d9b2) for the
defaults, the Pi's HDMI test-output settings and busier ones. `ValueError` for two outputs on one channel, a channel beyond the primary's count, or
zero/several primaries.

**Migration m0003** (schema 2 -> 3): `hardware.channel_map.<name>` becomes `outputs.<name>.channels`; `hardware.dac_device` (`hw:x`, `hw:CARD=x,...`)
becomes a primary entry `alsa:x` with the outputs pointing at it (the factory DAC8x entry is demoted to `extra`); factory values leave no override,
`hardware.test_output.*` and `dac_present` are untouched. Test output (HDMI) stays a switch instead of a pseudo-device because it replaces the
primary's N-channel playback by a 2-channel mixdown of one output rather than adding an output.

**Hot-plug** (`backend/hardware.py`, stdlib only): `DeviceWatcher` reads `/proc/asound/cards`, `cardN/usbid`, `cardN/stream0` (playback channels,
rates, formats union; capture flag) and `/sys/class/sound/cardN/device/..` (idVendor, idProduct, serial, product, busnum, port). It rescans every
3 s, and at once when a netlink uevent socket (udev group, no root) sees a `sound`/`usb` event; pyudev was not added (same trigger without a new
dependency; without the socket the rescan alone works). The Loopback card is ignored, HDMI is listed with `kind: hdmi`. The controller (`on_devices`)
registers every new USB card as an unassigned `extra` (no auto-routing), updates name/card_id/capabilities of extras, stamps `last_seen`, and emits
the snapshot. If a device that has outputs routed (or the primary) disappears: notice `<NAME> DISCONNECTED` (`... CONNECTED` on return), `connected`
false; what else happens is in "Output bridges". The OUTPUTS screen is in the shell section ("SYS > OUTPUTS"); main-playback error handling for a vanished primary and LINE IN are later steps.

### Output bridges (extra USB cards)

The routing chain while at least one extra output is mapped to a connected card (`outputs.extra_enabled` on):

```
 players -> PipeWire "Amber" -> Loopback (card 10) -> MAIN CamillaDSP :1234  (preamp, EQ, Volume, gates, per-output trim/delay/mute)
   mixer to<N>: primary channels 0..P-1, then 2 channels per extra card
   playback: ALSA hw alias amber_multi_<P>_<K> = hw:Loopback2,1,0, ONE subdevice, P + 2K channels (P = 8 with the DAC8x, 2 with the HDMI test output;
             K = extra cards): leg 0 = channels 0..P-1 (primary), leg k = the k-th extra card's stereo pair
   Loopback2 capture hw:Loopback2,0,0 -> dsnoop (amber_multi_snoop_<P>_<K>_<rate>_<fmt>) -> one route PCM per leg (amber_multi_leg_<P>_<K>_<leg>_<rate>_<fmt>)
     leg 0 -> bridge 0: arecord | CamillaDSP (stdin, async resampler) -> primary card (hw:sndrpihifiberry | hdmi:CARD=vc4hdmi0,DEV=0)
     leg k -> bridge k: arecord | CamillaDSP (stdin, async resampler) -> USB card k (hw:CARD=<id>,DEV=0), at ITS clock
   without extras: main -> primary card directly, exactly as before (same devices, same config text)
```

Why this shape (docs/spikes/outputs-spike.md, sections 9 and 11): a `multi` of the primary card and a loopback leg slaved with `timer_source` is
stable but makes aloop ignore `PCM Rate Shift`, so a bridge could not follow its card's clock. The first fabric (one loopback subdevice per leg
in a `multi`, each bridge following its card with the loopback's rate shift) made the main underrun every 3-4 minutes: the rate shift also
moves the playback side of that cable, so the legs of different cards advanced at different speeds (up to 100 ppm), and even at nominal rate
two cables of one card drift by 1-2 frames/s, while `multi` writes all slaves in lockstep. So: every channel goes through ONE loopback cable (one
timer, nothing to drift against) of the free-running card `Loopback2` (`snd-aloop index=10,11 id=Loopback,Loopback2 pcm_substreams=1,5`, `system/etc/modprobe.d`; card 10 is
unchanged), the rate shift is never used, and each bridge follows its card with CamillaDSP's asynchronous resampler. Cost: about 78 ms more latency on
every output while extras run, and the primary depends on its bridge process then.

**Bridge** = `amber-bridge@<slug>.service` (system template, `User=` login user, `Nice=-10`, `CPUSchedulingPolicy=fifo` priority 40 (the bridge underran about once a minute as plain SCHED_OTHER), `LimitRTPRIO=95`, `Restart=on-failure`, never enabled),
running `arecord -D <leg PCM> | camilladsp -p <port> data/generated/bridge-<slug>.yml` (CamillaDSP exits 0 at the end of stdin, so the unit's shell exits 1 and systemd restarts it). The slug is the device id lowercased (`usb-08bb-2902-usb1-1-2`, `alsa-sndrpihifiberry`).
The backend writes `bridge-<slug>.yml` and `bridge-<slug>.env` (`AMBER_BRIDGE_PORT`, from 1241 up, stable per device, plus the capture PCM, format, channels and rate arecord needs) from `camilla_gen.bridge_plans` /
`render_bridge`, then starts the unit (a polkit rule, `51-amber-bridges.rules`, lets only `amber-bridge@*` be managed). Config: capture `Stdin` (the leg, S32LE, or S16LE for a 16-bit output / the test output), playback the card in the best of S32/S24/S24_3/S16,
`enable_rate_adjust` with an `AsyncSinc` `Balanced` resampler that always runs (CamillaDSP drives its ratio from the rate adjust controller because a pipe has
no rate adjust of its own; the same resampler converts the rate when the card lacks the main's: samplerate = the main rate if the card has it
else the lowest rate above it, `capture_samplerate` = main rate), TPDF dither (`Flat`, 16 bit) only when a 24/32-bit leg goes to a 16-bit card. No volume, EQ, trim or delay in a bridge: all of that is the main instance's.
`/etc/alsa/conf.d/60-amber-multi.conf` (installer, `camilla_gen.multi_asound`) defines, for 2/8 primary channels and 1..4 extra cards, the playback alias, the dsnoop and the route per leg for every audio.sample_rate and leg format (a dsnoop slave is fixed, and must equal what the main writes).

**Lifecycle** (`backend/bridges.py` `BridgeManager`, driven by `Controller._sync_bridges` from `apply_dsp` and `on_devices`):
- active set = extra devices that have a mapped output, are connected, with the master switch on and an ALSA primary (DAC, or the HDMI test output).
- Turning on (first active device): duck (mute, as for every device change), main `set_config` (devices change: one reopen, about 1 s), start the
  bridges (primary's first), wait up to 2 s until they report running, then the levels are re-applied and unmuted.
- Turning off (mapping removed, master switch off): duck, the bridges stop FIRST (the primary's bridge releases the card), then the main config goes
  back to the direct output, which is byte-identical to the one before.
- Further changes of the active set reopen the legs, so all bridges restart behind the new main config. Trim, delay and mute changes are filter
  parameters, applied in place (10 to 30 ms) without touching any bridge.
- A card unplugged: the hot-plug scan stops ITS bridge. While audio plays the main config stays as it is (the leg has no reader, the primary and the
  other bridges run on, the notice `<NAME> DISCONNECTED` already exists); at the next idle moment (`tick`) the block is dropped. Replug: the bridge starts.
- A bridge that is active but `inactive`/`stalled` for 3 polls (15 s), or underruns 3 times within 60 s (a runaway resampler ratio, seen once), is restarted; a dead unit restarts by systemd (`Restart=on-failure`).
- `outputs.bridge_latency_ms` (default 15, the measured lag of the CODEC's playback buffer behind the HDMI test output) is added as a Delay to every
  output of the primary device while extras run; per-output `delay_ms` trims the rest.

**Commands**: `{"type":"cmd","cmd":"outputs.set_extra","args":{"name":"rear","device":"usb:08bb:2902@usb1/1-2","channels":[0,1],"source":"mains","trim_db":-3,"delay_ms":0,"mute":false}}`
(a new output needs `device` and `channels`; `source` defaults to `mains`; the other fields of an existing one keep their value) and `outputs.remove_extra {name}`. Both go through
`settings.stage_value("outputs.extra")` (schema checks) plus: the device is registered and not the primary, its channels exist (stereo cards: 0..1) and
no channel is used twice. The mapping is saved in settings.json like any setting.

**State**: every entry of `state.devices` has `bridge`: `null` (no bridge for it) or `{unit, rate, state, ...}` with `state` `starting | running | error |
stopped` (`stopped` + `reason: disconnected` for a mapped card that is not there), and while the unit exists `format`, `resample`, `restarts` (systemd
NRestarts), `xruns` (underrun/stall lines in the unit's journal since it started) and from its websocket `buffer_level`, `rate_adjust`, `load`.

**Installer**: writes the modprobe options (convergent: it compares them with `/sys/module/snd_aloop/parameters` on every run and reloads the module
only when `/api/state` says nothing is playing: stop backend, bridges, camilladsp and the user audio units, `modprobe -r/+`, then the usual restarts,
backend last; otherwise a warning and "reboot needed"), the multi asound file, the unit template and the polkit rule.

## Shell (web UI)

Plain HTML/CSS/ES modules, no build step, no CDN (the Pi may be offline): fonts are vendored in
`shell/fonts/`. 960x544 fixed canvas. `?mock=1` runs against an in-page fake backend so the UI
can be developed in any desktop browser. Mockups: `docs/mockups/*.html`.
**Type scale.** Five font sizes only, CSS variables in `base.css`: `--fs-s` 22 px (small print, nothing below), `--fs-m` 26 (body), `--fs-l` 32 (headings, buttons), `--fs-xl` 44 (artist, volume value, big numbers), `--fs-hero` 72 (the NOW title, the + tile glyph). Every `font-size` in `shell/css` and in inline styles uses one of them; a new size needs a new reason here (tests/shell/test_shell_type_feedback.py checks the computed sizes of every screen in English and Swedish).

### Chrome: knob model, offline banner, errors, theme (UI review fixes)
- **Encoder (`input.js`, `focus.js`).** The shell always holds the encoder (`input.grab` on after the first render), so it does the volume itself. Two modes.
  **VOL** (default, cursor hidden): turn = `volume.step` on every screen; push = play/pause on NOW, and on any other screen with focus items it enters **NAV**;
  long-press = home as before (on NOW, where home is a no-op, a long-press enters NAV instead). **NAV**: turn moves the cursor, push activates (`press`) or enters
  edit (`edit`: slider, `< >` row, segmented row: turn edits, push confirms). NAV ends after 8 s without a turn or push (`NAV_MS`, which also cancels an edit),
  on any touch, and never while a sheet or confirm page is open or a wizard asks (`view.navSticky()`, the room-correction wizard does): sheets, confirms and
  wizards stay fully usable with the knob. A top-bar chip shows `NAV` (filled) while navigating and `VOL` for 1.5 s when it ends. The keyboard fallback keeps
  Up/Down as cursor keys (the first press enters NAV) and Left/Right as encoder turns; without focus items Up/Down are volume.
  **Long lists (UX2-16).** In NAV on a browse list of 12+ rows (`.brow`; not the queue or menus) a long-press (held push) starts the **letter jump** instead of going back: the turn jumps between first letters (a box at the right shows the letter, `.letterjump`), a push settles on the row, a second long-press leaves it and goes back as usual. **Double push** (two pushes within 250 ms, only in NAV or on a screen with list items, never where a push is play/pause, not while editing) = BACK one level.
- **Encoder navigation setting (UX2-44).** `display.encoder_nav` (SYS > DISPLAY & IDLE, bool, live, default on). Off makes the knob a plain remote: turn = volume (same turn-speed acceleration and shell cap), push = play/pause, long push = `display.standby` (enter soft standby; from standby any input wakes it). No NAV, no cursor (`focus.setAllowed`), no letter jump, no double push. Input that only woke the panel (power not `on`, or a `wake` event in the last 600 ms) does nothing else. Turning it off from the touch panel ends a running NAV at once. With it off, sheets, confirm pages and dialogs (POWER DOWN, passkey) are touch-only: the knob only does volume, play/pause and standby (decided 2027-01-02). The backend also skips `app_home` for a grabbed long push then. Tests: `tests/shell/test_shell_encnav.py`.
- **Tabs in the ring (F05).** The ring is `[tabs item, ...items]`; the tabs item lives in `focus.js` outside `items`, so screens' `focus.index()` / `setIndex()`
  are unchanged. Turn up from the first item to reach it; its `.tab.active` gets the cursor, push enters edit and the turn cycles the four tabs (the NAV state
  and the tabs edit survive the screen change, `focus.reset()`). NOW registers its own items (QUEUE, transport ...) for NAV.
- **Focus marker (F19).** `.focus::before` draws a ">" at the left edge; the amber fill stays reserved for state (active / editing).
- **Restarting.** The same `#nolink` element has two looks. NO LINK is the 40 px banner below. RESTARTING (`store.linkView() === 'restarting'`) is a full-screen shield over everything, the tab bar too (`RESTARTING…` / `STARTAR OM…` and a line that presses are paused); a press on it only flashes it, so touches are not lost silently. It starts when a RESTART / REBOOT is confirmed (`store.setRestarting(true)`, undone if the command fails) or when the socket closes after having been up (the server closes with 1001 first), and ends by itself when the first state of the new backend arrives (a state before the drop does not count). After 60 s (`RESTART_MAX_MS`) it gives way to plain NO LINK (the backend may be dead), or is forgotten if the link never dropped.
- **Offline (F11).** While the websocket is down `#nolink` (a 40 px `NO LINK TO AMBER · RETRYING` banner at the top of the content area) shows, the view is dimmed
  to 30 % and `pointer-events:none`; the old `#st-link` chip is gone. `ctx.fail(e)` (main.js) is the shared handler of a failed user command: an `ERR <message>`
  note in the top bar for 6 s (notices last 3.5 s), silent while the link is down. Screens use `.catch(e => (ctx.fail || (() => {}))(e))`; the silent
  `.catch(() => {})` stays only for housekeeping commands (`display.wake`, `input.grab`, `shell.ready`).
- **Theme.** `--b` (borders, inactive tabs, outlines) is `#805500` (3.2:1 on black); `--hair` (`#3D2900`) is for divider lines only (base.css lists the dividers).
  `::selection` is amber on black. The glow (`text-shadow` on `#app`) is switched off for text under 26 px (list in base.css; tests/shell/test_shell_chrome.py walks
  the screens and fails on a small text with a shadow). `display.high_contrast` (SYS > DISPLAY & IDLE, `apply: live`): `html[data-contrast=high]`, glow and
  scanlines off (`fx.js` zeroes `--glow-a` / `--scan-a`), `--b` `#B87800`, `--hair` `#805500`, `--d` `#E09600`.
- **Settings layout (F15, F34, F35).** `settingRow()` (controls.js) picks the control: bool = toggle row, string = text sheet, enum of up to 4 values = segmented
  buttons in the row (`.row.sr`, 56 px segments, 8 px gaps, 64 px row), anything else `< value >` with 72x56 arrows. Rows are 56 px. SYS > AUDIO / DISPLAY are one
  column with group headings; a schema `note` (new optional field next to `label`, translated like it) is the explanation shown under the row, labels stay short.
  The SYS menu rows show their value (`LANGUAGE · ENGLISH`, `48 KHZ · 24 BIT`); POWER DOWN is not on the menu any more: it sits with REBOOT at the bottom of SYS > SYSTEM INFO (below).
  Tab widths are flexible (`min-width:128px`), the highlight follows the active tab's box (`placeHl()` in main.js), so `SPELAS NU` is not cramped.

### SYS > SYSTEM INFO (`shell/js/screens/system.js`)
A very simple resource monitor (menu row `SYSTEM INFO`, Swedish `ENHET`: `SYSTEM` is already the Swedish name of the SYS tab). Meters (label, value, a bar) for CPU (with the
temperature when the board has one), RAM and storage (`ROOT` = root filesystem (the bar is used/total, not df's used/(used+avail)); `DATA` as a second meter only when the data dir is on its own filesystem), plus UPTIME and
VERSION. The page polls `system.stats` every 2 s while it is open and writes into the existing elements (the knob focus never moves); `leave()` (BACK, other tab, confirm page) stops
the timer. REBOOT and POWER DOWN are the last two buttons (ring order: BACK, REBOOT, POWER DOWN). Their confirm pages (`system:reboot`, `poweroff`) return to this page; the
REBOOT page is `rebootConfirm()` from update.js, shared with SYS > UPDATE. Mock: `?stats=data` (second filesystem), `?stats=notemp`, `dev.stats` overrides, `dev.statsCalls`.

### SYS > OUTPUTS (`shell/js/screens/outputs.js`)

SYS has an OUTPUTS row (subtitle `3 DEVICES · 1 EXTRA`) that opens `SYS / OUTPUTS`. Routes under tab `sys`: `outputs` (device list), `dev:<device id>` (device page),
`out:+` (add another output on the card in `addDev`). `sys.js` hands them to `createOutputs`; BACK (and the encoder's back) goes one level up (`views.sys.parent`), a sheet is closed first.
BACK from a device page returns to the list at the scroll position and focus it was left at. Everything is derived from `state.devices` and `settings.values.outputs`,
so other clients' changes and hot-plug re-render the screen (the sig of an open sheet or of the add form is frozen/narrowed so typing is not lost).
**Scroll:** `main.js render()` used to replace the page on every sig change, which reset the scroll to the top (the "jump every few seconds" on OUTPUTS). A view can now opt in with
`keepScroll()`: a rebuild of the same tab/sub then keeps the `.scroll` element's scrollTop. Only SYS plain list pages opt in (OUTPUTS and its pages, AUDIO SETTINGS, DISPLAY & IDLE); screens whose content
changes under the same route (browse folders and searches, wizards, scans) do not, and start at the top. The OUTPUTS sig covers only what is shown (not `last_seen`, bridge rate, now-playing ...).
- **List (DEVICES)**: one tappable row per entry of `state.devices` except Loopback cards: name, a short line (`PRIMARY | EXTRA | HDMI | NEW`, channels, the outputs on it,
  `BRIDGE ERROR` when the bridge failed), a status `ACTIVE` (primary, or a card with an output) / `OFF` (present, no output) / `NOT CONNECTED` (registered, unplugged: dimmed,
  dashed) and a chevron. **FOR ALL OUTPUTS**: `OUTPUT MODE` (opens the SYS output-mode page) and the read-only `MAINS DELAY WHEN EXTRAS ARE ON` (`outputs.bridge_latency_ms`, `ui: false`).
- **Device page**: read-only STATUS, CARD (channels, rates, role) and BRIDGE rows. Extra-role cards have `ENABLED`: on = at least one extra output exists; turning it on
  creates `outputs.set_extra {name, source: mains, device, channels}` (name from the card name, first free channels); turning it off asks (sheet) and runs `outputs.remove_extra`
  for the card's outputs. Refusals (`CARD NOT CONNECTED`, `NO FREE CHANNEL ON THIS CARD`, `4 EXTRA OUTPUTS ALREADY`) and errors (`ERR ...`) show as an inline status line under
  ENABLED, cleared by the next action; this screen uses no toasts. Then one section per output on the card (primary: MAINS, SUB, HEADPHONES, VU; a card: each extra):
  fixed outputs show CHANNELS locked (`1-2 · FIXED`; VU shows nothing else), extras have SIGNAL (`MAINS COPY | SUB COPY | HEADPHONES COPY`) and CHANNELS cycle rows (never clashing
  with another output on the device: `1-2`, `1`, `2`); all (not VU) have TRIM (-40..12 dB, 0.5 steps), DELAY (0..500 ms: 0.5 ms steps up to 20 ms, 5 ms above), MUTE. Fixed
  outputs write the whole object with `settings.set outputs.<name>`; extras use `outputs.set_extra {name, <changed fields>}` (an error rolls the optimistic value back).
  With two outputs on one card each has `REMOVE THIS OUTPUT`. `+ ADD ANOTHER OUTPUT` (a connected card that still has a free channel and fewer than 4 extras exist) opens the add form
  with the card fixed. HDMI and unregistered cards say they cannot be used as an output.
  **Decision:** in the device-centric layout an output belongs to its card, so there is no DEVICE picker on an extra output any more (the old editor had one); to move an output
  to another card, remove it and enable the other card. The backend still accepts `device` in `outputs.set_extra`.
- **ADD OUTPUT**: name field (on-screen keyboard like SAVE AS in DSP; stored lowercase to match `EXTRA_NAME_RE`, shown uppercase, spaces become `_`), device (the card), SIGNAL
  (default MAINS COPY), channels, SAVE -> `outputs.set_extra {name, source, device, channels}`; SAVE and CANCEL return to the card's page.
- Mock: `?mock=1` has the DAC8x (primary), `Behringer CODEC` (extra, unmapped) and HDMI; `&outputs=extra` maps the CODEC as the extra output `rear`
  (bridges running), `&outputs=missing` the same with the card unplugged. The mock implements `outputs.set_extra` / `outputs.remove_extra` with the backend's
  rules and refuses `settings.set` for `ui: false` outputs keys and for device/channel changes of the fixed outputs. Tests: `tests/shell/test_shell_outputs.py`.

## Chromium windows and keyboard

Keyboard up: squeekboard's exclusive zone shrinks the window (`html.short`, see `fit()`); sheets get compact there (css at the end of screens.css) and scroll inside themselves, so the password field, SHOW, CANCEL and CONNECT stay above it. The white line above the keyboard was a 1 px light Adwaita border on the top edge of squeekboard's layer surface (confirmed on the Pi 2026-12-13): `~/.config/gtk-3.0/gtk.css` removes the border and background of `phosh-layer-surface` and `sq_view`, and paints `window`/`.background` black (global to GTK3 apps; squeekboard is the only one on the kiosk). squeekboard reads gtk.css only when it starts.

- One Chromium browser process, one profile (`data/chromium-profile`): `~/.config/amber/chromium.sh` (installed from
  `system/home/.config/amber/`) adds the profile and the Wayland/IME flags, plus the kiosk flags and `--disable-features=TouchDragAndContextMenu,HardwareMediaKeyHandling` (see "Kiosk browser"); it is used by `shell.sh` (the UI window) and by the backend (the Spotify
  sign-in window, `Desktop.open_login`). The Chromium web player, its extension (`shell/extension`), the mobile user agent, `app.launch`,
  `POST /api/cmd` and `GET /api/apps/*` were removed in S5 (settings migration `m0002` drops `apps.user_agent`, `apps.extension_id`, `apps.spotify.*`,
  `apps.youtube.*`); YouTube uses mpv, not a Chromium window (see "YouTube (yt-dlp + mpv)").
- `backend/wm.py`: matches windows by `app_id` regex (`apps.shell.app_id`, `apps.spotify_login.app_id`; Chromium names `--app` windows
  `chrome-<host>__<path>-<profile>`, e.g. the shell `chrome-127.0.0.1__-Default`) through `swaymsg -t get_tree`. Found: move to the workspace, focus. Not found:
  `swaymsg exec chromium.sh --app=<url>`, poll up to 15 s, then the same. `app.home` focuses the shell (workspace 1). Sway fullscreen is not used
  (it hides the layer-shell keyboard); one tiled borderless window per workspace fills the output, shell on 1, sign-in window on 2.
  SWAYSOCK is found in `/run/user/<uid>/sway-ipc.*.sock` (newest by mtime, looked up again on every swaymsg: the backend starts before the login session's sway). Every lookup logs the matching windows and all app_ids (`journalctl -u amber-backend`).
- Long touch: the shell blocks `contextmenu` in a capture listener on `window` (main.js) and sets `user-select:none` (text fields excepted), `-webkit-touch-callout:none` and `-webkit-user-drag:none` on images and canvases (base.css); the long-press action sheets use pointer events and are unaffected.
- Keyboard: `squeekboard` is started by the sway config. Chromium runs with `--enable-wayland-ime --wayland-text-input-version=3` (`chromium.sh`), so a
  focused text field shows the keyboard by itself and blur hides it. `osk.show|hide|toggle` (WebSocket commands) call `busctl --user call sm.puri.OSK0
  /sm/puri/OSK0 sm.puri.OSK0 SetVisible b true|false` (toggle reads the `Visible` property first), with `XDG_RUNTIME_DIR` / `DBUS_SESSION_BUS_ADDRESS` of the
  login user; `app.home` hides it. Layout: Swedish, set by the system-wide dconf default `/etc/dconf/db/local.d/00-amber-osk` (profile
  `/etc/dconf/profile/user`; the installer runs `dconf update`): `org.gnome.desktop.input-sources sources [('xkb','se')]` and
  `org.gnome.desktop.a11y.applications screen-keyboard-enabled true`. Change it as the login user (in the sway session) with
  `gsettings set org.gnome.desktop.input-sources sources "[('xkb','us')]"` and restart squeekboard. Look: `~/.config/gtk-3.0/gtk.css` (black, amber
  keys, monospace). `adwaita-icon-theme` supplies its key icons. Debug: `tools/screenshot.sh` and the backend log.

## Kiosk browser

A touch-only kiosk cannot dismiss Chromium prompts or undo its gestures, so `chromium.sh` and a managed policy remove them. Both windows (UI and Spotify sign-in) share the profile, so both get the same treatment.

- Flags (`system/home/.config/amber/chromium.sh`, each commented there): `--overscroll-history-navigation=0` (no swipe-back off the UI page), `--disable-pinch` (no pinch zoom of the fixed layout), `--disable-background-timer-throttling` + `--disable-renderer-backgrounding` + `--disable-backgrounding-occluded-windows` (the UI window starts at opacity 0 and the sign-in window may cover it; neither may be throttled), `--disable-field-trial-config` (no A/B overrides), `--disable-features=TouchDragAndContextMenu,HardwareMediaKeyHandling` (no long-press menu; Chromium does not claim the media keys, which has a feature but no policy, so a knob or remote that sends them reaches Amber). Only one `--disable-features` may be given (the last wins), so the list is merged.
- Policy (`system/etc/chromium/policies/managed/amber.json`, installed to `/etc/chromium/policies/managed/amber.json`, root 0644 by the generic system-file copy; Chromium reads the managed directory when it starts, so a changed policy applies at the next Chromium start; verify on the Pi at `chrome://policy`): `PasswordManagerEnabled`, `AutofillAddressEnabled`, `AutofillCreditCardEnabled` = false (no save/fill bubbles), `DefaultNotificationsSetting` and `DefaultGeolocationSetting` = 2 (block: no permission prompts), `PromotionsEnabled` = false, `PrivacySandboxPromptEnabled` = false, `SpellcheckEnabled` = false, `TranslateEnabled` = false (no translate bar), `BrowserSignin` = 0 (no Chrome sign-in), `EnableMediaRouter` and `ShowCastIconInToolbar` = false (no Cast). `HardwareAccelerationModeEnabled` is left at its default. Check on the Pi at `chrome://policy`.
- Spotify sign-in is unaffected: cookies and storage are not touched (no incognito, no `DefaultCookiesSetting`, same profile), the OAuth flow is a same-window redirect (`accounts.spotify.com` and back, `Desktop.open_login`), and popups are left at Chromium's default (user-initiated allowed).
- Shell text inputs carry `spellcheck="false" autocomplete="off" autocapitalize="off"` (`characters` for the upper-case name fields); `tests/shell/test_shell_kiosk.py` checks every input the shell creates.

## Boot: self-healing shell and no blank first frame

- Order at power-on: backend (system service) first, then the login session (autologin on tty1, sway, `shell.sh`). `shell.sh` waits for `/api/state`
  before starting Chromium, but the backend may still be busy, and a module of the page can fail to load once. The failure seen on the Pi (the static
  tab bar with an empty status area and an empty body, 52 min after boot) is most likely such a one-off (a module failing to load once, so `main.js` never ran); this is the likely cause, not confirmed: nothing was logged at the time. Boot-time snapshots (`tests/fixtures/pi_boot_snapshot.json`,
  and variants with services down / optional keys missing) render fine (`tests/shell/test_shell_boot.py`), so the shell code is not what throws.
- Watchdog (inline classic script in `index.html`, before the module graph). The app calls `window.__amberBootReady()` after its first render. Not ready
  after 20 s (and the backend answers `/api/state`), a `<script>`/`<link>` load error, an uncaught error or an unhandled rejection before ready: one
  `POST /api/log` (reason, the failing files from the resource timing list, attempt number), then `location.reload()` after 1, 2, 4 ... at most 30 s
  (counter in `sessionStorage`, reset once ready). If the backend is down the page does not reload (it would land on Chromium's error page) and looks again every 4 s. After
  ready nothing reloads the page.
- No blank first frame: the sway config starts the shell window at `opacity 0` (over the black `swaybg`). After the first paint the page sends
  `shell.ready` and the backend runs `swaymsg '[app_id=...] opacity 1'`. Fallback: `shell.sh` runs the same swaymsg 20 s after starting Chromium, so a broken page never
  leaves a black panel (one sleeper process per respawn, harmless). The Spotify sign-in window is not affected (its app_id differs). While sway has a socket but
  swaymsg fails or hangs, every touch (`activity()` forces a display retry) runs one swaymsg (5 s timeout).

White frame still seen after the opacity fix: investigation on the Pi (the panel in the session; frames from `grim` every 45-120 ms, the shell window restarted with
`pkill -f 'chromium.*--app=http://127.0.0.1:8080/'`, also with dropped page cache and four busy loops to imitate boot load, plus a headless sway for the sway start):
- The shell window path showed no white frame in any captured run (output black until the window shows). Runs that captured the UI appearing (e.g. a restart whose reveal was logged at 18:32:01.664, UI in the frame at 18:32:01.707) show the amber UI as the first visible frame; the tiled probe runs only show black.
  `output * power on` and re-asserting `output HDMI-A-1 mode 960x544` do not toggle the HDMI encoder (ftrace of `vc4_hdmi_encoder_post_crtc_{disable,enable}`: no events;
  `power off` then `on` does), so the backend's `display True` at boot (about 2 s after sway) cannot resync the panel. Sway's own empty output and `swaybg` are black.
- Where white does exist: Chromium's unpainted surface is light (about #eee) and is shown for one frame when a window is resized right after it maps (reproduced
  with a floating, resized probe window: 3 of 8 runs caught it, with or without the `opacity 0` rule: `for_window` commands run after the first frame, so they cannot hide it).
  `--force-dark-mode` turned that frame dark grey (about #393939) in the same probe. The tiled shell window never showed it in 28 runs; it is a lead, not a proven cause.
- squeekboard (started by the sway config) draws its keyboard for one frame when it starts (seen after a restart of it).
- Not observable from here: firmware, kernel console (the login text on tty1 until about 2 s before sway) and sway's first modeset (HDMI resync, panel behaviour). A flash that
  is on the panel but absent from the recorded frames is one of those.
- To settle it on a real boot: `touch ~/amber/data/bootrec.flag` and reboot. `bootrec.sh` (started from the sway config, a no-op without the flag) saves
  about 8 frames/s for 45 s from the start of sway into `~/amber/data/bootrec/<date>/` (240x136 ppm, file names are epoch seconds with milliseconds, e.g. `1765527000.123.ppm`; line them up with
  `journalctl -b -o short-precise`) and removes the flag (the capture itself adds some load to the boot it measures). Look at the frames around the "shell window revealed" line:
  `for f in *.ppm; do echo $f $(magick $f -format '%[fx:mean]' info:); done`. A white frame in the list means software (the frame then shows which surface);
  none means the flash is before sway or in the panel.

Watched-reboot checklist (white flash and boot):
1. Before rebooting, on the Pi in the session: `swaymsg '[app_id="^chrome-127\.0\.0\.1__-"] opacity 0'`, `grim /tmp/a.png` (black), then `opacity 1` and `grim` (UI). Proves opacity works.
2. Reboot and film the panel (phone, slow motion). Note the phase of any flash: firmware/kernel (0-4 s: 640x480 simplefb, then vc4 modeset to 960x544), sway start (about 12 s: HDMI resync), or Chromium (about 17 s).
3. Journal (`journalctl -b -u amber-backend`): expect at most one `desktop display ... failed ... (retrying with backoff` line (not one per second), then `ok again after N failed tries`; `shell window revealed` a few seconds after Chromium starts. No `shell boot:` line on a healthy boot; if present it names the reason and the failing files.
4. Backend reveal vs fallback: `shell window revealed` in the journal = backend reveal; no such line but the UI appeared about 20 s after Chromium start = shell.sh fallback (the page did not report ready: look for `shell boot:`). `shell window not revealed: sway matched no window` = app_id mismatch.
5. Panel stays black: `swaymsg '[app_id=".*"] opacity 1'` as the login user; check `grim` and the journal for `shell boot:` lines. Black after 20 s means opacity does not work: remove the `for_window ... opacity 0` line from the sway config.
6. If the flash is still there and happens before sway/Chromium start, it is the panel or an HDMI resync, not software; next candidates: `video=HDMI-A-1:960x544@60` on the kernel command line, and dropping `output HDMI-A-1 mode 960x544` (the panel's preferred mode already is 960x544).

## Spotify (Soloist, milestone S1)

- **Soloist** is Spotify's official headless Connect client. Installed per user (`~/.local/bin/soloist`, no sudo), downloaded
  on the device by the installer step `soloist` (`installer/soloist.py`) and `amber.soloist_update`; never committed or
  redistributed. The API key lives in `data/secrets/soloist.env` (`SOLOIST_API_KEY=`, mode 600; never logged). The installer
  hands it to `soloist setup-api-key` on stdin, which keeps it (obfuscated) in `~/.local/share/soloist/credentials/api_key`; the
  unit starts Soloist without `-k`, so the key is not in its command line. A fingerprint (`key_fp` in install-state) re-stores it
  when soloist.env changes. Missing key: the installer asks (hidden input); `--yes`: Soloist is skipped with a warning.
- **User units** (`system/home/.config/systemd/user/`, enabled by `.wants` symlinks, i.e. `systemctl --user enable` without needing a bus):
  `amber-soloist.service` (`soloist -n <spotify.device_name> --audio-device amber_loopback --ws 127.0.0.1:<spotify.ws_port> -i 100`,
  `Restart=always`, skipped by `Condition*` until key and binary exist; `ExecStopPost` starts the update unit on exit status 10),
  `amber-soloist-update.service` (oneshot, `python -m amber.soloist_update`) and `amber-soloist-update.timer` (5 min after boot, weekly, persistent).
- **Update policy** (`soloist_update.py`): download, extract only the `soloist` member, require that it runs and prints a parsable
  `--version`; install atomically only if the build differs and is not older; restart only when idle (backend `/api/state`
  `now.playing` false) or when the running build expires in < 7 days, otherwise `restart_pending` in `install-state.json` (key
  `soloist`: version, build, build_date, expires, checked) is retried by the next run. Expiry = build epoch + 90 days, logged on every run.
- **Boot race and recovery**: Soloist restores its saved session at start; with no DNS yet it logs "login failed" and never retries.
  Two guards. (1) The unit has an `ExecStartPre` that waits up to 60 s (`getent hosts apresolve.spotify.com`, 2 s steps) and then
  starts anyway (a user unit cannot be ordered after `network-online.target`). (2) The backend client: on `auth_state logged_in:false`
  with a saved session (`saved_session_exists()`: a non-empty directory under `settings/Users/` or `cache/Users/` in `~/.local/share/soloist`; an unpaired Soloist already has many other files) it runs
  `systemctl --user restart amber-soloist` after 10 s, 30 s, 2 min, then every 10 min; a good login resets the backoff. No saved
  session = the real "not paired" case: no restarts. While recovering, `state.services.spotify_connecting` is true and `spotify_paired`
  null; the shell shows "SPOTIFY CONNECTING..." instead of the pairing instruction (shown only when `spotify_paired` is false);
  Spotify play commands fail with "Spotify is connecting".
- **Backend** (`backend/spotify.py`): aiohttp websocket client with reconnect backoff (1 s doubling to 30 s), quiet when Soloist is absent.
  Events map to `now` (source `spotify`, title, artist = creators joined by ", ", album, `album_uri`, `context_uri`, `uri`, duration,
  position/`updated_at` from `position_sync` (Soloist's `timestamp_ms` if within 30 s of the Pi clock, else receipt time), `playing`,
  `cover_url` = the `large` cover). Soloist starting playback selects source `spotify` (and pauses MPD); leaving the source pauses Soloist.
  `playback_state` carries no covers, so a track is only fully described after `track_changed`.
- **Volume policy**: Soloist stays at 100 % (it attenuates in software). A `volume_changed` to v != 100 (phone slider) is mapped to
  dB = min_db + (max_db - min_db) * (v/100)^0.5 using the current output's limits (`VolumeModel`, so the headphone cap and the +6 dB
  rise limit apply), applied through `set_volume`, and Soloist is set back to 100; events with v == 100 are ignored (no loop). A Soloist
  found below 100 % at first connect is reset to 100 without touching the DSP.
- **Shell**: SRC > SPOTIFY selects the source and opens the browser; NOW shows "CAST TO <name> FROM THE SPOTIFY APP" while nothing is loaded
  (or "SPOTIFY ENGINE NOT RUNNING" / "PAIR: CHOOSE '<NAME>' IN A SPOTIFY APP ONCE", S5). Covers are loaded straight from Spotify's CDN with `crossOrigin=anonymous`.

## YouTube (yt-dlp + mpv)

Source `youtube` (`backend/youtube.py`, shell `screens/youtube_settings.js`, the YOUTUBE provider in `browse.js`).

- **Search**: `yt-dlp --flat-playlist -J ytsearchN:<q>` as an async subprocess with a 25 s timeout (the loop never blocks). yt-dlp has no
  offset, so page k asks for `10*(k+1)` results and slices (cap 50). Rows: uri `youtube:video:<11 char id>`, subtitle = channel,
  duration, thumbnail `https://i.ytimg.com/vi/<id>/mqdefault.jpg` (dithered like Spotify covers). Titles/channels are remembered per id
  so the queue and `now` show them. `browse.search {source: "youtube"}` returns one `VIDEOS` section (or a flat page when `types` is given: MORE).
- **Playback**: one mpv process per listening session, started on demand and **quit on stop** (so its window goes with it), with
  `--idle=yes --input-ipc-server=$XDG_RUNTIME_DIR/amber-mpv.sock`, controlled over that socket (JSON lines; `observe_property` for pause,
  duration, time-pos, path, playlist, vo-configured). Properties become `now` (title, channel as artist, duration, position, thumbnail as cover).
  `time-pos` is only reported when it jumps (seek/skip), the shell extrapolates from `updated_at`.
- **Window**: mpv runs as a normal Wayland window under the running sway (`--fullscreen --wayland-app-id=amber-mpv`), not on DRM/KMS directly:
  sway owns the display (the shell and the keyboard live in it), and a second DRM master is not possible while it runs. When mpv reports
  `vo-configured`, `Desktop.show_player` moves the window to the app workspace and focuses it. Encoder long-press (`app.home`) sets mpv's
  `vid=no` (no video decoding behind the shell, the sound goes on, the window closes) and refocuses the shell. The hidden state is kept for the following
  queue entries (state `youtube.video_hidden`, false for audio-only entries); NOW then shows a SHOW VIDEO button that calls `youtube.video` (`vid=auto`).
  Nothing is bound to a hold near 5 s.
- **Touch way back** (the bench has no encoder): mpv cannot draw web UI, so the backend binds keys over IPC (`keybind`) when it starts mpv:
  `MBTN_LEFT` (a touch arrives as a left click under sway) -> `script-message amber-tap`; `MBTN_LEFT_DBL`, `ESC`, `BS`, `MBTN_BACK`, `XF86_BACK` ->
  `script-message amber-home`. mpv sends these as `client-message` events on the socket. `amber-home` runs the controller's `app.home` (hide the
  video, keep the sound, refocus the shell). The first `amber-tap` draws a bar with `osd-overlay` (ASS, 1280x720 virtual resolution, amber
  `#FFB000` on black, along the bottom, 90 px high = 68 px on the 544 px panel): HOME, PAUSE/PLAY, STOP; it removes itself after 4 s (`BAR_S`).
  While the bar is up, the next tap is hit-tested with `mouse-pos` and `osd-dimensions` (`hit_button`): HOME = `app.home`, PAUSE/PLAY toggles and
  redraws, STOP quits mpv and goes home, a tap in the gaps keeps the bar, a tap on the picture hides it. Hiding the video (HOME) also removes the
  bar. `youtube.stop` while a video is on screen goes home too. The hidden-video state and SHOW VIDEO are unchanged. Not checked on a device:
  that a sway touch reaches mpv as `MBTN_LEFT` with a valid `mouse-pos`.
- **Stalled streams** (seen on the device: after a pause the stream froze with `paused-for-cache`/`core-idle`, time-pos stuck, NOW still "playing"): a
  watchdog (every `watch_s` 1 s) looks at the current entry. Unpaused, loaded, time-pos not changed for `STALL_S` 8 s (the clock restarts at each
  time-pos change, unpause and new file; an entry that has not started yet is left alone): `playlist-play-index <current>` + `pause=no`, which makes mpv
  re-run ytdl and get a fresh stream URL (the queue and the entry's options stay); on `file-loaded` the saved position is restored with
  `seek <pos> absolute`. At most `STALL_RETRIES` 2 reloads per entry (counted per video, forgotten on a new PLAY); then `youtube.error` =
  `STREAM STALLED` (the NOW screen shows it under the title; no event) and `now.playing` false, no loop; any new time-pos movement, transport or play clears it. Resuming (`play`/toggle)
  after a pause longer than `RELOAD_AFTER_PAUSE_S` 60 s reloads first (the URL may have expired), without using up a retry. The stall check uses the
  Position: the last good time-pos of each video is kept (`_good`); every reload of the entry returns to it, never to the 0 / unavailable time-pos of
  a reload that has not played yet (while reloading, time-pos below the saved position is ignored, NOW keeps showing it, `path` blinking to null does
  not zero it). STREAM STALLED is only cleared by a new play, a transport command or a seek, or by real progress more than 2 s past where it stalled
  (not by the reload's first frames, a stop or idle). The stall check uses the
  injectable clock; tests drive `_check_stall()` by hand. Snapshot `youtube.error` is null or `"STREAM STALLED"`.
- **mpv away while its window is on screen** (found on the device: sway stayed on the empty app workspace, black panel): the service refocuses the
  shell (`Desktop.home`, workspace 1, via the `on_gone` callback) in one place for every way the window can disappear: mpv exit or crash (`pkill -9`,
  the IPC socket ends), `stop()` (source change, `youtube.stop`, STOP in the bar), and the window unmapping by itself (`vo-configured` goes false for
  longer than `gone_delay` 0.4 s: end of the video, a queue jump to an audio-only entry; a video -> video flicker does not count). It acts once per
  window (`_take_window` clears the flags), is logged (`mpv window gone: refocusing the shell`), and does nothing when the video was hidden
  (HOME already refocused) or the entry was audio only.
- **Audio**: `--ao=pipewire --audio-device=pipewire/amber_loopback` (the Amber sink, like MPD and Soloist), `--volume=100` always: the volume
  is CamillaDSP's (encoder, `volume.*`), so mpv has no volume command.
- **Quality**: the Pi 5 has no H.264 hardware decoder, so video is decoded in software: format `bestvideo[height<=?H][vcodec~='^(vp0?9|av01)']+bestaudio/bestvideo[height<=?H]+bestaudio/best[height<=?H]/best`
  with H = setting `youtube.max_height` (480/540/720, default 720) and `--profile=fast`. Audio only: `bestaudio/best` and `vid=no` per entry.
- **Queue** = mpv's playlist (`queue.*`: jump = `playlist-play-index`, remove, move, clear; full editing). Each entry carries its own
  per-file options (`loadfile <url> replace|insert-next|append -1 ytdl-format=..,vid=no`, values length-quoted `%n%`), so a queue can mix video and audio
  entries. `browse.play`: `now` replaces the queue, `next` inserts after the current entry, `queue` appends. No shuffle/repeat.
- **Settings**: `youtube.default_mode` (video/audio, used when `browse.play` has no `audio`), `youtube.max_height`; both live, SRC > YOUTUBE > EDIT.
  Snapshot key `youtube` `{available, running, video}` (available = yt-dlp and mpv found; SRC shows YT-DLP / MPV MISSING).
- **Source rules**: playing selects `youtube` (pauses MPD, Spotify and Bluetooth the usual way); leaving it quits mpv, so the last started source wins.
  Transport maps to mpv (`pause`, `playlist-next`, `playlist-prev` or restart when more than 3 s in); `transport.seek` works.
- **yt-dlp must be current**: YouTube breaks old versions and Debian trixie ships 2025.04.30 (checked on the Pi), so yt-dlp is pip-pinned in the
  venv (`deps/requirements.txt`, found at `.venv/bin/yt-dlp`, fallback `PATH`). A bump of that pin is the update path: the normal SYS > UPDATE
  runs `install.sh`, which re-runs pip when the file changes. Current yt-dlp also needs a JavaScript runtime to solve YouTube's challenges: `nodejs`
  from apt (`deps/apt.txt`), enabled with `--js-runtimes node` (search) and `--ytdl-raw-options=js-runtimes=node` (mpv's ytdl hook), plus the
  pinned `yt-dlp-ejs` solver scripts. A failing search says `YT-DLP FAILED: UPDATE IT`.
- Tests: `tests/backend/test_youtube.py` (fake yt-dlp JSON, fake mpv IPC socket), `tests/shell/test_shell_youtube.py`. Mock: `MockYoutube` for `--mock-hw`.
  Not covered by tests, check on the device: decode performance, window focus, audio routing.

## USB inputs (SRC > USB, `backend/usbin.py`)

The analog input of a USB capture card (a line-in dongle such as the Behringer UCA/CODEC, an audio interface) as a source `usb`. Spike notes:
`docs/spikes/outputs-spike.md` section 3. USB drives with music files are not part of this.

```
 USB capture card --(WirePlumber 53-amber-usbin.conf)--> PipeWire Audio/Source alsa_input.usb-*
     --> pw-loopback (child process of the backend, node names amber_usb_in/amber_usb_out) --> sink "Amber" (aloop) --> CamillaDSP --> outputs
     \--> pw-cat (meter: s16 stereo on stdout, peak per 100 ms) --> state.usb.level_db
```

- **Model**: one input per capture card of the device registry (`hardware.Card.capture`), keyed by the registry id (`usb:<vid>:<pid>@<port>`). A card with
  several capture devices or channel pairs would still be one row (the CODEC has one stereo capture stream; nothing else was seen); only one input plays
  at a time (it is a source). `UsbIn` (service) decides nothing about other sources: the controller does (below).
- **WirePlumber** (`system/home/.config/wireplumber/wireplumber.conf.d/53-amber-usbin.conf`, after rule 51 that disables every card): `alsa_card.usb-*` is
  enabled again, `alsa_output.usb-*` nodes are `node.disabled` (a USB card never becomes a PipeWire output or the default sink; extra outputs on it stay
  CamillaDSP bridges, and the card is full duplex), input nodes suspend after 1 s so the card is free again for room correction. HDMI and the DAC8x
  (platform cards) stay disabled. The installer restarts WirePlumber when the file changes. Narrow the match to one card name to limit exposure.
- **Start** (`UsbIn.start(id)`): resolve the card, find its capture node in `pw-dump` (match: `alsa.card` = the card index of the scan, else the card
  name, else `api.alsa.path`; up to 6 s while WirePlumber creates it), spawn `pw-loopback -n amber_usb -l <usb.latency_ms>` with capture
  `target.object=<node>` and playback `target.object=amber_loopback`, both `node.dont-fallback=true node.dont-reconnect=true` (a vanished card must not
  record something else), start the meter, apply the trim with `pw-cli set-param <node> Props { volume: <linear> }` on the playback stream (retried
  until the stream node exists). Errors keep the source `usb` and show the reason: `state.usb.error` (`NO USB AUDIO INPUTS`, `INPUT NOT AVAILABLE`,
  `INPUT NOT READY: <card>`, `PW-LOOPBACK MISSING`, `ROOM CORRECTION HAS THE INPUT: LEAVE IT FIRST`, `INPUT STOPPED UNEXPECTEDLY`, `<CARD> UNPLUGGED`).
- **Ducking**: the aloop sink xruns when a stream joins or leaves, so `Controller._usb_start` / `_usb_stop` (also used when another input is played and when the source changes
  away) wrap the change in the usual mute ramp: `_duck(True)` -> pw-loopback -> wait until the loopback's playback stream is `running` in `pw-dump` (the link; up to 6 s) -> trim applied -> `_duck(False)`
  (back to the user's mute state). The unplug path is not ducked (the card is gone).
- **Supervision**: a task awaits pw-loopback; if it ends by itself the input stops (state `error`, meter and process cleaned up), no restart loop. Stop =
  terminate, kill after 2 s. The backend shutdown stops the child too.
- **Hot-unplug**: `Controller.on_devices` hands the removed ids to `UsbIn.card_removed`; the input in use stops with `<CARD NAME> UNPLUGGED`, the source stays
  `usb`, `now.playing` false, NOW shows the reason inline (no notice/toast). SRC greys the USB row when no capture card is left. It does not restart on replug.
- **Mutual exclusion**: `_select_source` stops the input when another source is picked and pauses MPD when `usb` is picked; the other sources already
  go through `_select_source` (Spotify, Bluetooth, YouTube, NAS), so the last started wins. An MPD that is started while `usb` is the source takes over
  (as for Bluetooth). `usb` is never resumed at boot (the persisted source falls back to `nas`).
- **Room correction**: `_rc_blocker` says `A USB INPUT IS PLAYING: SELECT ANOTHER SOURCE FIRST` (shown in the wizard, refuses `rc.next`/`rc.measure`), `rc.start`
  is refused with the same text, and playing an input whose card the wizard's SETUP meter or a sweep has open (`_rc_has_card`: step setup/measure and the wizard's
  mic device is that card id) is refused with `ROOM CORRECTION HAS THE INPUT: LEAVE IT FIRST`; the input row then reads `IN USE BY ROOM CORRECTION`.
  The handover is deterministic: `Host.release_input` (-> `UsbIn.release()`) is awaited by the wizard in `start()` (after the step is SETUP, before the meter's first
  arecord) and before every sweep (`next`, `measure`): it stops every auto-switch listener, awaits the exit of its pw-cat, then waits until no capture card's PipeWire source
  is `running` any more (up to 3 s) while `hold_monitors` keeps listeners from restarting.
- **Auto-switch on signal** (per input, `usb.inputs.<id>.auto_switch`, off by default): while the input is not playing and nothing else is, a pw-cat
  meter listens on it; a peak of the raw input (before the input's trim; trim is a playback gain) above `usb.auto_threshold_db` (default -45 dBFS) for `usb.auto_hold_s` (3 s) while `is_playing()` is false selects the input.
  The listening holds the card open, hence off by default; room correction taking the card (`_rc_changed` -> `sync_monitor`, and the meter loop re-checks every 100 ms) ends the listening at once. One meter per enabled input.
- **State** `usb`: `{available, state: idle|starting|running|error, error, device, name, level_db, inputs: [{id, name, state: playing|available|busy, trim_db, auto_switch}]}`.
  `level_db` is the peak of the last 100 ms after trim (null when not running, published at most 5 times a second and only when the 0.1 dB value moves).
  `now` for the source: `{source: "usb", title: "USB · <CARD NAME>", device, playing: state == running}`, no artist, album, queue or position.
- **Commands**: `source.select {source: "usb", device?}` (`NO USB AUDIO INPUTS` without a capture card), `usb.play {device}` (a card that is not present:
  `NO SUCH USB INPUT` / `INPUT NOT AVAILABLE`; a different input while one plays rebuilds the stream), `usb.set_input {device, trim_db?, auto_switch?}`
  (stores `usb.inputs`, trim -12..12 dB applies live, `NO SUCH USB INPUT` for an id that is neither present nor stored). Settings: `usb.inputs` (object, `ui: false`,
  check `usb_inputs`), `usb.auto_threshold_db`, `usb.auto_hold_s` (UI), `usb.latency_ms` (loopback latency, 20, `ui: false`; changing it restarts a running input).
- **Shell** (`screens/usb.js`): SRC has a `USB` row (subtitle `N INPUT(S)`, `PLAYING: <CARD>`, or `NO USB AUDIO INPUTS` greyed, a tap only notes); a tap opens
  `SRC / USB`, one row per input with `PLAYING | AVAILABLE | IN USE BY ROOM CORRECTION`, tapping plays it and goes to NOW; the row's EDIT opens
  `SRC / USB SETTINGS` (per input TRIM stepper and SWITCH TO IT ON SIGNAL, then threshold and hold time). NOW with source `usb`: title `USB · <CARD>`, the
  progress bar is the input level (-60..0 dBFS) with `LEVEL` / `-12.3 dBFS` in the time line, prev/play/next and QUEUE are hidden (volume stays), a start/unplug
  error shows in the inline error line under the title. Per-row live levels are not shown (it would need a meter on every idle card).
- Tests: `tests/backend/test_usbin.py` (fake PipeWire and processes: start/stop, trim, level, process death, unplug, exclusion with every source and room
  correction, auto-switch, per-input settings), `tests/shell/test_shell_usb.py` (mock: `?usb=none|one|two|busy`, `amberMock.usbUnplug()`, `dev.usbCalls`).
  `MockUsbIn` for `--mock-hw` (a pretend card and a wandering level).
- **Not verified on the Pi** (needs a cable and the lead's deploy): the node match against real `pw-dump` props, `pw-cli set-param ... Props { volume }` as the trim,
  `pw-cat --record --target <node> -` on stdout, latency (`pw-top`), whether ACP probing of the enabled USB cards disturbs a running CamillaDSP bridge on the
  same card, whether the idle source releases the card within 1 s, audio content.

## Network (SYS > NETWORK)

`backend/network.py`: `NmcliBackend` drives NetworkManager through `nmcli -t` (terse output, `\:` escapes handled; `_run` is injectable so tests never run nmcli), `MockNetworkBackend` is the in-memory twin (tests, `--mock-hw`), `NetworkService` caches the `network` state (polled every 12 s and refreshed right after each command), serialises the commands and reports changes to the controller. `network.available` is false when `nmcli` is missing or NetworkManager is not running; the shell then says so. A saved profile is matched to a network by its connection name (nmcli names the profiles it creates after the SSID); `known` lists the saved Wi-Fi profiles. The polkit rule `52-amber-network.rules` (installed like 50/51) lets the login user use the NetworkManager actions `network-control`, `enable-disable-wifi`, `wifi.scan`, `settings.modify.system` and `settings.modify.own`; `network-manager` is in `deps/apt.txt`. `state` is nmcli's device state (`connected`, `disconnected`, `unavailable`, ...), `method` is `dhcp` or `static` (from the connection's `ipv4.method`). Shell: `screens/network.js`, one tab per interface (WI-FI / ETHERNET): one summary line (`CONNECTED · SSID · IP · 82%`) with a DETAILS toggle for the full status grid (closed by default, so the Wi-Fi list gets the room), CONNECT / DISCONNECT, IP CONFIG sheet (DHCP or static, checked in the shell and again in the backend, always confirmed); Wi-Fi also has on/off, SCAN and the list with signal bars / lock / CONNECTED / SAVED, an action sheet and a password sheet with the on-screen keyboard; the SYS menu row shows the SSID, `ETHERNET` or `OFFLINE`. `NetworkService` adds `wifi.connecting` (NetworkManager reports `connecting*`, or a connect command is running) and `wifi.error` `{ssid, reason}` (the last failed connect, cleared by the next attempt or a success on that SSID); the top bar shows `WIFI CONNECTING...` meanwhile, and the network screen the state `CONNECTING...` and, after a failure, a line `COULD NOT CONNECT TO <ssid>: <reason>` while the top bar says `OFFLINE`.

## Bluetooth A2DP sink (milestone B1, first half)

Amber accepts phones as a source. Audio: BlueZ (bluetoothd) + WirePlumber's bluez5 monitor
(`libspa-0.2-bluetooth`, rules in `system/home/.config/wireplumber/wireplumber.conf.d/52-amber-bluez.conf`:
A2DP sink role only, SBC/SBC-XQ/LDAC/aptX, no HFP/HSP, no AVRCP absolute volume, `bluez_input.*` nodes
resampled at quality 10) -> the "Amber" loopback sink -> CamillaDSP. Amber's own volume is the only volume.
The adapter class is set by `system/etc/bluetooth/main.conf` (bluez 5.82 has no main.conf.d; installer restarts
`bluetooth.service` only when that file changed). `amber-backend.service` has group `bluetooth`.

Control: `src/amber/backend/bluetooth.py`. `BluezBus` is a thin D-Bus interface (`DbusFastBus` = dbus-fast
on the system bus; tests use a fake). `BluetoothService(bus, cfg, on_change)` holds the logic;
`MockBluetooth(on_change, cfg)` has the same API for `--mock-hw` (one fake paired phone; `simulate_pair()`).
Nothing is stored by Amber: BlueZ keeps the pairings in `/var/lib/bluetooth` (the installer never touches
it); "connected" is derived from BlueZ at start and from its signals.

Settings (all ui, `bluetooth.*`): `enabled` (restart), `device_name` (live, via `apply_settings`; the adapter Alias, default
"Amber"), `pair_window_s` (live, 30..300, default 120), `auto_source` (live; the controller's decision to
switch the source when a phone starts playing - the service does not read it).

Public API (all methods are quiet and return False/None when BlueZ is absent; none raise):
- `await start()`: starts the background loop (connect, set up, reconnect with backoff 2 s..60 s, re-setup
  after bluetoothd restarts or the adapter is replugged) and waits up to 10 s for the first attempt.
  `await stop()`: closes the window, unregisters the agent, closes the bus.
- `snapshot()` returns exactly
  `{"available": bool, "pairing": {"active": bool, "until": float|None}, "devices": [{"addr","name","paired","connected","trusted"}], "connected": bool, "playing": bool, "player": None | {"status","title","artist","album","duration_s","position_s","updated_at"}}`.
  `until` and `updated_at` are wall-clock epoch seconds. `devices` are the paired ones, sorted by name; `connected` =
  any paired device connected; `playing` = a `MediaTransport1` is `active` (audio is flowing); `player` is the
  active AVRCP player (the playing one, else the first) or None; `status` is BlueZ's ("playing", "paused",
  "stopped", ...); text/duration are None when unknown; `position_s` was valid at `updated_at`, extrapolate
  while status is "playing". `connected` and `playing` can be true without a `player` (phone without AVRCP).
  **Position / player sync**: BlueZ sends `Position` rarely (on a state or track change), so the service keeps an *anchor*: on every
  `PropertiesChanged` of the player, while the old status was `playing`, `position_s` is first advanced by the time since `updated_at`
  and only then are the new properties merged (an unrelated property such as Shuffle used to move `updated_at` without the position:
  the bar jumped back; a pause without a `Position` froze the bar at a stale value). A new track (title/artist/album/track number
  differ) restarts at 0 unless the signal carries `Position`; a late `Duration` or a repeated `Track` does not reset it; the position is
  clamped to a known duration; a missing duration stays `None` (no bar). Re-anchoring that keeps the same trajectory does not call
  `on_change` (a seek or a state change does). The active player is: a playing one, else one of a connected device, else the most
  recently updated, so a phone that reconnects (new player path `.../player1`) is followed at once. `play()`/`pause()` show the new status
  at once after the phone accepted the call, and `verify_s` (2.5 s) later `Status` is re-read once and corrected when the phone never
  signalled. The controller takes `now.playing` from the player status when it is definite (`playing`/`paused`: the A2DP transport stays
  `active` for seconds after a pause) and from the transport (`active`) otherwise or without a player; `pending` is transient and ignored.
- **Absolute volume** (`MediaTransport1.Volume`, uint16 0..127, present only while the phone supports AVRCP absolute volume):
  `volume_supported`, `volume()`, `await set_volume(v)` (False when unsupported/refused), `on_volume(v)` (assigned by the controller,
  sync) for changes made on the phone. Not forwarded: repeated values, the echo of our own write (same value within 1.5 s), and the
  phone's first report within 1.5 s after the transport appeared. The appearance/disappearance of a volume transport triggers `on_change`.
- `on_change()` (no arguments, sync) is called when the snapshot changed (not for position-only refreshes);
  the controller re-reads `snapshot()` and broadcasts.
- `await pair_start(seconds=None)` -> `until` (or None when unavailable): default is `bluetooth.pair_window_s`.
  Sets Pairable+Discoverable, our own timer closes it; calling again restarts the window. Closes on the first
  successful pairing (the device is then set Trusted). `await pair_cancel()`. `until` property.
  The agent (`/amber/agent`, DisplayYesNo, default agent) shows the 6-digit passkey of a new pairing on the panel
  (`snapshot()["confirm"]`, command `bt.pair_confirm {accept}`; reject, 30 s timeout, the phone cancelling or the window
  closing refuse it) and rejects with `org.bluez.Error.Rejected` while the
  window is closed, and always rejects PIN/passkey requests; `AuthorizeService` allows the A2DP/AVRCP UUIDs for
  trusted devices or ones pairing now.
- `devices()` (same list as in the snapshot); `await forget(addr)` (Adapter1.RemoveDevice), `await connect(addr)`,
  `await disconnect(addr)`: bool.
- `await play()/pause()/next()/prev()`: AVRCP via the active MediaPlayer1; bool (False without a player).
- `await apply_settings()` re-applies `device_name`. `await wait_idle()` is for tests.

### Bluetooth source (second half: controller and shell)

- **Wiring**: `build()` creates `BluetoothService(DbusFastBus(), lambda: ctrl.cfg, ctrl.on_bluetooth_change)` when `bluetooth.enabled` (`MockBluetooth` under `--mock-hw`) and sets `ctrl.bluetooth`;
  `Controller.start()` starts it in a background task, `stop()` stops it. `bluetooth.device_name` is applied live (`apply_settings`), `enabled` needs a restart.
- **Source rules, "last started wins"** (`controller._on_bluetooth`, `_select_source`, `_on_spotify`, `_on_mpd`):
  - A phone starts streaming (`bluetooth.playing` false to true) and `bluetooth.auto_source` is on: Soloist is paused (when it is the playing source), MPD is paused, the source becomes
    `bluetooth`, `now` is filled from the AVRCP player and `activity()` wakes the screen / leaves soft standby (the idle machine sees `now.playing`). With `auto_source` off a phone never
    preempts (select the source by hand in SRC > BLUETOOTH; the audio itself is mixed by PipeWire whatever the source says).
  - Spotify starts (Soloist playback, browse/queue actions, the "play here" takeover through `ensure_active`) or MPD starts while the source is `bluetooth`: everything goes through
    `_select_source`, which sends AVRCP `pause` to the phone (no disconnect) and selects the new source. If the transport is still active `bt_pause_check_s` (2 s) later, the notice
    `PHONE STILL PLAYING - PAUSE IT ON THE PHONE` is sent (phones without AVRCP control cannot be paused from here). MPD starting is recognised as a not-playing to playing change (a
    3 s quiet window follows our own MPD pause, so MPD's last poll does not flip the source back).
  - Selecting `bluetooth` by hand pauses MPD when it was playing; the phone is not asked to play. Leaving `bluetooth` clears `now` (no stale phone metadata under another source).
  - Phone disconnects or stops: the source stays `bluetooth` with an empty `now` (the shell shows "CONNECTED: <name>" or the pairing hint).
- **Volume sync** (controller, `bt_volume_push` / `_bt_apply_phone_volume`): Amber's master volume (dB, the CamillaDSP main volume) is the only
  gain; WirePlumber keeps `bluez5.enable-hw-volume = false`, so the phone's absolute volume never attenuates the stream, it is only a remote
  control for Amber's volume. Mapping = the Spotify curve: `dB = min + (max - min) * (v/127)^0.5` (inverse `v = 127 * ((dB-min)/(max-min))^2`),
  `max` = the cap of the active output (speakers `audio.max_volume_db`, headphones lower); phone to Amber on a 0.5 dB grid.
  Amber to phone: every `set_volume` (encoder, UI, headphone plug) and a newly appeared volume transport push the value, debounced 150 ms,
  latest wins, skipped when the phone already has it. Phone to Amber: only while the source is `bluetooth` and a phone is connected (otherwise
  ignored). Loop prevention: the service drops echoes of its own writes; a phone value within 5/127 (half a step of a 15-step Android phone) of what we pushed in the last 2 s is
  its quantised echo; a volume change that came from the phone is not pushed back; if the output cap clamps
  the request (headphones: +6 dB per jump) the phone's slider is put back to the real value. Phones without absolute volume have no `Volume`
  property: nothing is read or written and Amber's volume stays the only one. Mute is not mirrored. Setting `bluetooth.absolute_volume` (live, default on; SRC > BLUETOOTH > EDIT) turns the whole thing off.
- **Transport**: `transport.*` with source `bluetooth` goes to AVRCP (`play/pause/next/prev`; `toggle` follows `now.playing`); no phone: notice `NO PHONE CONNECTED`, no player:
  `PHONE HAS NO PLAYER CONTROL`. The queue of `bluetooth` stays "NO QUEUE FOR THIS SOURCE".
- **Shell**: `screens/bluetooth.js` (route `bt`, a sub-screen of SRC; SRC > BLUETOOTH selects the source and opens it): header with BACK and PAIR (shows `CANCEL m:ss` while the window is open,
  tap again cancels), a status line (`NOT AVAILABLE` / `PAIRING — VISIBLE AS AMBER 1:43` / `CONNECTED: <name>` / `NO PHONE CONNECTED`), one row per paired device (64 px; tap = connect or
  disconnect, a FORGET button opens a confirm sheet; FORGET is dimmed until its row is focused and sits 24 px from the row; the connected row is filled amber with a black name). A phone that connects while the pairing window is open ends the window (the screen sends `bt.pair_cancel`; the backend only closes it on a new pairing). Encoder: rotate/push over BACK, PAIR, rows and FORGET; long-press closes the sheet, else back to SRC. NOW with source `bluetooth`:
  title/artist/album from AVRCP, a phone glyph instead of a cover (`dither.js` `showCover(..., 'phone')`), QUEUE hidden, the progress bar only when a duration is known, "CONNECTED: <name>"
  or "PAIR A PHONE: SRC > BLUETOOTH" while nothing is loaded. SRC > BLUETOOTH > EDIT (SRC / BLUETOOTH SETTINGS, `bluetoothSettings` in `screens/bluetooth.js`): enabled, pairing window, auto source (the device name is shown, not edited: the settings rows have no text entry).
  Mock: `?mock=1&source=bluetooth` (phone connected and playing), `&bt=none` (nothing connected), `&bt=off` (no adapter); calls land in `window.amberMock.dev.btCalls`.
  Tests: `tests/backend/test_bluetooth_controller.py`, `tests/shell/test_shell_bluetooth.py`.
- **Pressed state.** One shared style for every button and tappable row: `button:active` and `.pressed` give an amber border plus a 1 px inset line (no layout shift; an amber-filled `.on` one drops to the dim amber fill). `fx.js` sets `.pressed` on the tappable under the finger at pointerdown (a button, row, tile, tab, anything with `data-act` or `cursor:pointer`; bars and sliders excluded) and removes it on pointerup / pointercancel, because touch `:active` is unreliable in Chromium. Test: `tests/shell/test_shell_polish.py`.
- **Marquee.** Text that does not fit scrolls slowly (about 40 px/s, a pause at each end) instead of being cut with an ellipsis. One helper, `marquee(box, span?, off?)` in `fx.js`, drives a CSS transform animation (`.mq.go`, keyframes `mq`; no JS timers). Without a span it wraps the box's children while it runs and unwraps them when it stops. NOW: title, artist and album wander (`screens/now.js`, rechecked on every new track, when the album line reappears and when the power state changes). Lists (browse rows, queue, search results, tiles, settings rows): only the row with the encoder focus, or else the one touched last, wanders (`watchRows` in `fx.js`, one MutationObserver on `#view`); every other row keeps its ellipsis. Cost measured in `test_marquee_cost_every_row_vs_one`: even 20 rows scrolling at once costs almost no main-thread time (about 0.01 s per 3 s in one headless run, a single sample; the test only asserts a loose ceiling; transform animations run on the compositor), so the one-row rule is for calm, not load. Nothing wanders while dim or off (`body:not([data-power=on])`) or with `display.motion` reduced/off: the ellipsis stays. HIGH CONTRAST leaves it on.
- **Dim colours.** The `#dim` layer is black and only scales colours down, and very dark yellow-orange (`--b` #805500, 40 deg) then reads as olive green on the panel. In dim mode (`body[data-power=dim]`, also with HIGH CONTRAST) the tokens `--a --d --b --hair` are redefined towards red (24-31 deg; `--a` too, it is the border of big buttons, focus and pressed outlines, 35 deg read green on the panel) so the dimmed colours stay orange (checked in `test_shell_polish.py`).
- **Stacking**: `#screen` has `isolation:isolate` so its z-indexed children (tabs, volume overlay, sheets) stay under `#scan`, `#bright` and `#dim` (brightness and idle dim cover the tabs too).
- **Installer**: the WirePlumber 0.4 Lua config (`main.lua.d/51-amber.lua`) is installed on Bookworm only; on newer releases (WirePlumber 0.5 warns about the directory) the installer removes that exact file.

## DSP screen and apply strategy (milestone 4)

Every DSP control (bands, bass, treble, balance, bypass, preset, output mode, crossover/sub, VU) is an ordinary setting.
`after_setting` re-renders the CamillaDSP config (`camilla_gen.render`) and `apply_dsp` sends it with `set_config`
(pycamilladsp `config.set_active`, no file reload). Measured in `docs/spikes/outputs-spike.md` section 1: with an identical `devices:`
section CamillaDSP 3.0.1 rebuilds the pipeline in place (5-30 ms, logs "Rebuilding pipeline", devices stay open, state stays RUNNING,
faders survive); anything under `devices:` reopens the devices (about 1 s STARTING, about 0.1 s of silence).

`apply_dsp` has three paths, chosen by comparing the freshly rendered config with the **last config we sent** (`_applied`, never with
`config.active()`: that one is normalised and never `==`):

| situation | what happens |
|---|---|
| rendered config equals the last one sent (e.g. a preset name change, a setting with no audio effect, the same value twice) | skipped: nothing is sent, `dsp_stats.skipped` += 1 |
| only filters / mixers / pipeline changed (EQ, balance, bypass, crossover, sub, output mode, VU trim) | in place: one `set_config`, the levels are NOT touched (faders survive); only the VU compensation fader is re-set |
| anything under `devices:` changed (sample rate, device, chunksize, volume limit, rate adjust...) | restart path: main mute first (wait for the fader ramp), `set_config`, then `apply_levels` re-asserts gates, volume, VU compensation and unmutes last |

* **Coalescing.** `schedule_dsp` sends at most every `dsp_min_interval_s` (default 0.1 s = 10/s; leading edge immediately, the rest of a burst
  collapses into one trailing send that reads the latest settings, so the final value always goes out). The shell's band slider sends every
  90 ms while dragging and flushes the final value on pointer-up; encoder steps go out per detent and are coalesced by the backend.
* **Latency.** Every `set_config` is timed and logged at debug (`set_config inplace: 12.3 ms`, or `restart`); `dsp_stats` (sent, skipped,
  restarts, ducks, last_ms) is kept on the controller (not in the state snapshot; `GET /api/dsp-stats`).
* **Rejected configs** are reported once (notice `DSP CONFIG REJECTED`), the previous config keeps running.

### Clicks and what is done about them

CamillaDSP applies gain changes abruptly, and a pipeline rebuild creates the filters fresh: Biquad delay lines start at zero, a Gain filter
jumps. Sources of clicks and the choices made:

| change | click risk | choice |
|---|---|---|
| band gain / frequency drag, bass, treble | small: the changed biquads restart from zero state (a faint tick on loud low-frequency material) | accepted: ducking on every drag step would be worse than the tick; the 10/s limit bounds it |
| preamp (headroom) and balance (Gain filters) | a step of up to 0.1 dB (headroom) or 0.5 dB (balance) | accepted; Volume faders are the only ramped gain and Main + Aux1..3 are taken (Aux4 stays free for the outputs work) |
| bypass on/off, preset change, output mode change | the whole EQ appears or disappears at once | **duck**: while audio is playing the main fader is muted (its 150 ms ramp), the config is sent, then the mute is released after a short settle (ramp up). Only the *mute flag* is used, never the volume, so the user's volume is untouched and the restore follows the user's current mute/standby state; the levels lock serialises it with headphone switching. Skipped when nothing plays (`_audio_until`), when muted, or in standby. Costs about 0.3 s of reduced level per toggle |
| device-level change (output bits, chunksize...) | the devices restart anyway (about 1 s, 0.1 s silence) | muted first, levels re-asserted after, unmuting last. The bridges that read the loopback legs are stopped BEFORE the new config is sent (`BridgeManager.release_changed`): a loopback cable has one rate and format, so an old reader still holding the capture side makes the main's playback open fail (`snd_pcm_hw_params_set_rate: Invalid argument`) and CamillaDSP stays Inactive (it never retries). If it still stops with a PlaybackError (`CamillaClient.playback_error`) the config is sent once more with the bridges stopped |
| `audio.sample_rate` (apply level `install`) | none: stored, not applied | The rate is also templated into PipeWire's clock and the loopback PCMs by install.sh, so applying it to CamillaDSP alone half-applies it (2026-12-14: main stopped, five bridge restarts, one per tap). The backend keeps rendering for the installed rate (`Controller.chain_cfg`, read from `50-amber-loopback.conf` at start) and reports `state.audio.rate_pending = {requested, running}`; the shell shows an INSTALL NEEDED note with an APPLY button: after a confirm it sends `update.install` (UpdateService.install_current: amber-update.service with the marker `data/install-only`, which makes the unit skip `git pull`; no fetch or compare either) and shows RESTARTING until the new backend's state arrives; a failed unit clears the shield and the note shows the error. install.sh makes it so |

### Headroom and clipping

`camilla_gen.headroom_db` = the largest boost of the **combined** response of the 5 bands plus the bass and treble shelves over
20 Hz..20 kHz (400 log-spaced points, at the configured sample rate), rounded up to 0.1 dB; the preamp is `-headroom`. Cuts and balance
(attenuation only) need none. Bypass removes the EQ but keeps the preamp (level matched). Tests cover shelves alone, shelves plus bands
and the maximum settings (`tests/backend/test_dsp_apply.py`).

`state.dsp.clip = {count, last_at}`: samples CamillaDSP reports clipped (`status.clipped_samples`, polled with the other DSP status) summed since the
backend started or the last `dsp.clip_reset`; `last_at` is the epoch second of the poll that saw the last new ones (`null` = none). A
counter that goes backwards (CamillaDSP restarted) is taken as a fresh count. `state.dsp.clipped` (bool, 3 s hold) stays for the header
`CLIP` chip. `dsp.clip_reset` zeroes both ours and CamillaDSP's counter. The DSP screen shows `HEADROOM x dB · AUTO` (information: no border, no focus stop, the note line under the screen says it is lowered automatically so EQ boosts do not clip) and `CLIP: NONE` /
`CLIP: n · LAST 5S AGO` with a RESET CLIP button.

### Presets

A preset is `{bands, bass_db, treble_db}`: **balance and the `sub` block are not part of a preset** (balance is a room/seat setting, the
sub block belongs to the installation), and `dsp.bypass` is not either. Built-ins live in `config/defaults.json` (`dsp.presets`) and are
never copied to `settings.json`; saved presets are stored as `dsp.presets` overrides holding only the saved ones (deep merge adds them
after the built-ins, so the arrows go built-ins first). `state.dsp.user_presets` lists the saved names (the deletable ones).

* `dsp.preset_save {name}`: the name is trimmed, runs of spaces collapse, it is uppercased; allowed: 1-16 characters of `A-Z 0-9 space . + - _`
  (the glyphs the panel font has), starting with a letter or digit. A name equal (case-insensitively) to a built-in is refused ("is a
  built-in preset and cannot be overwritten"); replacing one of your own is fine; at most 20 saved presets. Saves the current bands, bass and
  treble and selects it.
* `dsp.preset_delete {name}`: only saved presets; built-ins are refused; unknown names are an error.
* Both stage `dsp.presets` and `dsp.preset` on a copy of the overrides, validate both (`check: presets` in the schema), then swap the copy in:
  all or nothing, one debounced persist. `dsp.presets` stays `ui: false` (`settings.set` cannot write it).

### DSP screen

Top: a strip of preset chips (every preset visible and one tap away, the active one filled, `CUSTOM*` filled while the bands were edited by
hand; the encoder treats the strip as one control and steps through the presets), then a secondary row: the `[X] EQ ON` toggle (bypass) on the left,
SAVE AS and DELETE on the right; below, the five bands (64 px wide bars, the value above each) and bass, treble, balance, headroom/clip with RESET
and CROSSOVER / SUB (56 px rows). Focus order for the encoder is that order (preset strip, EQ ON, SAVE AS, DELETE, bands 1-5, bass, treble,
balance, RESET, crossover). Every control is drawn from the live state and settings, so another client's change shows at once (a drag in progress defers
the redraw until pointer-up). With bypass on the bands and shelves are dimmed ("BYPASS: EQ AND SHELVES OFF"; balance still applies); in stereo
mode CROSSOVER / SUB is dimmed with `N/A: STEREO`; DELETE is dimmed for built-ins and `custom` (tapping says why).
SAVE AS opens a sheet at the top of the screen (so the on-screen keyboard never covers it) with a name field, filled with the next free
`CUSTOM n` and selected; the keyboard comes up with the focus exactly as in search. Enter or SAVE sends `dsp.preset_save`; errors stay in the sheet.
DELETE asks first (CANCEL / DELETE sheet). While a sheet is open the screen underneath is not redrawn; leaving the tab closes it.

### Measurement cases (`tools/measure/run_cases.py`)

`cases.json` lists the cases (flat reference, each band +-6 dB, bass/treble/balance +-6 dB, bypass level match, each built-in preset,
sub_mono / sub_stereo on the sub pair); the runner sets them through the backend WebSocket, plays one low-level sweep sequence through the
main chain, records the USB CODEC (`arecord -D hw:CARD=CODEC,DEV=0 -f S16_LE -r 48000 -c 2`), and compares the case (minus the flat
reference, which cancels the analog path) with `camilla_gen.response_db`, the response computed from the same biquad coefficients
`render()` emits. See `tools/measure/README.md` section 5. `--dry-run` prints the plan without touching anything.

## Room correction (SYS > ROOM CORRECTION, milestone 5)

One-button wizard (while a run is in progress the header has no BACK: the action row's CANCEL, or DISCARD / DONE later, is the one exit; CANCEL asks first once there are measurements; the encoder long-press asks too): SETUP (mic, optional calibration file, level meter, a time estimate) -> MEASURE (a 6 s log sweep per channel at 3-5 mic positions, "move mic"
prompts) -> DESIGN -> RESULT (graph measured / corrected / target, APPLY, A/B BYPASS, DISCARD, REDO; with no bands and no preamp it says NOTHING TO CORRECT and offers neither APPLY nor A/B) -> APPLIED (A/B, UNDO, DONE).

* **Method.** Farina exponential sweep 20 Hz-20 kHz, deconvolved with the inverse filter; the impulse response is cropped, its magnitude
  smoothed (1/6 octave, power average) and calibrated with the UMIK file (subtracted in dB). The positions are averaged as **magnitudes**
  (power average, each normalised to its own 200 Hz-4 kHz level; impulse responses are never averaged). A position that deviates more than
  5 dB rms (over the corrected range, against the other positions) is flagged with a REDO offer. L and R are both measured; one filter set
  is fitted to their average (the generator applies the same `rc_mains_*` filters to both mains channels).
  The fit is a greedy parametric EQ (peaking biquads, RBJ, same coefficients as CamillaDSP) plus a least-squares gain refinement; PEQ only,
  no FIR. Target curves: `flat`, `warm` (+2 dB below 100 Hz), `harman` (+4 dB below 80 Hz).
* **Guard rails** (`rcmath.guard_issues`, run after the fit and again before saving): correction only between `room_correction.min_hz`
  (25) and `max_hz` (300); boost <= `max_boost_db` (3, never above 6); cut <= 12 dB; at most 10 bands, Q 0.5-10; a narrow dip is a null and is
  never boosted; the whole chain never amplifies (a preamp `Gain` cut makes the peak <= 0 dB). The result carries `level_match_db` (mean gain
  over 200 Hz-4 kHz); the A/B bypass is **level matched** with that offset (one `Gain` filter in the correction slot), and the result caption shows it.
  `room_correction.positions` is 3-5 (the outlier logic needs 3).
* **Code.** `src/amber/rcmath.py` (numpy only, pure: sweep, deconvolution, smoothing, cal-file parser, averaging, targets, fit, guards;
  `tools/measure/gen.py` imports its `sweep` / `inverse_filter`, so generator and analysis cannot disagree). `backend/roomcorr.py`:
  `RoomCorrection` (state machine, injectable `Audio` and `Host`), `AlsaAudio` (capture `arecord -D plughw:CARD=<id>,DEV=0 -f S32_LE -c 2 -t raw`
  read by byte count; playback `pw-play --target amber_loopback`, as `tools/measure/run_cases.py`), `FakeAudio` + `synthetic_room()` (tests and
  `--mock-hw`, the wizard runs end to end without hardware). The capture device is the setting `room_correction.mic_device` (ALSA card id, empty =
  a UMIK, else the first capture card, never the Loopback / HDMI cards); the channel with the most energy is used, so a swapped or mono input works.
  numpy is in `deps/requirements.txt`; without it `roomcorr.available` is false and the commands say so.
* **Rendering, nothing persisted until APPLY.** The Controller renders from memory while the wizard runs: `_rc_flat` (measuring: `dsp.bypass`
  on, correction off) and `_rc_override` (`{"room": filters}` preview, `{"off": true}` A/B bypass) change the config passed to
  `camilla_gen.render(..., room=)`; the settings and `data/room-correction/` are untouched, so a crash leaves the old state. Changes go through
  the normal in-place `apply_dsp` (with the duck on topology changes). APPLY writes the undo slot `<mode>.prev.json` (`{prev, prev_enabled}`, `prev_enabled` being the effective value before APPLY; UNDO sets it back, so a first-ever APPLY leaves no `enabled` override in settings.json after UNDO; survives a backend restart) and then `data/room-correction/<mode>.json` (`{"mains": [...], "sub": [],
  "meta": {...}}`, the file camilla_gen already reads) and sets `room_correction.enabled`. One correction per output mode; `state.roomcorr.active`
  describes the current mode, and a mode without a file says "NONE FOR THIS OUTPUT MODE" (`active.others` lists the modes that have one; the shell
  then shows RE-MEASURE, also in the SYS menu). A profile measured in another mode is never applied.
* **Bass management.** The sweep plays through the full chain of the current output mode, so each channel's measurement includes the sub's share
  below the crossover. camilla_gen therefore puts the correction (`rc_mains_*`) **before the crossover on every speaker path**: ahead of `mains_hp`
  on the mains and ahead of `sub_lp` on the sub (the same filters, so mains and sub are corrected together), never on the headphone or VU
  channels. The optional `sub` list of the file is still applied after the sub delay; the wizard leaves it empty.
* **Calibration file.** `rc.cal_open` opens a 2-minute window; the phone loads the LAN URL below (the panel shows it and a countdown),
  uploads one text file. Validated by `rcmath.parse_cal` (header `Sens Factor / AGain / SERNO` optional, two numeric columns, increasing,
  covering 20 Hz-20 kHz, within +-30 dB); a rejected file is never saved. The user picks 0 or 90 degrees (default from the file name); a serial that
  differs from the connected mic's USB serial (sysfs, best effort) needs `confirm`. Saved unchanged as `umik1-<serial>-<0|90>deg.txt`, name in
  `room_correction.cal_file`. Without a calibration file the wizard still runs (loopback tests) and marks the result UNCALIBRATED.
* **State** `roomcorr`: `{available, step: idle|setup|measure|move|design|result|applied, position, positions, next_position, done[], channel, progress,
  phase, error, warnings[], outliers[], preview: on|off, mic{device,name,present,level,peak_db,rms_db,error,devices[],selected},
  checks{mic,audio_stopped,cal,blocker,can_start}, cal{active,files[],window{open,remaining_s},pending,error}, active{mode,has,enabled,bands,created,
  limit_hz,target,positions,preamp_db,uncalibrated}, can_undo, result{freqs,measured,corrected,target,bands,preamp_db,issues,level_match_db,limit_hz,...}}`
  (`result` only after DESIGN; curves on a 1/12-octave grid, 0.1 dB).
* **Shell.** `screens/roomcorr.js` (routes `room`, `room:cal`, `room:cancel`). BACK or the encoder long-press during a run asks "CANCEL ROOM
  CORRECTION?" first (`onLong` hook in `main.js`). Settings rows: target, positions, max boost, highest / lowest corrected frequency, sweep level.
* **Not done / open.** Per-channel (L/R) filter sets, correcting the sub, FIR, saving the result as a preset / editable DSP bands (the mockup's
  "saved as a preset"), pink-noise moving-mic mode. The measurement uses the current volume: the sweep level is `room_correction.sweep_db` dBFS.

## Safety and robustness notes

- **Start muted:** `camilladsp.service` starts with `--mute -g=<audio.startup_volume_db, at most -20> --mute1 --mute2`
  whatever the statefile remembers (the installer fills in the gain and re-renders the unit when the setting
  changes). The backend asserts gates, volume and VU compensation after every (re)connect and unmutes last.
- **Headphone limits:** schema maxima: `audio.startup_volume_db` and `headphones.start_db` <= -20 dB,
  `headphones.volume_cap_db` <= -10 dB (also enforced in `VolumeModel` for older settings.json files). With
  headphones in, one `volume.set`/`volume.step` raises the level by at most 6 dB; larger jumps clamp.
- **Settings writes are debounced:** `settings.set` changes the in-memory settings and CamillaDSP at once
  (config reloads coalesce to <= 5/s); `settings.json` (with a `.bak` of the last good write, used if the main file
  is corrupt) and `data/generated/*.yml` are written ~1 s after the last change, off the event loop, and on
  shutdown/poweroff. The backend owns `settings.json` while it runs; the installer restarts it after changes.
- **WebSocket Origin:** `/ws` refuses an `Origin` header other than `http://127.0.0.1:<port>` / `http://localhost:<port>`
  (no header is fine: local tools). The backend binds to 127.0.0.1 by default.
- **LAN upload listener.** The main app stays on 127.0.0.1:8080. `rc.cal_open` starts a second `aiohttp` app (`AppRunner` + `TCPSite` on 0.0.0.0,
  port `room_correction.upload_port`, default 8081, config-only) whose only route is `/cal` (no `/ws`, no `/api`, no shell, 404 for everything
  else, same 200 KB limit). It is stopped when the window closes: an ACCEPTED upload, `rc.cal_close`, the 2-minute timeout, or `stop()`. A rejected file (not numbers, too large) leaves window and listener open with the same timeout and puts the reason in `cal.error`, so the phone can retry. The capture devices are scanned at backend start and again by the shell (`rc.devices`) when the screen opens and every 10 s while it sits at the idle page.
  The URL the panel shows is `state.roomcorr.cal.lan`: `http://<LAN IPv4>:<port>/cal` (the Ethernet address first, else Wi-Fi, from
  `state.network`; link-local and disconnected interfaces are skipped) plus `http://<hostname>.local:<port>/cal` when the avahi socket exists.
  There is no token: any host on the LAN can upload during the 2-minute window (one file, parsed as numbers only, never executed). Without a LAN address `rc.cal_open` refuses with NO NETWORK ADDRESS and the panel says so. A busy port gives PORT IN USE.
- **Mic level in SETUP** (`level_of`): `high` above -3 dBFS peak, `none` below -105 dBFS rms, else `ok`: no quiet verdict (an uncabled input and
  a working mic in a quiet room both read about -70 dBFS). SETUP shows LEVEL as PEAK plus the number in dB and never blocks START; the verdict
  comes from the sweep's SNR (`low`, TOO QUIET).


## Spotify Web API and browse (milestone S2)

- **Module** `backend/spotify_api.py` (`SpotifyWeb`): PKCE (S256) sign-in, token refresh and a small read-only aiohttp client.
  No client secret. `data/secrets/spotify.env` holds `SPOTIFY_CLIENT_ID` and `SPOTIFY_REDIRECT_URI`
  (`http://127.0.0.1:8080/spotify/callback`, registered in the developer app). Scopes: user-library-read, playlist-read-private,
  playlist-read-collaborative, user-read-recently-played, user-follow-read, user-read-playback-state.
- **Sign-in**: SRC > SPOTIFY > EDIT > SIGN IN (or `spotify.login`) closes any stale window and opens a Chromium `--app` window for
  `http://127.0.0.1:8080/spotify/login` (`apps.spotify_login`, app_id `chrome-127.0.0.1__spotify_login-*`; `apps.shell.app_id`
  was tightened to `^chrome-127\.0\.0\.1__-` so the two are never confused). `/spotify/login` makes verifier + state (memory only,
  10 min, one-shot) and 302s to accounts.spotify.com; `/spotify/callback` validates state, exchanges the code, stores tokens,
  shows "Signed in — returning…" and the backend closes that window and focuses the shell.
- **Tokens**: `data/secrets/spotify-token.json` (mode 600, atomic write): access_token, refresh_token, expires_at, scope (plus the
  display name). Refreshed 60 s before expiry and once on a 401; a rejected refresh token signs out. Tokens, codes and the verifier
  are never logged.
- **Limits (Development Mode, Feb 2026 rules)**: search limit max 10 (paged by offset), `/playlists/{id}/items` (not `/tracks`);
  removed: browse/new-releases/categories, artist top-tracks, multi-get albums/artists, users/{id}/playlists. 429 responses wait for
  `Retry-After` (capped at 30 s, 3 retries). TTL cache: 60 s for library lists, recent and search, 10 min for albums, playlists, artists.
  `/me/albums` and `/me/following` may answer 403/404: they return empty lists, are noted in `status()["unavailable"]` and in every
  browse Page's `unavailable`, so the UI can hide those sections. `python -m amber.backend.spotify_api --probe` prints each endpoint's status.
- **Browse layer** `backend/browse.py`: provider interface `browse(path, offset)` / `search(q, types, offset)` returning Pages of
  Items (`id, uri, type, name, subtitle, image, duration_ms, browsable, playable`). Paths are namespaced (`spotify:home`,
  `spotify:playlist:<id>`, `spotify:album:<id>`, `spotify:artist:<id>`, `spotify:saved_tracks|saved_albums|artists|recent|playlists`,
  `spotify:search?q=&types=`). `SpotifyProvider` is built on `SpotifyWeb`; `NasProvider` (`nas_browse.py`) serves the `nas:*` paths, see "NAS design".


## Browse UI and queues (milestone S3)

- **One browser, one queue per source.** The shell's BROWSE screen (route `browse`, under the SRC tab) and its search are the same
  for every source; what differs is the queue. Spotify's queue is Spotify's own Connect queue (Soloist, shared with phones); NAS
  uses the MPD queue. There is no mixed queue. The action sheet only offers what the source supports (`CAPS` in
  `shell/js/screens/browse.js`): Spotify has PLAY NOW, PLAY NEXT, ADD TO QUEUE, PLAY FROM HERE (tracks inside an album/playlist) and,
  for albums/playlists/artists, SHUFFLE. Remove and reorder do not exist for Spotify (no API) and are hidden; NAS sets `edit: true`.
- **SRC screen (F18, F29).** A header line (64 px: a SEARCH button, with the F28 strip beside it inside `.shead`) above five 72 px rows (6 px gaps) fits the view without scrolling. The SEARCH button (opens a fresh search on the active source if it can search, else the first ready of SPOTIFY, NAS, YOUTUBE; `browse.openSearch`) sits above the rows. Every row carries a one-word live status (`sourceStatus` in `screens/src.js`): PLAYING, READY, NOT CONNECTED, NOT SET UP, UNAVAILABLE (not OFFLINE: the Swedish OFFLINE means no network, while these are missing engines or tools; the Spotify hint line under the name reads SPOTIFY ENGINE NOT RUNNING). The button at the row's right edge is SETTINGS (150x64, was EDIT; it opens the same sub-screens). Opening SPOTIFY, NAS or YOUTUBE only browses: the source switches when playback starts (`browse.play` selects it in the backend); BLUETOOTH still selects on tap. Search: recent queries are chips (`.schips .schip`), an empty result is a `.nores` block (what was searched and a hint), and an unconfigured source's toggle is dashed at the dim text colour.
- **Shell.** `SRC > SPOTIFY` opens `spotify:home` (it no longer selects the source); the NAS row is greyed ("NAS NOT CONFIGURED") until a server is configured and a tap on it opens the ADD NAS wizard directly; once a server exists it opens the NAS browser (`nas:home`).
  SRC rows (72 px with 6 px gaps, so a header line and all five fit the 470 px view; the list is a `.scroll` container for more): a `.srow` container (carries the row border, amber when active) holds the source button and, for NAS, SPOTIFY and BLUETOOTH, a 96x64 EDIT
  button at the right edge (every source has one, YOUTUBE's holds the mode and resolution). EDIT opens `ctx.go('src', id)`: SRC / SPOTIFY SETTINGS, SRC / BLUETOOTH SETTINGS or SRC / NAS SETTINGS
  (the server list and the ADD NAS flow, `screens/nas.js`); BACK, Backspace and encoder long-press return to the SRC list. Encoder focus order: row, its EDIT, next row. SYS has six rows
  (no SPOTIFY / BLUETOOTH). Header: BACK
  (64 px high), breadcrumb (`SPOTIFY › PLAYLISTS › CHILL`), SEARCH. Rows are 72 px: 56 px dithered cover (lazy, `IntersectionObserver`,
  `ditherCover` in `dither.js`), name, dim subtitle, chevron (browsable) or duration (track). Home shows 5 rows per section and a
  SEE ALL row; infinite scroll requests `next_offset` near the end. Album/playlist/artist pages start with a detail header (cover,
  PLAY, SHUFFLE). Tap a browsable row = drill in; tap a track = action sheet; long-press (500 ms) any playable row = action sheet. Every playable row also has a visible 64x64 `+` button (`.plus`) that opens the same sheet; the duration is shown under the title ("subtitle · m:ss"). A list that is loading shows a `LOADING...` line with a spinner glyph (`.ldg`). Browse, queue, Bluetooth and every SRC / SYS / DSP sub-screen share one header, `subhead(ctx, items, crumbs, back, ...right)` in `screens/subhead.js` (re-exported by `screens/dsp.js`; `.bhead.subhead`: 76 px bar, 124x64 BACK, crumb centred on it). The crumb is `<TAB> > PAGE > SUB`: the tab label (as the tab bar shows it, added by `subhead`) then the page names passed by the screen, one ` > ` separator, the last crumb bright, and on overflow the left end is cut (`setCrumb`); user-command errors go through `ctx.fail`.
  Encoder (via `input.grab`): rotate = highlight (auto-scroll), push = open / open the sheet, long-press = close the sheet, else back one
  level, from the root home. Search: field (on-screen keyboard on focus), 400 ms debounce, SPOTIFY | NAS toggle (NAS greyed until a server is configured), groups
  TRACKS/ALBUMS/ARTISTS/PLAYLISTS (10 each) with MORE per group (`types:[t]`, offset paging), recent queries when the field is empty.
  States: not signed in = SIGN IN TO SPOTIFY (`spotify.login`; the page loads by itself once `state.spotify.signed_in` flips), error =
  retry row, empty or unavailable sections are hidden. The home Page also carries per-section `path` and a LIBRARY section
  (LIKED SONGS, FOLLOWED ARTISTS unless that endpoint is unavailable).
  **Playlists as tiles, favourites only.** The library's PLAYLISTS (`spotify:playlists`, also the YOUR PLAYLISTS section of the home page)
  lists only the favourite playlists, from `backend/favourites.py`: `data/spotify-favourites.json`, `{last, accounts: {<account id>: [{uri,
  id, name, subtitle, image}]}}` (account id from `/me`, the last known one when offline; name and cover url are cached, so the grid needs
  no Web API call and the picker refreshes them). The page carries `view: "tiles"` and `add_path`; the shell draws a grid of 4 columns
  (`.tgrid`, cover from the existing `cover()` helper, name under it cut to two lines) with an ADD tile first. Encoder: rotate walks the
  tiles in reading order (the ADD tile is item 0), push opens. A long press opens the action sheet (PLAY NOW, SHUFFLE, PLAY NEXT, ADD TO
  QUEUE, REMOVE FROM FAVOURITES). The ADD tile opens the picker `spotify:playlists_all` (every playlist, paged, `picker: true`, each item
  has `favourite`): a row toggles its check box through `browse.favourite` (touch and encoder alike). A playlist page header also carries
  `favourite`, shown as a FAVOURITE: ON/OFF button next to PLAY and SHUFFLE. No favourites yet: just the ADD tile and a one-line hint (the
  home section shows an ADD FAVOURITE PLAYLISTS row). REVERSE and the scroll bar work as for any page list. NAS/MPD playlists and search
  results keep plain rows (only the Spotify library uses tiles). Without a store (`SpotifyProvider(web)`) PLAYLISTS lists everything as
  before. Tests: `tests/backend/test_favourites.py`, `tests/shell/test_shell_tiles.py` (`AMBER_TILE_SHOTS=<dir>` saves screenshots; mock
  `?favs=none` starts empty, favourites persist in the mock's localStorage).
  Long lists (`shell/js/scrollbar.js`, attached by `main.js render()` to every `.scroll` container): a 28 px touch strip with a thumb
  (>= 56 px, sized to the visible fraction) that is dragged with pointer events, a track tap centres the thumb on the finger, it is hidden
  while the list does not overflow, follows lazy loading (ResizeObserver / MutationObserver) and shows the first letter of the top row
  while dragging. REVERSE (browse header, page lists without sections, not the play queue) flips the order in the shell; no backend
  argument: pages cannot be read from the end, so the remaining pages are loaded first (cap 1000 rows, then a top-bar note and no reversal).
  The choice is remembered per list kind (`spotify:playlist`, `nas:dir`, ...) in `localStorage['amber.reverse']`. PLAY FROM HERE on a
  reversed list still plays the context in its original order.
- **Spotify actions (backend `controller._browse_play`).** Soloist command names/arguments used: `play {uri}`, `add_to_queue {uri}`,
  `set_shuffle {shuffle: bool}`, `skip_next`. The last two argument names are unverified against Soloist (see the constants in the
  code and check on the Pi). "Play next" is `add_to_queue`, because Spotify's queue always plays before the rest of the context.
  Album/playlist queueing adds each track (one command each), capped at `QUEUE_CAP` = 50; the reply says `capped` and the shell tells the user.
- **Multi-track queueing (`backend/queue_feed.py`, `QueueFeeder`).** Neither Spotify's queue endpoint nor Soloist has a batch add (one uri
  per call), so 50 tracks can outlast the panel's 8 s request timeout. `browse.play` (`next`/`queue`) therefore resolves the track list
  (reads only), replies at once with `{added, capped}` and hands the uris to the feeder, which adds them in order in a background task:
  one call every `PACE_S` = 0.25 s; a 429 (after the API client's own Retry-After retries; `SpotifyApiError.retry_after`) waits the
  Retry-After and retries the same track up to 3 times, doubling the pace up to 2 s, without falling back to Soloist; after that the
  rest is dropped. Progress goes out as `notice` events: `QUEUED 10 OF 50` every 10 tracks, then `ADDED 50 TRACKS TO QUEUE`, or
  `QUEUED 12 OF 50 - SPOTIFY RATE LIMIT` / `... - SPOTIFY NOT CONNECTED` / `... - SPOTIFY REFUSED` on a partial failure. A single track is
  still added before the reply (errors and `needs_reauth` in the reply). A different add while one runs is appended behind it (order kept);
  the same uri again while running, or within 2 s after, is a repeated tap: the reply carries `duplicate: true` and nothing is added.
  `_play_uri` (play now, from here, queue jump) cancels what is still pending (notice `QUEUE: n OF m ADDED, REST CANCELLED`); Spotify
  has no other queue edit. The shell shows `ADDING n TRACKS TO QUEUE` from the reply, the notices follow. NAS (MPD, local socket) and
  YouTube (mpv) queue adds are fast local commands and stay synchronous.
- **Play here (taking over from another Connect device).** Soloist commands (`play`, `skip_next`, ...) only act on Soloist's own session,
  and a Web API `PUT /me/player/play?device_id=` does not make an idle device the active one, so with the phone as the active player
  Amber used to do nothing. `SpotifyWeb.ensure_active(device, play)` is the "ensure Amber is the active device" step: one
  `GET /me/player` (204 = nothing active); if another device is active (`device.id` is not Amber's id; with a 204 nothing is active, a transfer would 500 and the play call with `device_id` starts Amber anyway) it sends `PUT /me/player {device_ids:[id], play}` and polls
  the same GET (6 x 0.5 s, so at most 3 s) until Amber shows as active. Already active: no further call. `SpotifyWeb.play()` calls it first
  (browse PLAY NOW / PLAY FROM HERE / queue jump), then shuffle + play + shuffle re-apply as before. This is the ONE way to take over
  from another device; the transport buttons no longer do it (see "Another device is the active player").
  Errors are those of the other player calls (NeedsReauth, NotSignedIn, a 404 refreshes the device list once). Volume: the transfer makes
  Soloist report the account's stored volume, so `SpotifyWeb.on_transfer` opens Soloist's volume quiet window before and after the
  transfer (`SoloistClient.quiet()`) and the controller sets Soloist back to 100. (`activate` in `QUIET_COMMANDS` is never sent; it is
  not a Soloist command we use.)
- **Another device is the active player (Amber is no remote).** Soloist is a Connect client that mirrors the whole account: while a
  phone plays, its `playback_state`/`playback_changed` still arrive with `status: playing` but `is_active: false` (also on `auth_state`,
  with `device_name`). Amber used to show that as its own NOW and kept the screen awake. `SoloistClient.active` is the last `is_active`
  seen (None = unknown/older Soloist, counts as "here"); `SoloistClient.device_name` is the registered name (preferred over
  `spotify.device_name` when looking up Amber's Web API device id, so renames cannot break it). A flag flip re-emits the state.
  `Controller._spotify_here()` gates: `_on_spotify` (elsewhere: a Spotify NOW is blanked at once, no source switch, no `_update_playing`
  wake or keep-awake; a transfer to Amber shows the already-mirrored track on the flip, a transfer away blanks it at once),
  `_select_source` (starts blank), `transport.*` and the legacy `spotify.play` (blocked only while ANOTHER device is active: Soloist not active, then one `GET /me/player`
  at command time via `SpotifyWeb.active_player()`; nothing active (204), Amber itself, or no/failed Web API answer let the Soloist command through, so an idle
  Amber still resumes; a blocked command raises the `notice` event "SPOTIFY IS PLAYING ON <DEVICE>", shown by the shell in the top bar `#note`, not a toast),
  `transport.seek` (error), `browse.play` queue/next
  (error "PLAYING ON ANOTHER DEVICE"), the phone-slider volume forward, and the Spotify queue view (empty, note "PLAYING ON ANOTHER
  DEVICE"). The NOW screen then shows its usual "nothing loaded" hint. The Web API is not polled for state, so there is no polling to
  reduce: `/me/player` is only read by `ensure_active` during a browse play.
- **PLAY FROM HERE (Spotify).** Soloist `play` takes only a uri, so: `set_shuffle false`, `play` the context, wait for its first track,
  then `skip_next` until `now.uri` equals the wanted track (at most `index + 5` skips when the position is known, never more than
  `FROM_HERE_MAX_SKIPS` = 50; ~0.15 s settle between skips; runs in the background, the reply is immediate). Limits: tracks further in
  than 50, or lists that are not an album/playlist (liked songs, search results), are played alone (`mode: alone`); a playlist with
  duplicates stops at the first occurrence; if a skip never changes the track the attempt gives up with the error `STREAM STALLED`.
- **Mock mode** (`?mock=1`, add `&signed=0` for the signed-out state) fakes the whole library (`mock.js`: home, a 60-track playlist,
  albums, artists, liked songs, search) and records calls in `window.amberMock.dev` for tests (`tests/shell/test_shell_browse.py`).

## Queue screen (milestone S4)

- **Provider interface** (`backend/queue.py`): one provider per source, `QueueHub.get(source)` and `.act(source, action, args)`.
  `Queue = {source, current: Item|None, previous: [Item], upcoming: [Item], capabilities: {remove, move, clear, jump, add}, context?: {uri, name}, note?}`;
  `Item` = the browse Item (`id, uri, type "track", name, subtitle, image, duration_ms, browsable, playable`) plus `origin: "queue"|"context"|"autoplay"`,
  `index` (0-based in `upcoming`; `previous` is -n..-1 in chronological order, the current item has `null`) and `jumpable` (JUMP HERE works for this item).
  Sources without a queue (Bluetooth) answer an empty queue, no capabilities and `note: "NO QUEUE FOR THIS SOURCE"`.
- **Commands**: `queue.get/jump/remove/move/clear` (table above). The controller turns `QueueError` into a reply error and pushes the new queue.
- **Broadcast**: `{"type":"queue","data":Queue}` goes to all clients when a provider reports a change, when the current Spotify track changes, and when the
  source is selected (coalesced to 0.15 s). It is separate from the state snapshot. The shell keeps `store.queues[source]`.
- **Spotify provider**: Soloist is the live source. `SoloistClient` keeps the last `queue_changed` entries (`{uid, source, item}`, item decoded with `parse_item`)
  and asks `get_queue {limit: 0}` on connect, and (debounced 0.3 s) after every `track_changed` and `context_changed`; a `queue_changed` that carries 10 entries on
  a side is treated as a capped broadcast (Soloist caps broadcasts at 10) and triggers a full request. Soloist's queue is the one truth: Amber keeps
  no queue of its own and does not read the Web API queue; it re-requests Soloist's after every add. `origin` comes from the entry's
  `source` string: contains "queue"/"user" = `queue`, "autoplay"/"radio"/"recommend" = `autoplay`, otherwise `context` (the fixture only shows `context`;
  verify the other values on the Pi). The group title is `NEXT FROM <context name>` (name from `context_changed`/`playback_state`).
  Capabilities `{jump: true, add: true}`; remove/move/clear raise "not supported for Spotify". **Jump** = `index + 1` Soloist `skip_next` commands (0.15 s apart), for user-queued and context entries alike: Soloist has no
  jump-to-entry command (probed on the Pi 2026-12-14: skip_to, jump, ... are "unknown command"). The main output is ducked (`_duck`) during the skips and
  restored when the target track plays (max 3 s), following the user's mute/standby. A failure part way says so (the queue has moved). Adding stays `browse.play` (`next`/`queue`).
- **NAS provider** (`NasQueue`, `nas_queue.py`): MPD's queue. `current` = `status.song`, `previous` = the last 10 songs before it, `upcoming` = the rest (cap 500,
  origin `queue`, every row jumpable); jump = `playid`, remove = `deleteid`, move = `moveid` (indexes in `upcoming` + the current position), clear = `delete cur+1:END`
  (`clear` when nothing plays). The payload also carries `modes: {random, repeat: off|all|one}` and the queue screen shows SHUFFLE / REPEAT buttons when it is present.
  The controller broadcasts the NAS queue when MPD's playlist version, current song or play modes change while the source is `nas` (`MpdService.queue_sig`,
  also for changes made from another MPD client).
- **NOW screen** (`shell/js/screens/now.js`): hero text for 2-3 m (title 72 px, the only line that scrolls; artist 44, album 30, volume 40, all ellipsized) and a 32 px
  progress bar at the bottom of the info column. Volume - / + step at once and repeat while held (280 ms, down to 70 ms, 2 steps after 1.5 s, one command in flight);
  the volume value is a bar: tap or drag sets `volume.set` (last value wins). Tap or drag on the progress bar sends `transport.seek` on release, only for Spotify,
  YouTube and NAS with a duration (Bluetooth and USB: read-only bar; the backend refuses them). The YouTube/USB error takes the album's place. Shuffle/repeat state
  (from the queue payload `modes`, NAS only) shows after the source label. Empty NOW (no title): bar and transport hidden, CHOOSE A SOURCE goes to SRC, volume and MUTE stay.
  Command errors go through `ctx.fail`. The visible buttons are the focus items (encoder).
- **Shell** (`shell/js/screens/queue.js`, route `que`): a sub-screen of NOW (S5; it was a fifth tab in S4). NOW's bottom control band (anchored to the bottom edge)
  holds prev / play / next, QUEUE (SHOW VIDEO beside it while a YouTube video is hidden), MUTE (`volume.mute`) and volume - / bar / + (all >= 64 x 64); the queue opens from there (`ctx.openQueue()`), (the browser's PLAYING NEXT / ADDED TO QUEUE only show a top-bar note), with the NOW tab lit either way. The tab bar is back to four 128 px tabs (NOW SRC DSP SYS). Layout: a 72 px row (64 px BACK,
  source label `SPOTIFY QUEUE · SHARED WITH YOUR PHONE`, CLEAR when supported), the current track strip (88 px: 64 px cover, NOW tag, title, artist), then the
  browse's 72 px rows with 36 px group headers; a Spotify account banner (with SIGN IN) tops the list when the account needs attention.
  Tap = action sheet built from `capabilities` and `jumpable` (JUMP HERE; MOVE UP/DOWN, REMOVE for editable queues; a CLEAR confirmation sheet when
  `clear`); a row without actions shows a hint note. Empty: `QUEUE IS EMPTY — BROWSE TO ADD MUSIC` and a BROWSE button (Spotify browser, or SRC for NAS). Encoder:
  rotate = highlight, push = action sheet, long-press = close the sheet, else back to where the queue was opened from (NOW, or the browser frame).
  **No toasts.** Actions whose result is visible give no extra feedback (DSP preset, source select, queue jump/remove/clear, PLAYING, favourite marker). In the browse action sheet, PLAY NEXT / ADD TO QUEUE invert the pressed button to `ADDED` / `ADDING <n>` / `ALREADY ADDING` (`.sbtn.done`, 700 ms) before the sheet closes (`runAction` in screens/browse.js). Errors stay `ctx.fail`'s `ERR` note in the top bar. Volume feedback needs no extra readout: NOW's volume bar is a permanent 44 px value, and on every other screen the top-bar `#st-vol` chip shows `VOL <dB>` / `MUTE` for 1.5 s after each change. `ctx.note(text)` puts a short global message in the top bar's status area (`#note`, 3.5 s, replaces the status items meanwhile); the backend's
  `notice` event does the same (device connected/disconnected, DSP config rejected, phone has no player...). Errors of one screen go inline in its layout (NOW:
  `STREAM STALLED` / a refused command in `.errline` under the title; the text-edit sheet's message line). Pure confirmations (SAVED, ADDED, REMOVED...) are gone: the
  changed screen is the confirmation. **Top bar** (`#status`, right of the tabs): `NAV` / `VOL` (knob mode, see Chrome above; no link is the `#nolink` banner),
  `CLIP`, `DSP OFFLINE`, `MUTE`, a Soloist chip (`ENGINE 9D` / `ENGINE EXPIRED` / `ENGINE CHECK FAILED`, while the condition holds), then network (`WIFI 72%`, `ETH`, `OFFLINE`
  from `state.network`), `BT <DEVICE>` (the connected Bluetooth device; ellipsis when long) and `[>]` / `[||]` (play state of `now`, hidden without a source). The output
  label and the volume dB are no longer in the bar; volume shows in the overlay (encoder / `volume` event) and on NOW. Queue payloads carry `rev` (taken when the backend started computing them); `store.setQueue`
  ignores a payload older than the one it has, so a slow `queue.get` reply cannot overwrite a newer broadcast. While Soloist's queue is older than the playing
  track, its first entry (the track that just started) is hidden.
- **Mock mode**: `?mock=1&source=spotify` has a fake queue with all three groups (`&queue=empty`: empty), `queue.jump` works in the mock,
  `browse.play` next/queue appends to it; calls are recorded in `window.amberMock.dev.queueCalls`. Tests: `tests/backend/test_queue.py`, `tests/shell/test_shell_queue.py`
  (`AMBER_S4_SHOTS=<dir>` keeps 960x544 screenshots).

## Updates (SYS > UPDATE)

`src/amber/backend/updates.py` (`UpdateService`, `MockUpdates` under `--mock-hw`; `ctrl.updates`, its task started by `Controller.start`).
State `update` = `{status, current, current_date, available, behind, last_checked, error, changelog}` (`changelog`: up to 5 commit subjects of `HEAD..@{u}` while `behind` > 0, shown as one `NEW: ...` line on the screen); `status` is `idle` (never checked) `| checking | up_to_date |
available | applying | failed`. `current` is the short sha of HEAD (`current_date` its commit date), `available` the short sha of the upstream when `behind` > 0,
`last_checked` epoch s of the last successful check, `error` the reason of a `failed` (offline, no upstream, unit failure with the hint `journalctl -u amber-update.service`).
- **Start**: `run()` does `resume()` and then `startup()`: `current` / `current_date` are read from git, and one check runs when the last check is unknown or older than a day (always the case after a backend start). It is quiet: offline or no upstream leaves `status` `idle` with no error (retried every 5 min by the auto loop until it succeeds), so the screen shows the version without a CHECK. A running or failed unit is never overridden.
- **Check**: `git fetch` (60 s timeout), then `rev-list --count HEAD..@{u}`. Offline, not a git checkout or no upstream branch is `failed` with a text, never an exception.
- **Apply**: `systemctl start --no-block amber-update.service`. The unit (`system/etc/systemd/system/amber-update.service`, oneshot, `User=<login user>`,
  `WorkingDirectory=<clone>`) runs `git pull --ff-only && ./install.sh --yes --no-reboot-prompt`, i.e. exactly the manual update; the installer uses sudo for its system
  steps (it needs the login user's passwordless sudo, as on Raspberry Pi OS) and restarts `amber-backend.service` itself when the version changed, so the update
  must not be a child of the backend: that is why it is its own unit. The installer never enables or restarts `amber-update.service`
  (`ONESHOT_UNITS` in `installer/system_files.py`). Polkit rule `53-amber-update.rules` lets the login user start that unit (`manage-units`, `unit == amber-update.service`,
  `verb == start`), nothing else.
- **Result**: while `applying` the backend polls `systemctl show` of the unit every 3 s; a failed unit (`ActiveState=failed` or `Result` not success) becomes
  `failed` (`exit N`, journal hint). Because the installer restarts the backend, `resume()` at start repeats that look: unit still running = `applying`, unit failed = `failed`.
  After a successful update the new backend has a new `version`, so the shell reloads itself. A failed update is sticky on purpose: it is shown again after every backend start until a successful
  CHECK FOR UPDATES (which also runs `systemctl reset-failed amber-update.service`, allowed by the same polkit rule) or a new apply. `inactive` only counts as finished once the unit's
  `InvocationID` differs from the one before the start (or it was seen running). Caveat found on the Pi: the oneshot unit is unloaded as soon as it succeeds, and an unloaded
  unit reports no InvocationID, so a run that starts and ends between two 3 s polls looks like "never started". Therefore a unit that is `inactive` and was never seen
  also counts as finished once 6 s have passed and `git log -1` shows a different HEAD than before the apply; silence with an unmoved HEAD is `failed` ("did not start") after 60 s.
  A finished unit re-runs the check (current/available/behind from git, `status` `up_to_date`), so the panel shows the new version even when the backend was not restarted. If that check cannot reach the server, the status is `failed` with "updated, but could not check for newer versions" (HEAD still shown), never a false "up to date". An unreadable HEAD at apply time disables the HEAD-moved rule (only a seen run finishes).
  A failed unit stays loaded, so a failure is always visible. The unit first runs `sudo -n true`: the installer
  refuses to run as root and calls sudo itself, so the login user needs passwordless sudo (Raspberry Pi OS default); without it the update fails with that message in the journal.
- **Backend restart decision** (`installer/finish.py backend_restart_reasons`): the installer restarts `amber-backend.service` when HEAD differs from the rev recorded in
  `install-state.json` (any new commit, even docs only: the restart is short and the version string changes, so the shell reloads once and nothing is left stale), when
  requirements were reinstalled or settings migrated, or when the running backend's own `version` (`/api/state`, the short sha it loaded at start) is not HEAD. The last check makes
  the update self-healing when the recorded rev and the running code disagree. The shell reloads on any change of `version` (`main.js reloadOnNewVersion`).
- **Automatic updates** (`system.auto_update`, default false, live): `auto_step()` every 60 s: with the setting on, check 300 s after the first look (after start) and then every 24 h;
  when `available` and `Controller.is_playing()` is false (nothing playing, no audio in the last seconds), apply. While something plays it only stays `available` and is applied at
  the first quiet minute. A `failed` status is not retried until the next daily check. Times, `run`, `wall`, `sleep` are constructor arguments (tests).
- **Shell**: `screens/update.js` (route `sys` / `update`, confirm pages `update:now`, `update:reboot`, `update:restart`): installed version, last check, status line, the
  AUTOMATIC UPDATES row, CHECK FOR UPDATES, UPDATE NOW (enabled only when `available`; confirm: playback stops and the panel reloads), and a SYSTEM section with REBOOT and
  RESTART BACKEND (each with a confirm page). Mock: `?update=available|offline|fail`; `amberMock.dev.updateCalls` / `systemCalls`.
- **Settings**: `system.auto_update` (bool, ui, live).

## Error and empty states (milestone S5)

- Shell: `shell/js/banner.js` (account banner: SIGN IN button, texts for `signed_out | expired | reauth | refresh_failed`), the SRC / SPOTIFY SETTINGS screen (`screens/spotify_settings.js`, SRC > SPOTIFY > EDIT: account row,
  SPOTIFY ENGINE row with version and days left, LAST UPDATE CHECK, CONNECTION), NOW/SRC hints, header `DSP OFFLINE` (replaces the output/volume text; `NO LINK`
  also hides that stale text so the status line always fits next to the four tabs), browse "NETWORK DOWN" (+ retry row) for `unreachable|timeout|no link` errors,
  covers: `dither.js` skips remote cover requests while `navigator.onLine` is false or `spotify.online` is false and falls back to the placeholder pattern on any
  load error (the placeholder is not cached, so the real cover loads once the network is back).
- Backend: `SpotifyWeb.auth_state / online` (timeouts are `SpotifyApiError`s like other network failures), `backend/engine.py`, `services.spotify_paired`.
- Review fixes (S5): the aiohttp access log is off (it would print the OAuth `code` of `/spotify/callback`); a failing Soloist event handler is logged and the
  connection kept (it used to be dropped without closing the socket); token file writes are serialised and run in a thread; sign-in/pending/cursor caches are bounded.

## NAS design

The NAS source is MPD plus three ways to reach the music, chosen per server (`type`). Code: `backend/nas.py` (registry, secrets, discovery, mounts, art),
`nas_dlna.py` (SSDP, device description, ContentDirectory SOAP, DIDL-Lite), `nas_browse.py` (`NasProvider`, uri -> tracks), `nas_queue.py` (`NasQueue`, `NasPlayer`),
`mpd.py` (`MpdService.call`), `mpd_fake.py` (the in-memory MPD behind `MockMpd`).

**SMB and NFS: MPD storage mounts (no root).** `mount nas-<id> smb://[user:pass@]host/share` / `nfs://host/export` makes the share part of MPD's virtual tree,
`update nas-<id>` scans it (status `updating_db` = `state.nas.scanning`), and browsing, `search`, `find`, `list`, `addid` work over it like over the local library.
MPD 0.24.4 on the Pi lists the `smbclient` and `nfs` storage plugins, mounts are read only, and nothing needs sudo, polkit, fstab or systemd mount units. The simple
database needs a `cache_directory` for mounted databases, so `system/home/.config/mpd/mpd.conf` uses a `database { plugin "simple" ... cache_directory }` block (the installer
creates `~/.config/mpd/cache`). The backend mounts every configured server when it starts and again from its 15 s poll (offline servers are retried every 60 s; MPD forgets
mounts when it restarts). Errors become the server status (`ok | offline | error` + `error` text; "THIS MPD HAS NO SMB SUPPORT" when MPD answers an unknown storage uri).
Rejected fallback (only if a future MPD build lacks the plugins): systemd mount units under a fixed directory in `music_directory` plus a polkit rule scoped to those units
(pattern of `51-amber-bridges.rules`) and a root-readable cifs credentials file; not built.
Helper programs, all optional at run time: `smbclient` (list shares, check a login; the password goes in `PASSWD`, never on the command line), `showmount -e` (NFS exports),
`avahi-browse` (discovery). apt packages `smbclient avahi-utils nfs-common` are in `deps/apt.txt`.

Until built, `NasProvider` returns an empty Page with a single "NAS NOT CONFIGURED" section, the SRC row is greyed with that text and
the search source toggle's NAS button is disabled; `play_uri` refuses `nas:` paths.

## Home strip and sleep timer (F28)

- Sleep timer: backend state, not shell state, so it survives a shell reload (it does not survive a backend restart). `Controller.set_sleep` stores the length and
  the run-out time on the controller clock; the snapshot carries `sleep: {minutes, remaining_s}` (`remaining_s` as of that snapshot; the shell counts down from
  `store.stateAt`). `tick()` runs it out: it pauses playback with `transport("pause")` (for USB, which has no transport, it mutes the output instead), clears the
  timer, and sends the notice `SLEEP TIMER: STOPPED`. `sleep.set {minutes: 0}` cancels; a new `sleep.set` replaces the running one. Idle and standby are separate.
- Shell: `shell/js/screens/strip.js` builds the strip that SRC mounts under its SEARCH header: a SLEEP TIMER chip (a tap steps off, 15, 30, 60, 90, off; amber fill and
  the countdown while it runs) and up to two recent tiles (NAS, SPOTIFY, YOUTUBE tracks, kept in the panel's localStorage `amber.recent` by NOW; a tile selects
  that source and goes to NOW). NOW shows `SLEEP mm:ss` after the source name in its label line while the timer runs; a tap on it cancels.

## Language (`display.language`, `shell/js/i18n.js`, `shell/js/lang_sv.js`)
`display.language` (`en` | `sv`, SYS > DISPLAY & IDLE, shown as ENGLISH / SVENSKA, `apply: live`, default `en`) translates the panel's own text. Music metadata
(titles, artists, albums, playlist names, YouTube channels) and names the user typed (presets, NAS servers, Bluetooth devices, Wi-Fi networks) are never translated.
- **The English text is the key.** `t('FORGET {name}?', { name })` returns the English text unchanged (placeholders filled) and the entry of `SV` in `lang_sv.js` in
  Swedish; a missing entry falls back to English, so a gap never breaks a screen. `N_('...')` marks a text in a constant table that is translated later with `t()`
  (it only helps the key extractor). Panel text is upper case; the vendored VT323 font has Å Ä Ö. There is no table for English: it is the code.
- **Backend text.** A message that arrives ready-made (`notice`, error replies, page titles, notes, `output.label`, a NAS or room-correction error) goes through
  `tr(text)`: exact entry, then a case-insensitive one, then entries with `{placeholders}` matched as patterns (`{name} CONNECTED`). `errText(e)` is "ERR " + `tr(message)`
  (what the screens show for a refused command). A `notice` that has a variable part also sends `key` + `params` (`Controller.notice(text, key, **params)`) and the shell
  prefers `t(key, params)`. A backend message without an entry is shown in English.
- **Command errors.** `CommandError(key, **params)` (`controller.py`): `key` is the English template (`"unknown preset {name}"`), `str()` the filled text. The error reply
  carries `error` (filled English) and, when there are params, `key` + `params`; `link.js` puts them on the rejected `Error`, and `errMsg(e)` / `errText(e)` translate with
  `t(key, params)` (else `tr(message)`; `"<name>: <reason>"` settings errors translate the reason). Every CommandError template has a Swedish entry (test).
- **Browse tree.** Fixed rows the backend makes (`make_folder`, the NAS ARTISTS / ALBUMS / FOLDERS rows) carry `label: true`: the shell translates their name and subtitle
  (and the subtitle of a NAS server row, `SAMBA · OFFLINE`); music, artist and folder names are never translated.
- **DSP presets.** The built-in names (FLAT, WARM, BRIGHT, VOCAL, LOUDNESS) are shown translated (LINJÄR, VARM, LJUS, RÖST, LOUDNESS) and stored unchanged; saved presets are shown as typed.
- **Missing entries.** In Swedish `i18n.misses` records every `t()` / `tr()` text without an entry; the tests walk the screens and fail on any.
- **Live switching.** `fx.applySettings()` (called on every `settings` push) calls `setLang()`; a change refreshes the tabs and the chips of `index.html` (`applyStatic()`)
  and fires the `onLang` listeners (`main.js` re-renders the current screen, the top bar and the engine chip). The language is also kept in `localStorage`
  (`amber.lang`) so a reload shows the right language before the settings arrive. Schema labels, value labels and enum values go through `t()` in `dom.js` / `controls.js`
  (`labelFor`, `fmtValue`, `segmented`), so a new setting only needs its Swedish entry.
- **Adding a text.** Wrap it in `t()`, add the Swedish entry to `lang_sv.js` (same placeholders). Keep labels as short as the English ones: buttons are 64 px high and
  as wide as their text; a 2-column setting row has about 17 characters for its label (longer ones are cut with an ellipsis, as before).
- **Tests.** `tests/shell/test_i18n.py`: the table has no duplicates and the same placeholders on both sides; every `t()` / `N_()` / `tr()` literal in `shell/js`, every label,
  value label and enum value of `config/schema.json` and every static message of `src/amber/backend` (`NasError("...")`, `notice("...")`, ...) has a Swedish entry (texts
  looked up with a variable are listed in `DYNAMIC` there); in a browser the setting switches the tabs and the open page live, no English words are left on the screens,
  nothing is cut off at 960x544, backend notices are translated. `AMBER_SHOTS=<dir>` saves the screenshots.

## Cover art (`shell/js/dither.js`)
All covers go through one module: `showCover(canvas, url, progressive, kind)` for NOW and `ditherCover(url, g)` (a promise of a g x g canvas, never rejects,
`isPlaceholder` set when the real cover was not used) for the lists in `browse.js` and `queue.js`. Signatures are stable; the look is the live setting
`display.cover_style` (SYS > DISPLAY & IDLE, `apply: live`, default `dither`):
- `dither`: Rec.709 luminance in linear light, auto-levels (1% / 99% percentiles), a mild S-curve and gamma, a 5 level amber ramp (black, deep amber, amber,
  pale amber) with serpentine Floyd-Steinberg error diffusion at 1:1 pixels (NOW renders at 276 px, no longer 140 px doubled), so it reads as a fine halftone.
  The old look was a 3 level Bayer 8x8 on plain Rec.601 luma with no levels, drawn at 140 px and doubled: flat covers collapsed to one level and the pattern was coarse.
- `duotone`: the same tone mapping, mapped smoothly onto the black to amber ramp, no dither.
- `color`: the cover in full colour with a thin amber frame (the one exception to the amber UI).
NOW keeps the coarse to fine reveal on a track change (14, 28, 56, full px, blocky upscale) in every style. Caches: the decoded square crop (max 280 px)
per url (48 entries) so a style change never reloads an image, and the converted canvases per `style|g|url` (LRU, 6 M pixel budget); nothing runs per frame.
The lists' own maps are keyed with `coverStyle()` too. A style change redraws NOW and every on-screen `canvas.cv[data-g]` (the class/dataset the lists use).
Tests: `tests/shell/test_shell_cover.py`.
**Credentials.** The SMB password is kept in `data/secrets/nas.json` (`{server id: password}`, mode 600 in a mode 700 directory, atomic writes). The registry `data/nas.json`
(id, name, type, host, share/export, username, DLNA udn + location) and the state snapshot never hold it; error texts from MPD are scrubbed of it (plain and percent-encoded)
before they are stored or shown, and it is only ever in the arguments of `nas.shares/test/add` (the WebSocket is localhost only). What MPD does with it (read in the MPD 0.24.4 source): its smbclient plugin has no login of its own (the libsmbclient auth callback is an unimplemented TODO that answers
empty, so only a login inside the uri works; there is no auth file or smb.conf route to use instead). So MPD holds the login in the storage uri, and (1) `listmounts` shows it to
any local client (MPD listens on 127.0.0.1:6600 without a password, so any local process can already control playback; the password is readable to the same processes), (2) the
state file persists every mount as `mounted_url: smb://user:pass@host/share` in `~/.config/mpd/state`, (3) the simple database names the per-mount cache file after the storage uri
(unsafe characters replaced by `_`), so the login can also sit in a file name under `~/.config/mpd/cache`. The installer therefore sets `~/.config/mpd` and `~/.config/mpd/cache` to
mode 700 (the files inside keep MPD's umask, the directory keeps other users out). Removing a server unmounts it (the state file no longer lists it after MPD's next save) and deletes its cache file (MPD leaves it behind; Amber derives the name with MPD's own rule, everything but `[A-Za-z0-9-_%]` becomes `_`). The state file lives in `~/.config/mpd`, inside the 700 directory. NFS and guest SMB shares carry no login. Accepted for a single-user appliance, use a dedicated read-only account.
Still unverified without a real SMB server: that libsmbclient percent-decodes the userinfo (it does in its path parser to my knowledge; if not, passwords with `@ % : /` fail, plain ones
work). MPD 0.24 specifics found on the Pi: filters have no OR (artist and albumartist are two queries, merged by Amber), and a grouped `list` comes back as one row per group with repeated keys folded into a list. libsmbclient inside MPD is not thread-safe and has aborted MPD (talloc), so Amber sends mount/unmount/update one at a time, installs `mpd.service.d/amber.conf` (`Restart=on-failure`, `RestartSec=2`), and re-mounts the servers as soon as it sees MPD connected again (MPD forgets mounts on restart). A password without a username is refused ("PASSWORD NEEDS A USERNAME"). NFS has no credentials.

**DLNA / UPnP: browsed over HTTP, queued as streams.** MPD's `upnp` neighbor plugin only discovers servers, so the backend does the browsing: SSDP `M-SEARCH` for
`urn:schemas-upnp-org:device:MediaServer:1`, the device description (`ContentDirectory` control url), SOAP `Browse` (`BrowseDirectChildren`, `BrowseMetadata`, 100 per page),
`GetSearchCapabilities` and `Search` (only when `dc:title` is searchable; the three search types are `object.item.audioItem`, `object.container.album`, `object.container.person`).
DIDL-Lite is parsed with `xml.etree` (documents with entity declarations are refused). A playable item becomes `addid <resource url>` followed by `addtagid Title/Artist/Album`,
and `NasManager.streams` keeps the cover and the object id for NOW and the queue (a play of a container walks its children, depth 3, at most 300 tracks). A server whose address changes
is found again by its UDN. Status is a description fetch every 60 s.

**Paths** (components are percent-encoded): `nas:home` (the servers; with one server its own page), `nas:server:<id>` (SMB/NFS: ARTISTS | ALBUMS | FOLDERS; DLNA: root container),
`nas:artists:<id>`, `nas:albums:<id>`, `nas:artist:<id>:<artist>`, `nas:album:<id>:<artist>:<album>` (artist may be empty), `nas:dir:<id>:<path>`, `nas:file:<id>:<path>` (a track),
`nas:dlna:<id>:<object>` (a container), `nas:item:<id>:<object>` (a DLNA track). Lists page 100 rows (`next_offset`); an empty library shows a notice section (`notice: true`:
`SCANNING THE LIBRARY...` / `NOTHING HERE YET` / `NAS NOT CONFIGURED`). Search: three MPD `search` calls per server (`title`, `album`, `artist|albumartist` `contains`, window 0:400) grouped
into TRACKS | ALBUMS | ARTISTS, cached 30 s so MORE pages are free; DLNA servers answer through `Search`.
**Playing**: `browse.play` with a `nas:` uri: `now` = clear the queue, add, `random` = `shuffle`, `playid` (a random track when shuffling); `next` = insert after the current song;
`queue` = append; `from_here` = the context's tracks, play the one whose uri is `from_item_id` (an unknown one plays alone). Folders, albums and artists are capped at 500 tracks (`capped`).
Cover art: MPD `albumart` then `readpicture` through `/nas/art`; the same url is the NOW cover (`MpdService.cover_fn`).

**State** `nas`: `{servers: [{id, name, type, host, detail, status: ok|offline|error, error?}], scanning, discovering, discovered: [{type, name, host, udn?, location?}]}`.

**Shell.** SRC > NAS LIBRARY is enabled once a server exists (otherwise it notes it in the top bar and EDIT is the way in); its small text is `n SERVERS` (+ `OFFLINE`/`SCANNING`). EDIT opens
`SRC / NAS SERVERS` (`screens/nas.js`, route `src` sub `nas`): a row per server (status badge, RESCAN, REMOVE with a confirm sheet) and `+ ADD NAS`. The flow (sub `nas:+`):
SAMBA | NFS | DLNA > the discovered servers (+ ENTER MANUALLY, SEARCH AGAIN) > a form (NAME, HOST, SHARE/EXPORT with PICK from `nas.shares`, USERNAME, PASSWORD; DLNA needs only the device
or its description url), TEST (`nas.test`), SAVE (`nas.add`). BACK walks the steps up. Text fields use the on-screen keyboard like the DSP and outputs forms.
Mock mode: `?mock=1&nas=1` (a SAMBA and a DLNA server), `&nas=smb` (one), `&nas=offline`; `window.amberMock.dev.nasCalls` records the `nas.*` calls.
What only a Pi with real servers can show: the libsmbclient/libnfs mounts and their error texts, `albumart` over a mount, tag-based lists on a large library, SSDP replies
and DIDL quirks of real media servers, MPD behaviour with `addid` on http streams from DLNA servers.


## OS updates (apt)
`backend/osupdates.py`. `state.update.os = {status: idle|checking|applying|failed, checked_at, security, other, held[], held_n, total, reboot_required, error, last_install}`.
Counts come from `apt list --upgradable` (backend, unprivileged, nothing blocks the loop). Root work is done by the oneshot template `amber-osupdate@.service`
(`python -m amber.backend.osupdates check|install|security`), started with `systemctl start --no-block` (polkit rule `54-amber-osupdate.rules`: the instances
`check` and `install`, verb start only). The job leaves `/var/lib/amber-osupdate/result.json`; the backend follows it. Security = origin suite ending `-security`.
`HELD_BACK` (osupdates.py, the one list): linux-image-*, raspberrypi-kernel*, raspi-firmware, rpi-eeprom*, *pipewire*, wireplumber*, libwireplumber*, libasound*, alsa-*, camilladsp*.
Nightly: `amber-osupdate-security.timer` (hourly 01:30-04:30, enabled by the installer) starts `amber-osupdate@security.service`, which installs security updates
only when Amber is idle (`GET /api/state`: `now.playing` false, `usb.state` not starting or running, `standby` true; unreadable state = not idle) and at most once per ~20 h, never the held-back
packages, and aborts when a simulated `apt-get -s install --only-upgrade` would remove anything or touch a held package as a dependency. Never reboots: `/var/run/reboot-required`
shows as REBOOT NEEDED with a confirmed REBOOT. The manual panel install (SYS > UPDATE > OS UPDATES > INSTALL ALL) includes the held-back packages and says so in its confirm page.
