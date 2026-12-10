# Amber

A DIY Raspberry Pi 5 hifi streamer. Players (NAS via MPD, Spotify via Soloist, Bluetooth, YouTube) play into
PipeWire, an ALSA loopback feeds CamillaDSP (EQ, crossover/sub, headphone switching, volume), which drives a
HiFiBerry DAC8x. A small Python backend controls it all; the UI is a 960x544 web shell shown by Chromium in
kiosk mode on a touch panel, with a rotary encoder for volume. Design: `docs/ARCHITECTURE.md`, mockups in
`docs/mockups/`.

## Install on a fresh Pi

Flash Raspberry Pi OS Lite (64-bit), boot, log in as your normal user (needs sudo), then:

```sh
sudo apt install git && git clone https://github.com/mmalmrud/amber ~/amber && cd ~/amber && ./install.sh
```

The installer is safe to re-run: it only changes what differs and tells you if a reboot is needed.
`./install.sh --check` shows what it would change.

## Update

```sh
cd ~/amber && git pull --ff-only && ./install.sh
```

## Extra speakers (SYS > OUTPUTS)

More speakers in the same room can run from extra USB sound cards. Plug the card in once (it appears under DEVICES), then SYS > OUTPUTS >
ADD EXTRA OUTPUT: give it a name, pick the SIGNAL it carries (a copy of MAINS, SUB or HEADPHONES), the card and its channels, SAVE. MAINS, SUB,
HEADPHONES and the VU feed are locked to the DAC8x inside the enclosure (their sockets are labelled), so their device and channels cannot be changed.
Every output has TRIM, DELAY and MUTE (EDIT on its row); EQ, volume and gating are shared with the signal an extra copies. Extra outputs add latency (the main speakers are delayed to match, shown as MAINS DELAY
WHEN EXTRAS ARE ON) and start a bridge per card; a card that is unplugged shows as MISSING and its output is skipped until it is back.

## Spotify on the player

Spotify plays through Soloist, Spotify's official headless Connect client (needs Spotify Premium). The Pi shows up as a
Spotify Connect device ("Amber", setting `spotify.device_name`); the Amber UI shows the track, cover and transport.

1. Create an API key at <https://developer.spotify.com/dashboard/soloist>.
2. `./install.sh` asks for it once (input hidden) and stores it in `data/secrets/soloist.env` (mode 600, gitignored; never
   committed or logged). With `--yes` and no key, Spotify is skipped with a warning; add the key later by running
   `./install.sh` again (or write `SOLOIST_API_KEY=<key>` into that file and re-run `./install.sh`, which hands the
   key to Soloist's own key store).
3. The installer downloads Soloist from Spotify's CDN onto the Pi (`~/.local/bin/soloist`; the binary is never part of this
   repo, per Spotify's terms) and enables the user unit `amber-soloist.service`.
4. First pairing: open any Spotify app on the same network, tap the Connect devices button and choose "Amber". The session
   is kept in `~/.local/share/soloist`. Playing from the app selects SPOTIFY on the player; SRC > SPOTIFY opens the library browser (below; it needs the
   Web API sign-in).

Soloist builds expire 90 days after their build date, so `amber-soloist-update.timer` (weekly and 5 min after boot) runs
`python -m amber.soloist_update`: it downloads the current build, installs it atomically when it differs, and restarts
Soloist when nothing is playing (or when the running build has less than 7 days left); an expired build (exit status 10)
triggers the update at once. Status: `.venv/bin/python -m amber.soloist_update --status`, logs:
`journalctl --user -u amber-soloist -u amber-soloist-update`.

Volume: Soloist is kept at 100 %; volume is applied in CamillaDSP. Moving the volume slider in the Spotify app is mapped to
the DSP volume (`dB = min + (max - min) * (percent/100)^0.5` within the current output's limits) and Soloist is set back to
100 %. The default sample rate is 44100 Hz (`audio.sample_rate`) so Spotify lossless and CD rips are not resampled.

### Browsing, search and queues (S3)

SRC > SPOTIFY opens the browser at your library: recently played, playlists, saved albums, liked songs, followed artists. Tap a
row to open it, BACK (or an encoder long-press) goes up one level and from the top to SRC/home; the encoder rotates a highlight and push
opens. Tap a track, or long-press any album/playlist/artist, for the action sheet; album, playlist and artist pages have PLAY and SHUFFLE.
SEARCH (top right) searches Spotify by tracks, albums, artists and playlists (MORE loads ten more of a group); the last 8 searches are
kept. The NAS entry is greyed ("NAS NOT CONFIGURED") until NAS browsing is built. NAS, SPOTIFY and BLUETOOTH have an EDIT button at the right of their SRC row for the source's settings.

Each source keeps its own queue; there is no mixed queue. For Spotify the queue is Spotify's own Connect queue, shared with your phone:

| action | what it does on Spotify |
|---|---|
| PLAY NOW | plays the track, album, playlist or artist (SHUFFLE = same with shuffle on) |
| PLAY NEXT | adds to Spotify's queue, which plays before the rest of the album/playlist (same as ADD TO QUEUE) |
| ADD TO QUEUE | tracks; for an album/playlist every track is added, at most the first 50 (the screen says so) |
| PLAY FROM HERE | tracks inside an album/playlist: plays the list from that track by skipping forward (up to 50 tracks in); further in, or from liked songs/search, the track plays alone |

Removing or reordering the Spotify queue is not possible through Spotify's APIs, so those actions are not shown; use the Spotify app.
Details and the planned NAS (MPD) design: `docs/ARCHITECTURE.md`. UI-only development: `shell/index.html?mock=1` has a fake library
(`&signed=0` shows the signed-out screen).

### Queue screen (S4, reworked in S5)

The queue is a sub-screen of NOW, not a tab: the QUEUE button in NOW's bottom control band opens it (the NOW tab stays lit, BACK or an
encoder long-press returns to where it was opened from). It shows the queue of the current source with the same layout for every source: the playing track on top,
then UP NEXT grouped as QUEUED BY YOU (tracks added with PLAY NEXT / ADD TO QUEUE), NEXT FROM <album or playlist> and AUTOPLAY. For Spotify
this is Spotify's own Connect queue, so it matches what your phone shows. Tap a row for its action sheet; on Spotify the only action is
JUMP HERE, for tracks of the playing album/playlist (Spotify cannot jump to, remove or reorder user-queued tracks, nor clear the queue; use
the Spotify app). The encoder rotates a highlight, push opens the sheet, a long-press closes the sheet / goes back. After PLAY NEXT or ADD TO
QUEUE in the browser a toast offers VIEW QUEUE (from any tab; BACK returns to the browser). The NAS queue (MPD, with remove/move/clear) arrives with the NAS milestone; The queue screen shows an
empty stub for NAS until then. In `?mock=1`, add `&source=spotify` for a fake Spotify queue (`&queue=empty` for the empty state).

### Spotify browsing: Web API sign-in (S2)

Browsing and library data come from the Spotify Web API (Authorization Code with PKCE, no client secret); playback stays with Soloist.

1. In your Spotify developer app (<https://developer.spotify.com/dashboard>) add the redirect URI `http://127.0.0.1:8080/spotify/callback`.
2. On the Pi create `~/amber/data/secrets/spotify.env` (mode 600, gitignored) with
   `SPOTIFY_CLIENT_ID=<your client id>` and `SPOTIFY_REDIRECT_URI=http://127.0.0.1:8080/spotify/callback`; restart `amber-backend`.
3. SRC > SPOTIFY > EDIT > SIGN IN (or the SIGN IN button of a browse banner) opens the Spotify login on the panel; log in and accept. The window closes and the shell returns.
   Tokens are stored in `data/secrets/spotify-token.json` (mode 600). SIGN OUT deletes that file.
4. Check which endpoints your Development Mode app may use: `cd ~/amber && PYTHONPATH=src .venv/bin/python -m amber.backend.spotify_api --probe`.

The Chromium web player (and its browser extension) is gone: Spotify plays only through Soloist. Chromium is used for the Amber UI and for
the sign-in window; the keyboard is squeekboard with the Swedish layout (dconf default set by the installer); to change it, in the
sway session run `gsettings set org.gnome.desktop.input-sources sources "[('xkb','us')]"` and restart squeekboard. Settings from older
installs (`apps.spotify.*`, `apps.user_agent`, `apps.extension_id`, `apps.youtube.*`) are removed by the settings migration `m0002`
(run by `./install.sh`).
Screenshot for debugging: `ssh pi bash ~/amber/tools/screenshot.sh`, then `scp pi:/tmp/amber-shot.png .`.

### When something is wrong (S5)

| what | where you see it |
|---|---|
| Spotify account: not signed in, session expired, new permission needed, token refresh failed | SRC > SPOTIFY > EDIT (account row), a banner with a SIGN IN button on the browse and queue screens |
| Soloist not running / not paired | NOW and SRC: "SPOTIFY ENGINE OFFLINE" or "PAIR: CHOOSE 'AMBER' IN A SPOTIFY APP ONCE" |
| no network | browse: "NETWORK DOWN" with a retry row; covers show the placeholder pattern |
| CamillaDSP down | header: "DSP OFFLINE" (instead of the output and volume) |
| Soloist build close to expiry or update check failed | SRC > SPOTIFY > EDIT: version, days left, last update check; a warning toast with DISMISS when fewer than 14 days are left or the last check failed (comes back the next day) |

## Hardware: GPIO map

Amber keeps clear of the GPIOs the HiFiBerry DAC8x (and a possible ADC8x add-on) use for the sound interface, 18-27, and of the ID EEPROM
and I2C, 0-3. Pins are `hardware.gpio.*` in `config/defaults.json` (BCM numbers); changing one needs a reboot.

| GPIO | Header pin | Use |
|---|---|---|
| 0-3 | 27, 28, 3, 5 | reserved: ID EEPROM and I2C |
| 5 | 29 | encoder A |
| 6 | 31 | encoder B |
| 12 | 32 | VU backlight PWM (hardware PWM0 channel 0) |
| 13 | 33 | spare hardware PWM |
| 16 | 36 | headphone detect |
| 17 | 11 | encoder push |
| 18-27 | | reserved: DAC8x / ADC8x |

The VU backlight overlay (`dtoverlay=pwm,pin=12,func=4`) is only written to `config.txt` once you set `hardware.vu_backlight_present` to true
(`python -m amber.settings set hardware.vu_backlight_present true`, then re-run `./install.sh` and reboot). Settings that put a pin in a
reserved range, or two functions on one pin, are refused.

## Develop (no Pi needed)

```sh
python3 -m venv .venv && .venv/bin/pip install -r deps/requirements-dev.txt
AMBER_DATA=/tmp/amber-data PYTHONPATH=src .venv/bin/python -m amber.backend --mock-hw --port 8080
```

Open http://127.0.0.1:8080/ in a browser (the shell is a fixed 960x544 canvas; arrow keys act as the encoder,
Enter as push). Fake hardware: `curl -X POST 'localhost:8080/mock/encoder?delta=2'`,
`/mock/headphones?on=1`. To work on the UI alone, open `shell/index.html?mock=1` through any static server.

## Tests

```sh
.venv/bin/python -m pytest -q
```

The browser tests (`tests/shell`, `tests/e2e`) need `pip install playwright` and a Chromium
(`playwright install chromium`, or set `AMBER_CHROME` to an installed Chrome/Chromium); they are skipped otherwise.
Set `AMBER_E2E_SHOTS=<dir>` to keep the e2e screenshots.
