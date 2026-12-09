# Analog loopback measurement rig

Measures the real CamillaDSP processing (EQ, crossover, gating faders ...) before the DAC exists:
Pi HDMI audio -> panel 3.5 mm headphone out -> USB line-in on a PC that records 48 kHz / stereo / 24-bit.

Needs numpy + scipy (`deps/requirements-dev.txt`; matplotlib optional for `--plot`). Runs on any machine.

## 1. Make the test signal (anywhere)

```sh
python tools/measure/gen.py test.wav        # also writes test.json (the plan: exact sample offsets)
```
Sequence: 1 s silence, sync click, 0.5 s silence, 20 Hz-20 kHz log sweep on L (-12 dBFS, `--sweep-seconds`,
default 5), gap (`--gap`, default 1.5 s), sweep on R, gap, 1 kHz tone -20 dBFS 2 s on both, 1 s silence (17.5 s).
Copy `test.wav` to the Pi. Keep `test.json` for the analysis.

## 2. Switch the Pi to the test output (no DAC fitted)

```sh
cd ~/amber
.venv/bin/python -m amber.settings set hardware.test_output.enabled true
.venv/bin/python -m amber.settings set hardware.test_output.pair mains      # mains | vu | sub | headphones
.venv/bin/python -m amber.settings get hardware.test_output.device         # default hdmi:CARD=vc4hdmi0,DEV=0
.venv/bin/python -m amber.settings set hardware.test_output.format S16LE   # or S32LE if S16LE is refused
sudo systemctl restart camilladsp
```
`set` validates, stores (origin cli), and rewrites `data/generated/*.yml`; the setting applies on a CamillaDSP
restart. `unset <key>` returns a key to its default. The test output is ignored when `hardware.dac_present` is true.
CamillaDSP still computes all 8 channels; a final mixer picks the chosen pair onto the 2-channel ALSA device,
so the measurement includes that pair's real filters (crossover, sub delay, gating faders, limiter, dither).
Gates: speakers play only when the headphone gate is closed (Aux1 open); the `headphones` pair needs Aux2 open
(headphones plugged in or forced open by the backend).

## 3. Play and record

Volume: pick one known level and keep it for reference and test runs, e.g. CamillaDSP main volume 0 dB
(`audio.max_volume_db` caps it) and the PC's line-in gain fixed. Keep the sweep well below clipping on the
PC's input.

On the Windows PC (list devices with `ffmpeg -list_devices true -f dshow -i dummy`):
```
ffmpeg -f dshow -i audio="Line In (USB Audio)" -ar 48000 -ac 2 -c:a pcm_s24le rec.wav
```
Start the recording first (any lead-in is fine), then on the Pi:
```sh
pw-play --target <amber sink name> --volume 1.0 test.wav     # `pw-cli ls Node` / `wpctl status` for the Amber sink
```
Stop ffmpeg (q) after the file has finished plus a second of silence (the noise floor uses the last silence).

## 4. Analyse

```sh
python tools/measure/analyze.py rec.wav --plan test.json --out ref.json --plot ref.png    # reference: DSP flat/bypass
python tools/measure/analyze.py rec.wav --plan test.json --ref ref.json --out result.json --plot dev.png
```
Take the reference with the EQ bypassed / all flat (same volume, same pair) so it contains only the analog path;
with `--ref` the report adds the deviation table (DSP effect = result minus reference, both normalised to 1 kHz)
plus gain, polarity and delay deltas.

Reports: per channel the 1 kHz level (dBFS and gain), THD+N, noise floor (20 Hz-20 kHz, last silence), polarity,
crosstalk into the channel (1 kHz and worst 100 Hz-10 kHz), the 1/3-octave response (1/6-octave smoothed,
normalised to 1 kHz) and the L/R crosstalk curves.

Notes:
- The recording start is unknown, so absolute latency is not measurable. Reported instead: the click position in
  the recording, the exact inter-channel delay (R minus L, from the click), and the sweep-versus-click delay per channel.
- Clock drift is estimated from click-to-tone timing; below 100 ppm it is ignored (reported only).
- Polarity is taken from the click sign; a sweep-based value is in the JSON (`polarity_from_sweep`).
- THD+N includes noise (it is not a pure harmonic figure); the tone has ~1.4 s of analysis after 0.3 s trims.
- The analog path (HDMI audio codec, panel amp, line-in) limits THD/noise/crosstalk; the reference run shows how much.

## 5. On-Pi rig and the DSP cases (run_cases.py)

The USB CODEC (ALSA card id `CODEC`, S16_LE, 44.1/48 kHz) sits in the Pi; its line-in records the panel's test output. No PC is needed:
`run_cases.py` plays through the main chain (`pw-play --target amber_loopback`), records with
`arecord -D hw:CARD=CODEC,DEV=0 -f S16_LE -r 48000 -c 2` (always by card id), analyses and compares.

```sh
cd ~/amber
PYTHONPATH=src /tmp/amber-test-venv/bin/python tools/measure/run_cases.py --dry-run          # the plan and expected values, nothing played
PYTHONPATH=src /tmp/amber-test-venv/bin/python tools/measure/run_cases.py --only flat band3_plus6 --volume-db -35
PYTHONPATH=src /tmp/amber-test-venv/bin/python tools/measure/run_cases.py                    # all cases that fit the current test pair
```
Needs numpy/scipy/aiohttp (the test venv has them). It is audible: it sets the main volume to `--volume-db` (default -30 dB) and plays the
sweep at `--sweep-db` (default -24 dBFS) and refuses above `--max-total-db` (-40 dB sum); it also refuses in standby, when muted, with the
headphone gate closed for the speaker pair, or when the test output is not active. Everything it changes (EQ, tone, balance, bypass, output mode,
volume, mute) is restored afterwards, also on error or Ctrl-C.
Results: `~/amber/data/measure/<timestamp>/<case>.{wav,json,txt}` and `summary.json` (per channel: worst error in dB, where, 1 kHz error).
The `flat` case is the reference for the others; a `--ref .../flat.json` reuses an earlier one. sub_mono / sub_stereo need
`hardware.test_output.pair = sub`, a restart-level setting the runner never changes: they are skipped (with the command to set it) unless the pair already
matches, and then need `--ref` of a flat run on the mains pair. `analyze.py` accepts 16-bit and 24-bit WAVs at 44.1 or 48 kHz (resampled to the plan's rate);
at 16 bit the noise/THD figures are limited by the quantisation floor (about -98 dBFS), the frequency response is not.
