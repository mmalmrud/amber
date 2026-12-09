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
- **Target OS:** Raspberry Pi OS Lite 64-bit, Bookworm or Trixie (the real target is a Pi 5 on Trixie, Python 3.13). Preflight detects which and
  warns (does not fail) on anything else unless it is not aarch64 or not Debian-based.
- **Compositor:** `sway` (no bar, no wallpaper). IPC via `swaymsg`. Started by autologin on tty1
  from the login user's `~/.bash_profile` hook (`exec sway` only on tty1 and only when
  `$WAYLAND_DISPLAY` is unset).
- **Shell:** Chromium in `--app --kiosk` mode at `http://127.0.0.1:8080/`. sway's config `exec`s the
  launcher script `~/.config/amber/shell.sh` (installed from `system/home/.config/amber/shell.sh`), which waits
  for the backend, then runs Chromium in a respawn loop (Wayland ozone, autoplay allowed for the web
  players). Chromium profile: `{{AMBER_ROOT}}/data/chromium-profile`, disk cache in `/tmp`. sway pins
  `output HDMI-A-1 mode 960x544`.
- **Boot config:** `system/boot-config.block` is installed between `# BEGIN amber` / `# END amber` at the end
  of `/boot/firmware/config.txt`. It starts with `[all]` (the stock file ends in conditional sections such as
  `[pi5]`). It selects the 4K-page kernel (`kernel=kernel8.img`, needed for Widevine; only written when that
  file exists), keeps `dtparam=audio=off`, never adds a second `vc4-kms-v3d` line (the stock one stays), and
  renders the DAC overlay only when `hardware.dac_present` is true. The encoder/push overlays enable the GPIO
  pull-ups, so unconnected pins are harmless.
- **No HDMI/on-board audio:** PipeWire ignores every ALSA *card* (WirePlumber rule
  `51-amber.conf` / `51-amber.lua`, covers the vc4-hdmi cards); the loopback sink is a PipeWire context object
  (`50-amber-loopback.conf`), not a card, so it is unaffected.
- **PipeWire sample rate:** `{{AMBER_SAMPLE_RATE}}` (from `audio.sample_rate`) is templated into
  `50-amber-loopback.conf` **at install time**. CamillaDSP follows the setting live, PipeWire does not: after
  changing the sample rate, re-run `./install.sh` (it re-renders the file and restarts PipeWire).
- **Power:** `system/etc/polkit-1/rules.d/50-amber-power.rules` lets the login user run `systemctl poweroff`
  and `reboot` from the backend service (no session).
- **Volume:** in **dB**, applied in CamillaDSP (Main volume fader; `audio.max_volume_db` is also a hard
  `volume_limit` inside CamillaDSP). The DAC8x has no hardware mixer. The backend keeps one remembered volume
  per output (speakers, headphones) and sets the Main volume when the output changes. The shell shows volume
  as e.g. `-32 dB` (header, NOW, overlay), never as a percentage.
- **Fader gating (CamillaDSP faders, no config reload):** Aux1 = speaker gate (mains + sub), muted while
  headphones are in; Aux2 = headphone gate, muted while nothing is plugged in; Aux3 = VU compensation, only
  when `vu.tap` is `pre` (set to minus the Main volume so the meters ignore the listening volume). Plug-in:
  Aux1 mutes, Main volume jumps to the headphone volume, Aux2 opens. Unplug: the reverse, with a short ramp
  wait. Fader state survives config reloads; the backend re-applies it after each reload.
- **Audio routing:** every player (Chromium, mpv, Bluetooth, MPD) plays into PipeWire. The
  PipeWire default sink is the ALSA loopback `hw:Loopback,0`; CamillaDSP captures from
  `hw:Loopback,1` and plays to the DAC. MPD uses its `pipewire` output (not direct ALSA) so it
  never fights PipeWire for the loopback. Fixed sample rate from settings (default 48000).
- **No DAC yet:** `hardware.dac_present` (default `false` until the board arrives). When false,
  CamillaDSP's playback device is `type: File` writing to `/dev/null`, so the whole chain runs and
  CamillaDSP reports levels. When true, playback is ALSA `hardware.dac_device` (default
  `hw:sndrpihifiberry`), 8 channels.
- **CamillaDSP:** v3.x pinned release binary (aarch64) in `deps/binaries.json`, installed to
  `/usr/local/bin/camilladsp`. Websocket on `127.0.0.1:1234`. Started with
  `-p 1234 -a 127.0.0.1 -s {{AMBER_ROOT}}/data/camilladsp-statefile.yml`; the statefile points
  at `data/generated/active.yml`.
- **Hardware inputs:** encoder via `rotary-encoder` overlay (evdev, `REL_X`), push via
  `gpio-key` (evdev `KEY_PLAYPAUSE`), headphone detect via the repo's own `amber-hp-switch` overlay
  (`system/boot-overlays/amber-hp-switch.dts`, compiled by the installer with `dtc`; the stock `gpio-key`
  overlay can only report keys, this one reports the switch `SW_HEADPHONE_INSERT`). The backend reads evdev with `python-evdev`; missing devices are
  normal (log once, keep running).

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
│   └─ boot-config.block      # config.txt snippet
├─ config/defaults.json       # [core]
├─ config/schema.json         # [core]
├─ config/migrations/         # [core] m0002_*.py ... (N -> N+1)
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
  (`live` | `restart` | `reboot`)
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
(`dac_present`, `dac_overlay` = `"hifiberry-dac8x"`, `dac_device`, channel map
`{"mains":[0,1],"vu":[2,3],"sub":[4,5],"headphones":[6,7]}`, GPIO pins for encoder A/B, push,
headphone detect). Every other setting has a default.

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
for numbers, `label` for display, optional `value_labels` (enum value -> display text, used for `output.mode`:
`STEREO`, `2.1 MONO SUB`, `2.2 STEREO SUB`). The backend sends the whole file as `schema`, the shell reads
`schema.keys`.

The shell is generic over the schema: it lists the `ui: true` keys of a group (`display.*`, `audio.*`, `vu.*`,
`sub.*`, `headphones.*`, `output.*`, `dsp.*`) and renders each by type. Timers are enums with unit `min` and
`0` = NEVER (`display.dim_after_min`, `display.off_after_min`, `display.standby_after_min`; `display.dim_level` and
`display.brightness` are percent). The DSP tab uses `dsp.bass_db`, `dsp.treble_db`, `dsp.balance_db`,
`dsp.bands` (5 x `{freq, gain_db, q}`; the sliders edit `gain_db`) and the preset names from `dsp.presets`
(`custom` is shown when the bands were edited by hand). Only keys named in the schema may be set;
`settings.set` stores only overrides, so setting a value back to its default removes it from `settings.json`.
`output.mode`, `sub.*`, `dsp.*`, `vu.*`, `audio.*`, `room_correction.*` regenerate and live-load the CamillaDSP
config. `data/settings.json` = `{"schema_version": N, "values": {...nested overrides...}}`.

## Backend (aiohttp on 127.0.0.1:8080 and LAN for /cal only)

- `GET /` and static files: `shell/`.
- `GET /api/state` -> state snapshot (same as WS `state.data`).
- `GET /api/settings` -> `{"schema": ..., "values": <effective>}`.
- `GET /ws` websocket, JSON messages.
- `GET/POST /cal` only while a calibration-upload window is open (milestone 5; stub now).

### WebSocket protocol

Server -> client:
- `{"type":"state","data":{...}}` full snapshot, sent on connect and whenever anything changes
  (throttled to <= 10/s; position is interpolated client-side from `position` + `updated_at`).
- `{"type":"settings","data":{"schema":{...},"values":{...}}}` on connect and after any change.
- `{"type":"event","name":"...","data":{...}}` transient events:
  `volume` (overlay), `wake`, `sleep`, `dim`, `undim`, `toast` `{text}`, `home`,
  `encoder` `{delta}` (only forwarded when the shell has "grabbed" the encoder, see `input.grab`),
  `encoder_push`, `encoder_long`.
- `{"type":"reply","id":n,"ok":true,"result":...}` / `{"type":"reply","id":n,"ok":false,"error":"..."}`

Client -> server: `{"type":"cmd","id":n,"cmd":"<name>","args":{...}}`

| cmd | args | effect |
|---|---|---|
| `volume.set` | `{db}` | set current output volume, clamped to max/cap |
| `volume.step` | `{steps}` | +/- steps of `audio.volume_step_db` |
| `volume.mute` | `{on}` | |
| `transport.toggle` / `.play` / `.pause` / `.next` / `.prev` | | current source (MPD or MPRIS) |
| `source.select` | `{source}` | `nas` / `spotify` / `bluetooth` / `youtube` |
| `settings.set` | `{key, value}` | origin `ui`; reply result = apply level |
| `dsp.bypass` | `{on}` | level-matched bypass |
| `dsp.preset` | `{name}` | |
| `display.wake` / `display.sleep` | | |
| `input.grab` | `{on}` | when on, encoder rotate/push go to the page as events instead of volume/play-pause |
| `app.launch` | `{app}` | `spotify` / `youtube` (milestone 6; stub) |
| `app.home` | | focus the shell |
| `system.poweroff` | `{confirm:true}` | mute, stop, `systemctl poweroff` |

Dev-only (`--mock-hw`): `POST /mock/encoder?delta=N`, `/mock/push`, `/mock/long`, `/mock/headphones?on=0|1`,
`/mock/clip`, `/mock/audio?db=-30`.

### State snapshot

```json
{
  "version": "git-rev-or-dev",
  "now": {"source":"nas","title":"","artist":"","album":"","duration":0,"position":0,
          "updated_at":0,"playing":false,"cover_url":null},
  "volume": {"db":-30.0,"min_db":-80.0,"max_db":0.0,"muted":false,"output":"speakers"},
  "output": {"mode":"sub_off","headphones":false,"label":"STEREO"},
  "dsp": {"bypass":false,"preset":"flat","clipped":false,"headroom_db":0.0,"state":"running"},
  "display": {"power":"on"},
  "standby": false,
  "services": {"camilladsp":true,"mpd":false,"bluetooth":false},
  "hardware": {"dac_present":false,"encoder":false,"headphone_detect":false}
}
```
`display.power` is `on` | `dim` | `off`. The shell renders a black page for `off`, a dim layer
for `dim`, and plays the power-on sweep on `on` after `off`. The idle timers live in the backend
(they must work while Chromium shows Spotify); the shell reports touches with
`{"type":"cmd","cmd":"display.wake"}` and swallows the first touch while `off`.

## Shell (web UI)

Plain HTML/CSS/ES modules, no build step, no CDN (the Pi may be offline): fonts are vendored in
`shell/fonts/`. 960x544 fixed canvas. `?mock=1` runs against an in-page fake backend (`js/mock.js`, same keys as the schema) so the UI
can be developed in any desktop browser; without it the shell talks to the real backend, which can run on a dev
machine with `python -m amber.backend --mock-hw`. Browser tests: `tests/shell` (mock) and `tests/e2e` (real backend). Mockups: `docs/mockups/*.html`.
