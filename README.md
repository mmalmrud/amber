# Amber

A DIY Raspberry Pi 5 hifi streamer. Players (NAS via MPD, Spotify web player, Bluetooth, YouTube) play into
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
