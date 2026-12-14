# Spike: DSP updates, extra USB outputs, LINE IN (Pi 5, 2026-12-09)

Scope: feasibility only. Nothing here is implemented. All experiments ran on the Pi
(Debian 13, kernel 6.18.65+rpt-rpi-v8, CamillaDSP 3.0.1, PipeWire 1.4.2, WirePlumber 0.5.8,
alsa-utils 1.2.14). Throwaway instances used ports 1235 to 1246 and files under /tmp; the
main chain (port 1234) was only touched by the in-place tests (section 1) and by one short
maintenance window (section 2.4). Final state was verified against a snapshot (section 7).

Hardware found: a real USB card was attached during the spike: Behringer
Burr-Brown/TI PCM2902, USB 08bb:2902, ALSA card id `CODEC` (index 2, not stable), port
`usb1/1-2`, full speed (12 Mbit/s). No audio was played into the room: the user-visible
LINE IN loopback test was NOT run (see section 6). Everything below that touched the CODEC
used digital silence on its (unconnected) LINE OUT.

## 0. Baseline and caveats

- Active config before and after: `data/generated/active.yml` (md5 db7310ec...), statefile md5
  db0292b4... (unchanged), faders main -40 dB unmuted, Aux1 0 dB, Aux2 muted, Aux3/4 0.
- The main chain journal showed pre-existing "PB: Prepare playback after buffer underrun"
  warnings on the HDMI test output about every 30 s from 15:55 to 16:37 (before this spike,
  not caused by it). None appeared during or after the spike.
- `backend` `set_config` uses `config.set_active(dict)`; the statefile `config_path` is not
  changed by it (verified, md5 constant).

## 1. In-place config updates (question 1)

Answer: yes. In CamillaDSP 3.0.1 any `set_config` whose `devices:` section is identical is
applied by rebuilding the processing pipeline in the existing processing thread. Capture and
playback devices are NOT closed or reopened, the state stays RUNNING, and faders survive.

Evidence on the MAIN instance (port 1234, backend generator `camilla_gen.render`, sampled
every 2 ms for ALSA substream state/trigger_time of the HDMI playback and the loopback capture,
plus CamillaDSP state, script /tmp/exp1.py):

| step (generator output)                          | sysfs / state events |
|--------------------------------------------------|----------------------|
| identical config                                 | none                 |
| add filter (peq1 0 -> +2 dB: new filter in pipe) | none                 |
| parameters only (peq1 gain, freq)                | none                 |
| bypass on / off (EQ filters leave / enter pipe)  | none                 |
| remove filter                                    | none                 |
| mixer + pipeline change (sub_off -> sub_mono)    | none                 |
| **positive control: chunksize 1024 -> 2048**     | CAP trigger_time changed, state STARTING, PB PREPARED -> RUNNING in ~0.13 s, state back to RUNNING after ~1.07 s; journal: "Capture device supports rate adjust", "PB: Starting playback from Prepared state" |
| set_file_path(/tmp file) + reload() (filter change) | none             |
| reload() of the same file                        | none                 |
| set_file_path(original) + reload() (restore)     | none                 |

The journal over the whole run only shows the two lines of the chunksize control (twice).
Faders after every step: main (-40, unmuted), Aux1 0, Aux2 muted, Aux3 0, Aux4 0: unchanged.

Debug log of a throwaway instance with the same 8-channel pipeline (`-l debug`, silent RawFile
capture, playback into the spare loopback direction), timings from log timestamps:

- identical config: `No changes in config.` (bin.rs:228), no pipeline rebuild.
- filter add / remove / parameter-only / bypass / mixer-pipeline change:
  `Sent changes to pipeline` then `Rebuilding pipeline.` 5 to 30 ms after the websocket
  command (typically 10 to 25 ms), nothing else. `set_active` itself returns in 6 to 12 ms.
  v3.0.1 uses the same "rebuild pipeline" path for parameter-only and topology changes; there
  is no cheaper parameter path and no behavioural difference between them.
- `set_file_path` + `reload` takes the same path (`Config file loaded successfully, send to
  controller`, rebuild after 6 to 8 ms). `set_active` and file reload are equivalent for in-place
  changes. The difference is only persistence: set_file_path rewrites the statefile config_path
  (md5 changed during the test and was restored), set_active does not.
- chunksize change: `Exit message received, sending EndOfStream` then `Restarting with new
  config` after 0.25 to 0.5 s: devices are reopened. Anything under `devices:` (chunksize,
  samplerate, formats, device names, resampler, rate adjust, queuelimit) does that.

Caveats: new filters are built fresh; a Biquad whose coefficients change has no crossfade, a
Gain filter changes abruptly (use Volume faders for click-free level moves; Volume ramps). No
audio was played so click-freeness of a rebuild was not heard. `config.active()` returns a
normalized dict that is not `==` to the dict that was sent, so "applied" cannot be detected by
comparing it; use `status` or accept the ~30 ms bound.

Consequence for the DSP screen (milestone 4): live EQ dragging via `set_active` is fine
(<= 30 ms, no device churn). Throttle to about 10 to 20 updates/s. Adding output channels or
changing an output device is a `devices:` change: plan for a ~1 s gap on the main output.

## 2. Extra USB cards driven by the shared main DSP (question 2)

### 2.1 Facts established

- `snd-aloop` on this kernel supports `timer_source` (modinfo: "Sound card name or number and
  device/subdevice number of timer to be used. Empty string for jiffies timer"). It also
  supports several cards (`index=10,11 id=Loopback,Loopback2 enable=1,1`), and per-card
  `pcm_substreams`.
- Each loopback card has two independent directions: play dev0 -> capture dev1 (the main
  chain, PipeWire to CamillaDSP) and play dev1 -> capture dev0 (free). A second card is not
  needed for bridge experiments, only for the timer-slaved variant.
- CamillaDSP 3.0.1 has exactly one `playback` device (`camilladsp --help`: playback types
  File, Stdout, Alsa; the config has a single `devices.playback`). No multi-output.
- An aloop playback side runs from its own timer even with no capture open (the throwaway
  main instance ran for minutes into an unread loopback). So an unplugged USB card (bridge
  stops reading) does not by itself stall the writer.
- WirePlumber is not involved: the repo's rule disables every `alsa_card.*`; `wpctl status`
  still shows only the Amber sink with the CODEC attached.

### 2.2 Bridge candidates (measured, USB CODEC as target, digital silence, 120 to 150 s each)

Source: throwaway "main" instance (real 8-channel pipeline, 1.6% of one core) writing
S32LE 44.1 kHz 2ch into aloop; bridge captures the other side and plays hw:CODEC (S16_LE only).

| bridge | CPU (one core) | notes |
|---|---|---|
| (a1) 2nd CamillaDSP, 44.1k -> 44.1k, rate adjust (aloop rate shift), trim+3 ms delay+TPDF dither | 0.93% | 0 warnings. Playback buffer level 388 -> 1229 frames over ~140 s then flat (rate adjust converged). |
| (a2) same, CODEC at 48k, AsyncSinc Balanced | 5.41% | log warns the async type is not needed (capture supports rate adjust); use Synchronous. |
| (a3) same, CODEC at 48k, Synchronous | 1.50% | 0 warnings. Recommended for fixed 44.1 -> 48 k. |
| (b) alsaloop `-C hw:Loopback,0,0 -P plughw:CODEC -t 60000` | 0.15% | stable: aloop capture delay 350 to 530 frames, CODEC delay ~2400 frames, no drift over 120 s. Needs `plughw` (aloop carries S32, CODEC takes S16: with plain `hw:CODEC` alsaloop fails "Sample format not available"). Conversion is truncation (no dither). RT priority failed ("Scheduler ... FAILED") without LimitRTPRIO. No per-output trim/delay/dither. |
| (c) PipeWire adapter + pw-loopback | not measured | `pw-cli create-node adapter {api.alsa.pcm.*}` failed with properties syntax errors; not worth more time since it needs a PipeWire config fragment plus WirePlumber exceptions. Judged by paper only (section 3). |

Bridge latency (estimate from ALSA `delay`): aloop capture 0.2 to 1.2k frames + chunk 1024 +
CODEC playback 1.2 to 2.5k frames = roughly 55 to 100 ms at 44.1 kHz, converging over the first
~2 minutes (CamillaDSP raises its target buffer). alsaloop: about 60 ms, steady. The main
instance's own write into the aloop leg adds the same ring (4096 frames, ~90 ms) that the HDMI/DAC
playback has, so relative to the primary the extra card lags by the bridge latency.

### 2.3 How the main instance reaches both the primary and the aloop

`timer_source` accepts a card name (`timer_source=,hw:vc4hdmi0.0.0` for the 2nd card; the
value is "[hw:]card[.dev[.sub]]", dots because commas separate card entries) and the module
loaded without error. Maintenance-window test (main chain stopped, ALSA `multi` of
`hdmi:CARD=vc4hdmi0,DEV=0` (2ch) + `hw:Loopback2,1,0` (2ch) as a 4-channel S16LE playback of
a throwaway main instance with a mixer 2 -> 4, Gain -3 dB + 5 ms Delay on the extra pair, plus
bridge (a1) to the CODEC):

- A (Loopback2 on the default jiffies timer): the main instance died within 70 ms,
  "PB: giving up after 100 write attempts". Un-slaved `multi` does not work.
- B (`timer_source=,hw:vc4hdmi0.0.0`): ran 96 s with a flat main playback buffer (4096) and
  HDMI and loopback ring delays in lockstep (3.0 to 3.9k frames); main 1.21% CPU, bridge 0.63%;
  the bridge's playback buffer level grew 490 -> 739 as its rate adjust settled (the
  card was not drifting away from the timer in that time). Then at 22:31:16 the multi write
  failed (same "giving up after 100 write attempts"), and the bridge reported "Capture device
  is stalled". Cause NOT determined (candidates: HDMI sink event, slave-link behaviour of
  `multi` when a slave xruns, unpaced RawFile source). Only one B run was done.
- Conclusion: timer_source slaving is necessary and accepted by the kernel, and worked for
  96 s, but `multi` is not proven stable. The DAC8x (real primary clock, S32LE) has to confirm it.

### 2.4 Not done / skipped

- No real audio reached the CODEC (silence only). Whether the USB card's analog output is
  clean, how it drifts over hours and how a 48k-only card sounds were not tested.
- B was not repeated; (c) was not instantiated; per-output delay was only configured, not
  verified acoustically.

### 2.5 Comparison with "one CamillaDSP per extra card from the monitor, pre-DSP"

Rejected as the user suggested: it duplicates EQ, headroom, volume, limiter and gating and
needs them kept in sync. The shared-main design keeps one config; its costs are the extra
channels in the main pipeline (cheap: measured +0.0 to 0.3% CPU) and the multi/timer risk.

## 3. LINE IN from a USB capture (question 3), on paper

The CODEC capture side (from /proc/asound/card2/stream0): S16_LE only, 2ch (and mono), ASYNC
endpoint (the card has its own clock), rates 48k, 44.1k, 32k, 22.05k, 16k, 11.025k, 8k. There
is no capture gain control (amixer shows only the playback PCM volume, -20 dB at 84%). A
USB HID interface exists (KEY_MUTE/VOLUMEUP/VOLUMEDOWN, no KEY_PLAYPAUSE, so
`inputs._scan` ignores it).

Recommended: PipeWire source plus pw-loopback into the existing Amber sink; not alsaloop.
Reason: the Amber aloop playback side has ONE substream that PipeWire owns. Another writer
would need `pcm_substreams=2` and a second aloop pair into CamillaDSP, which means a second
capture. A PipeWire source needs no kernel change, mixes with other players (so the backend
can pause them), and PipeWire resamples the ASYNC capture to the graph rate (44100) with its
own rate matching.

WirePlumber 0.5.8: `~/.config/wireplumber/wireplumber.conf.d/51-amber.conf` has one rule
`device.name = "~alsa_card.*"` -> `device.disabled = true`. Rules in `monitor.alsa.rules` are
all applied in file order and later `update-props` override earlier ones, so add a file
`53-amber-linein.conf` (sorts after 51) with a card-specific enable plus the node tweaks:

```
monitor.alsa.rules = [
  { matches = [ { device.name = "~alsa_card.usb-Burr-Brown_from_TI_USB_Audio_CODEC.*" } ]
    actions = { update-props = { device.disabled = false } } }
  # input only: never make the card an output or the default sink
  { matches = [ { node.name = "~alsa_output.usb-Burr-Brown_from_TI_USB_Audio_CODEC.*" } ]
    actions = { update-props = { node.disabled = true } } }
]
```

The match is by card name (USB cards are `alsa_card.usb-*`, HDMI `alsa_card.platform-*`, the DAC8x
a `platform-*`/`soc-*` name), so HDMI and the future DAC8x stay disabled. The rule is
generated by the backend from the saved device list (matching VID:PID plus port, section 4).
`api.alsa.path` style per-card rules would also work. Then a user unit started by the
backend only while LINE IN is the active source:
`pw-loopback --capture-props='node.target=<alsa_input node> node.passive=true' --playback-props='node.target=amber_loopback media.role=Music'`
(or `module-loopback` loaded the same way). WirePlumber must be restarted when the rule
changes. NOT tested: needs a WirePlumber restart and a real signal; the pw-cli attempt in
2.2 shows the manual route is fragile. Latency expectation: PipeWire quantum 1024 at 44.1k plus
the aloop ring: ~100 ms; fine for line-in listening, not for video.

## 4. Device identity and hot-plug (question 4)

Measured on the CODEC:

- `/proc/asound/card2/usbid` = `08bb:2902`; sysfs `idVendor`, `idProduct`, `manufacturer`,
  `product`, `bcdDevice`, `busnum`, `devpath` (=2), `speed` (=12); `serial` is EMPTY
  (iSerial 0 in the descriptor). udev `ID_SERIAL=Burr-Brown_from_TI_USB_Audio_CODEC` is just
  vendor+model, not a serial. `ID_PATH=platform-xhci-hcd.0-usb-0:2:1.0` is the physical port.
- Card id/name `CODEC` is derived from the product string (`/proc/asound/card2/id`); a second
  identical card would become `CODEC_1`. Card index 2 depends on enumeration order; address
  by name: `hw:CARD=CODEC,DEV=0` (CamillaDSP accepted `hw:CODEC`).
- Stable identity key: `usb:<VID>:<PID>:<serial>` when a serial exists, else
  `usb:<VID>:<PID>@<ID_PATH or sysfs port path 1-2>`. Without a serial, two identical cards
  are only distinguishable by port; moving a card to another port looks like a new device (the
  UI should offer "reassign"). With a serial, port moves are harmless.
- Capabilities (rates, formats, channels, endpoint sync type) parse from
  `/proc/asound/cardN/stream0` (playback and capture sections, one block per altset); keep
  the union of rates per format. Open by probing `aplay --dump-hw-params` only if stream0 is
  empty. Both worked as user `mikael`.
- Permissions: `mikael` is in audio, input, bluetooth, so reading `/proc/asound`,
  `/sys/class/sound`, sysfs USB attributes and `/dev/snd/*` (root:audio, ACL) all worked, and
  `udevadm info` works. The backend unit has `SupplementaryGroups=audio input bluetooth`.
- Hot-plug: `pyudev` is NOT in the venv (`include-system-site-packages = false`); apt has
  python3-pyudev 0.24.3 (pure python over libudev) and pip would also work. Two stdlib routes
  were verified as `mikael`: `udevadm monitor --udev --subsystem-match=sound` (subprocess,
  line parsing) and a raw `AF_NETLINK`/`NETLINK_KOBJECT_UEVENT` socket bound to group 2
  (udev events) without root. Recommendation: add pyudev to deps/requirements.txt for hot-plug
  events, and ALSO rescan `/proc/asound/cards` every few seconds (like `inputs._scan`) as a
  fallback so a missed event never leaves a stale list.

## 5. Recommended architecture

One main CamillaDSP instance renders every logical output. Extra USB cards leave through
timer-slaved loopback legs and thin resampling bridges. LINE IN is a PipeWire source into Amber.

```
 players (Chromium, mpv, MPD, Bluetooth, Soloist) --> PipeWire sink "Amber" (aloop hw:Loopback,0)
 LINE IN: USB capture (alsa_input, WirePlumber rule 53) --> pw-loopback --> same sink
                                                                      |
                                              hw:Loopback,1 (capture, S32LE, 44.1k)
                                                                      v
   MAIN CamillaDSP (:1234)  preamp, EQ, Volume fader, limiter, per-output trim/delay/gate
        mixer: 2 -> 8 (DAC8x) + 2 per extra card (ch 8,9; 10,11; ...)
        playback: ALSA `multi` PCM  (4 slaves max with 2 extra cards)
            slave a: DAC8x (or hdmi test output)       8ch S32LE  <- the clock master
            slave b: hw:Loopback2,1,N  (2 ch per card, S32LE)  <- Loopback2 has timer_source=<primary card>
                                         |  (substream N per extra card)
                                         v
   bridge N  (CamillaDSP :124N or alsaloop)   capture hw:Loopback2,0,N
        rate adjust (aloop shift), Synchronous resampler only if the card cannot do 44.1k
        S32 -> card format (S16_LE for the CODEC) with TPDF dither
        playback hw:CARD=<id>,DEV=0
```

Modules: `snd-aloop index=10,11 id=Loopback,Loopback2 enable=1,1 pcm_substreams=1,<extra cards>
timer_source=,hw:<primary card name>.0.0`. The primary card name is a build-time constant
(`sndrpihifiberry` for the DAC8x), so the options file in `system/etc/modprobe.d/` can carry it;
without the DAC (test output) it is `vc4hdmi0`. The multi PCM is defined in a generated
`/etc/alsa/conf.d/` file or passed through the CamillaDSP unit's `ALSA_CONFIG_PATH`.

Per-device rate and format:

- Main runs at the fixed project rate (44.1k by default). Every aloop leg carries main rate,
  S32LE. Cards that support the main rate: bridge a1 (0.9% CPU, rate adjust only).
- Card supports only 48k (or only a rate unrelated to the main rate): the bridge adds a
  `Synchronous` resampler (1.5% CPU for 44.1 -> 48; do not use AsyncSinc, 5.4%). Pick
  the card rate from stream0: prefer the main rate, else the lowest listed rate above it,
  else the highest listed.
- Card supports only S16_LE (the CODEC): bridge plays S16LE with Dither Flat/TPDF 16 bit.
  24-bit cards: S24_3LE/S32LE with no dither.
- Mono-only or odd channel counts: bridge channel mapping in its own mixer.

Per-output trim, delay, mute inside the MAIN config (no extra instances):

- In `camilla_gen.render`, each logical output pair gets a step
  `Filter channels [ch...] names [out_<id>_trim, out_<id>_delay, out_<id>_mute, ...]`:
  `Gain` (trim, with its `mute` parameter for the mute), `Delay` (ms). These are
  filter parameter changes, applied in place in 10 to 30 ms (section 1), no device reopen.
- Gain filter changes are abrupt (no ramp): per-output mute can click. Faders are limited
  (Main + Aux1..4, Aux1..3 are used by the repo). Use Aux4 as a shared ramped "extra outputs
  gate" and plain Gain.mute for per-output mute; or mute with a short pre-fade: set the
  volume to the floor via the gate, then set mute.
- Compensate for bridge latency: the extra card lags the primary by the bridge latency
  (about 60 to 100 ms). Add that as a Delay on the PRIMARY channels (adds latency to
  everything, so keep it as small as the largest extra latency, and expose it as the "room
  sync" delay with a measured value per bridge type: alsaloop about 60 ms, stable; CamillaDSP
  bridge 55 to 100 ms, converging in 2 minutes).
- Adding or removing an output (a card appears) changes channel count in `devices.playback`,
  so it is a ~1 s gap on the main output. Pre-provision channels for the configured cards
  and keep the multi PCM always present: a missing card then only affects its bridge.

Failure modes:

- Card unplugged mid-play: the bridge's playback fails, the bridge process stops reading the
  loopback. The aloop playback side runs from its timer regardless (measured: the main
  stand-in ran for minutes with no reader), so the main output and the other cards continue.
  Backend: watch hot-plug, mark the output "disconnected", run bridge units with
  `Restart=on-failure` and a udev/ pyudev-triggered restart when the card returns.
  NOT verified with a real unplug.
- Card supports only 48k: handled by the Synchronous resampler variant, see above.
- Primary card (DAC8x) disappears or its multi slave errors: the whole main output stops.
  Observed once in test B (cause unknown). The backend must treat "main playback error" as
  fatal for the chain, restart camilladsp and report it.
- `multi` not stable: fallback architecture (no code change in the backend model): main
  plays ONLY into a fabric loopback with all channels, and one output CamillaDSP per
  device (including the DAC8x) bridges from it with rate adjust. Costs about one more
  buffer of latency (60 to 100 ms) on the DAC path and one more process, but removes `multi`
  and `timer_source`. Choose it if the DAC8x run shows the multi errors again.
- LINE IN card unplugged: the pw-loopback source goes away; the backend returns to the
  previous source.

## 6. Needs a real USB card or the DAC8x to verify

1. `multi` + `timer_source` against the DAC8x as primary: at least 30 min with real
   program material, count xruns, watch bridge buffer level drift, repeat test B.
2. Hot unplug/replug of the CODEC while playing (bridge restart time, main unaffected).
3. Acoustic checks: bridge output through the CODEC LINE OUT, delay trim alignment against
   the primary, click-freeness of Gain/Delay updates and of mute.
4. A card that only does 48k and a 24-bit card (the CODEC is 16-bit/44.1k/48k only).
5. LINE IN end to end (WirePlumber rule, pw-loopback, latency, level, ASYNC clock behaviour).
   This was NOT run in this spike: the tone playback needed for the analog loop (Pi panel
   headphone out -> CODEC LINE IN) was refused by the permission system, so capture
   through the real loop is untested. The capture hardware facts in section 3 are from stream0.
6. Re-measure CPU with real 8ch material (the stand-in main is 1.6% on silence).

## 7. Restoring the Pi (proof)

Snapshot before (`/tmp/spike/snap-before.txt`) vs after the maintenance window (same script):
snd-aloop `index=10 id=Loopback pcm_substreams=1 timer_source=(null)` identical (also in
`/etc/modprobe.d/amber-aloop.conf`, unchanged); cards 0,1,2(CODEC),10 identical; camilladsp,
amber-backend, bluetooth, pipewire, wireplumber, pipewire-pulse, amber-soloist, mpd active;
statefile md5 and active.yml md5 identical; CamillaDSP state RUNNING, file_path
`data/generated/active.yml`, `config.active()` equal to the baseline, faders identical
(main -40, Aux2 muted); `wpctl` shows only Amber; backend volume -40 dB speakers. Only
difference: the backend's `spotify.online` flag was `None` just after the restart (it
flapped between null and true before the spike too). Backend journal: no warnings; camilladsp
journal after restart: three info lines. Throwaway /tmp files were removed.

## 8. Notes for `tools/measure` (new on-Pi rig)

The panel analog out -> Behringer LINE IN loop replaces recording on the Windows PC.

- Record on the Pi with the card ID, never the index:
  `arecord -D hw:CARD=CODEC,DEV=0 -f S16_LE -r 48000 -c 2 -t wav rec.wav`
  (indexes shift with hot-plug; 44100 also works; capture is 16 bit only, so the noise
  floor / dynamic range measured is limited to about 90 dB, unlike the 24-bit PC rig).
  `README` step 3 and `analyze.py` must accept 16-bit input and 48k or 44.1k.
- The card must be open for the whole sweep: start arecord first, then play with the
  existing generator, stop arecord after the tail of silence. The CODEC capture is ASYNC (its own
  clock), the Pi's HDMI playback runs from the HDMI clock: a tiny ppm offset exists, fine for
  a sweep but include it when comparing absolute frequency; the inter-channel delay
  measurement is unaffected.
- No capture gain control exists: pick the generator level so the loop does not clip; check
  the peak in `analyze.py` output (the panel's output level at -40 dB main volume is unknown;
  verify once with a quiet tone).
- Do not let the measurement stop the main chain: arecord is read-only on the CODEC; the
  CODEC has no PipeWire node (WirePlumber keeps it disabled) so there is no conflict.

## 9. Step 3 evidence: `multi` + timer_source versus the loopback fabric (Pi 5, 2026-12-10)

Question: can the main CamillaDSP write the primary output and a loopback leg in one ALSA `multi` device (section 2.3 test B failed after
96 s, cause unknown), and if so, can a bridge follow its card's clock? Setup for everything below: throwaway CamillaDSP instances (ports 1236 to
1240, not the main chain) during a maintenance window (backend and main chain stopped, snd-aloop reloaded as `index=10,11,12 ...
pcm_substreams=1,4,4 timer_source=,hw:vc4hdmi0.0.0`: card 11 `Loopback2` follows the HDMI card, card 12 `Loopback3` has the default jiffies
timer). Source: `noise.py | aplay` into `hw:Loopback,0,0` (about -70 dBFS noise, paced like PipeWire), so the throwaway main captured a real
loopback with rate adjust, 44.1 kHz, chunksize 1024, queuelimit 4. Sampled every 2 s from `/proc/asound/.../status`.

### 9.1 Run A: `multi` of `hdmi:CARD=vc4hdmi0,DEV=0` + `hw:Loopback2,1,0` (timer slaved to the HDMI card), 4 ch S16LE

- 23:53 to 00:27 (34 min, 1000+ samples): every stream RUNNING in every sample, no warning or error in the main or the bridge log, main
  1.3 % CPU, bridge 0.8 %. The 96 s failure of section 2.3 did not reproduce. Extra stress at minute 20: 4 busy loops for 60 s and two
  `swaymsg output HDMI-A-1 power off/on` cycles (the HDMI audio link blinks): no effect.
- Period/buffer alignment (`hw_params`): HDMI period 512 / buffer 4096 (IEC958 subframes), the loopback slave 512 / 4096 S16_LE, the bridge's
  capture side 512 / 4096. `multi` forces one period and buffer on all slaves, and a timer-slaved loopback only advances when its period is the
  timer's. A leg opened standalone with its own period (an `aplay` with a 22052-frame buffer on `hw:Loopback2,0,2`) never advances (hw_ptr stays 0,
  endless underruns) although the HDMI timer runs. Without timer_source the loopback runs from jiffies and drifts against HDMI at once ("giving up
  after 100 write attempts" in 70 ms, section 2.3 test A). So the multi works when its slaves share period and clock, which `multi` + timer_source
  gives.
- Cause of the spike's failure: not reproduced. Timing evidence: the journal shows `camilladsp.service` restarted at 22:31:28, 12 s after the
  failure (22:31:16), i.e. at the end of the spike's maintenance window, so the stand-in main most likely died in the window's own teardown. Not
  proven.
- BUT the bridge cannot follow its card: the CODEC playback delay climbed from 2.1k to 4.5k frames over 28 min (about +35 ppm of clock offset
  between the HDMI/loopback clock and the USB frame clock), CamillaDSP's `rate_adjust` sat at its limit 0.995 and aloop's `PCM Rate Shift` control
  read 100502 (its maximum) without any effect. Direct test of the control (a reader counting frames per second for 10 s per setting):

  | leg | shift 100000 | 105000 | 95000 |
  |---|---|---|---|
  | timer-slaved (`Loopback2`, timer_source set) | 44083 | 44134 | 44134 (no effect) |
  | jiffies (`Loopback3`) | 43589 | 41898 | 46347 (works) |

  `timer_source` makes aloop ignore its rate shift, the one thing a rate-adjusting bridge relies on. Forcing CamillaDSP to resample instead failed:
  it still detects rate-adjust support through an ALSA alias (`Capture device supports rate adjust`). Fixed ratio resampling cannot absorb 35 ppm.
  An alsaloop bridge was not tried. Conclusion: `multi` + timer_source is stable, but its extra outputs would drift; rejected.

### 9.2 Run B and F: the fabric (every channel into jiffies loopback legs, a bridge per leg)

- B (23:53 to 00:28, 35 min): a `multi` of two slaves of the SAME jiffies loopback card (`hw:Loopback3,1,0` and `,1,1`), two readers. The two
  slaves' hw_ptrs stayed within +-300 frames (one period) of each other for the whole run, no warning.
- F (00:28 to 07:03, 6 h 35 min, 11777 samples): the same main writing both legs, bridge 1 = leg 0 to the HDMI test output
  (`hdmi:CARD=vc4hdmi0,DEV=0`, S16LE), bridge 2 = leg 1 to the CODEC (S16LE), both with rate adjust and TPDF dither. Bridges: 0 warnings, every
  bridge stream RUNNING in all but the very first sample. Their rate adjust converged and stayed (about 0.99998 to 1.00014), buffer levels
  800 to 1100 frames, 12 % load of one core each as seen by CamillaDSP, CODEC playback delay mean 2196 frames (quarters 2198 / 2191 / 2202 /
  2192: flat, no creep), HDMI 1528 (flat). So rate shift on a jiffies leg works for hours.
- Latency of the fabric against playing to the HDMI card directly (ALSA delays, mean frames at 44.1 kHz): leg 1404 to 1622, bridge capture
  side 690, one CamillaDSP chunk 1024, card 1528 (HDMI) or 2196 (CODEC). Direct path about 1200 frames; fabric primary about 4650 frames, so
  the extra latency on the primary is about 3400 frames = 78 ms (the mains lag the video by that much while extras run; direct playback is
  unchanged without extras). The CODEC lags the primary by (2196 - 1528) = 668 frames = about 15 ms: the default of `outputs.bridge_latency_ms`.
- Not clean: the throwaway main logged 127 `PB: Prepare playback after buffer underrun` in F (about one per 3 min, evenly spread), none in the
  35 minutes of B before the bridges started. Cause not established (candidates: the python noise feeder, no real-time priority on the throwaway
  instance, the bridges' rate shift on the cable). The real main under the real unit (`Nice=-10`, RT) is measured in the deploy soak below
  (section 10).

### 9.3 Decision

Fabric. With extras mapped to a connected card the main instance writes ALL channels into one `multi` of legs of the free-running loopback card
`Loopback2` (leg 0 = the primary's channels, 1.. = one stereo leg per extra card), and a CamillaDSP bridge per leg (the primary's included)
plays it on its card. No `timer_source`, no `multi` against hardware. The switch costs one device reopen (about 1 s, muted) and happens only
while an extra output is mapped to a connected card; without extras the main plays straight to the primary exactly as before. The price is about
78 ms of extra latency on all outputs while extras run and the primary depending on its bridge process for as long as extras run.

## 10. Deployed fabric: verification on the Pi (2026-12-10)

Deploy of `d6064af` (then `4f6987c`, `b0ba355`): 670 tests passed, 1 skipped on the Pi. With no extras mapped `data/generated/active.yml` stayed
byte-identical (md5 `db7310ec...`, playback `hdmi:CARD=vc4hdmi0,DEV=0`), `snd-aloop` came up with `index=10,11 id=Loopback,Loopback2 pcm_substreams=1,5`
(card 10 unchanged), no bridge unit ran. The second deploy found the module already right and did not reload it (a Y/N readback bug in the
convergence check was fixed in `b0ba355`).

Mapping `rear` = CODEC (`outputs.set_extra`): main renders `amber_multi_2_1` (4 channels: HDMI test pair + the CODEC pair), two bridges start
(`alsa-sndrpihifiberry`, `usb-08bb-2902-usb1-1-2`), both `running`, S16LE, 44100, no resampler.

Soak: 23 min, main volume -40 dB, **silence** (no player running, so the legs carried digital zeros; nothing audible, no quiet-material test).
- Both cards `RUNNING`, hw_ptr advancing throughout (HDMI and CODEC within ~1.7k frames of each other).
- Bridges: 0 xruns, 0 restarts, 0 journal warnings. Buffer levels flat (HDMI bridge 1009-1236, CODEC 915-1161; no creep, the 35 ppm drift of the
  `timer_source` variant is gone), rate_adjust 0.99988-1.00007.
- CPU: main CamillaDSP 2.2 %, bridges 1.0 % and 0.7 % of one core; bridge `load` 0.02.

**Open finding: the main instance underruns on its playback about once every 3-4 minutes** (`PB: Prepare playback after buffer underrun`; 6 in 23
min, with SCHED_OTHER; 3 in 9 min after forcing SCHED_FIFO 40 on all threads of all three processes, so it is not scheduling latency). Without
extras the same Pi had none over the 6 h it ran idle on Dec 9 after start-up (only a start-up burst, 15:47 to 16:36). Same rate as the throwaway
fabric (127 in 6.5 h). CamillaDSP recovers by itself in one period; the bridges never saw it. It is inherent to the main's capture
(`Loopback`, jiffies) and playback (`Loopback2`, jiffies) being two free-running timers; whether it is audible with music playing, and whether a
larger main chunk/queue or `Loopback2` period removes it, still has to be listened for and measured. Extras are therefore opt-in per mapping, and
the master switch `outputs.extra_enabled` turns the fabric off completely.

Unplug (simulated by `systemctl stop` of the CODEC bridge, not a real unplug): its state went to `error`, the primary bridge and the main kept
running, and the manager restarted the unit after 3 polls (~12 s; this case, a unit stopped from outside, was added in `4f6987c`). With a real
unplug the hot-plug scan stops that bridge and drops the block at the next idle moment.

`outputs.remove_extra rear`: the main went back to the direct HDMI output, both bridge units stopped, `active.yml` md5 back to `db7310ec...`.

## 11. The main's playback underruns: cause, fix and soak (Pi 5, 2026-12-10)

Problem (section 10): with an extra output mapped the main logged `PB: Prepare playback after buffer underrun` about every 3-4 min.

### 11.1 Cause

The legs of the first fabric were independent loopback cables of `Loopback2` (each its own jiffies timer), written by ONE `multi` in lockstep,
and each bridge shifted ITS cable with `PCM Rate Shift`. Sampling `/proc/asound/card11/pcm1p/sub{0,1}/status` every 2 s (harness: stop backend,
restart main + bridges with the real units, noise at -50 dBFS through PipeWire into `amber_loopback`, main muted/-40 dB, so about -90 dBFS at the
outputs, nothing audible; CODEC line out unconnected):
- Baseline (15 min, unchanged deploy config): 3 main underruns (08:21:33, 08:24:12, 08:25:43). The playback `hw_ptr` of leg 1 minus leg 0 wandered by
  hundreds of frames and followed the bridges' rate adjust: between t=470 s and 502 s the difference went from -530 to -911 frames (-12 frames/s)
  while the bridges' rate adjust differed by about 260 ppm (0.99973 vs 1.00002, 44100 * 0.00026 = 11.5 frames/s). At t=503 s the difference snapped
  to -7: the underrun (08:21:33) re-synchronised both legs. So the rate shift set on the bridge's capture side moves the cable's PLAYBACK side
  too, `multi` has to keep the slaves in lockstep, and the leg that drains faster runs dry. Larger chunk / target level only delay it.
- Even with every rate shift at 100000 (verified with `amixer`) two legs drift against each other by 1-2 frames/s (stdin variant below:
  l0 44096.8 vs l1 44095.4 frames/s per 2 min window): independent cables of one card are not locked, so ANY multi of two cables underruns
  eventually.
- Not the cause: chunk size / target level / queue (not needed once the legs share one cable), `multi` itself (a 2-slave multi over ONE cable
  would be fine, the problem is the cables), `timer_source` (not tried: it disables the rate shift, so the extras would need the resampler anyway).

### 11.2 Candidates (15 min each, noise -50 dBFS, main muted/-40 dB, rate shifts reset before every window)

| variant | main underruns | notes |
|---|---|---|
| fabric as deployed (multi of 2 cables, rate shift) | 3 in 15 min | legs diverge, see 11.1 |
| multi of 2 cables, bridges via `arecord | camilladsp` stdin + AsyncSinc Balanced (rate shift unused) | 1 in 15 min (08:51:02) | legs still drift 1-2 frames/s; bridges 3.4 % CPU each |
| ONE 4-channel cable (no multi), bridges read it through `dsnoop` + `route` + arecord, AsyncSinc Balanced | 0 in 15 min | bridges 3.5 % / 3.1 % of a core, main 2.2 % |
| dsnoop capture straight into CamillaDSP's ALSA capture | not usable | CamillaDSP still finds `PCM Rate Shift` through the PCM info (it takes the card from `pcm.info()`), still shifts, and gets short reads |

Why stdin: CamillaDSP v3 uses the ALSA rate shift whenever the capture PCM reports a card with that control, and only falls back to driving an
async resampler when it has none (source `alsadevice.rs`); a pipe has none. CamillaDSP exits 0 at the end of stdin, the unit's shell exits 1 so
systemd restarts it.

Not tried: `timer_source` slaving (primary card as clock master, bit-exact primary leg). It needs a module reload per primary card and the
extras still need the async resampler path above, so it is a refinement for later, not part of this fix. Main-side rate adjust on the playback
side does not exist in CamillaDSP (capture side only).

### 11.3 The fix (commits 4a95c64, c38f4e7, 860efd1, b36f38b)

`camilla_gen.multi_asound`: the main plays ONE loopback subdevice (`hw:Loopback2,1,0`, P + 2K channels, alias `amber_multi_<P>_<K>`); bridges
read `hw:Loopback2,0,0` through a `dsnoop` and a `route` PCM per leg (`amber_multi_leg_<P>_<K>_<leg>_<rate>_<fmt>`; a dsnoop slave is fixed, hence
one set per audio.sample_rate and S16/S32). Bridge config: `Stdin` capture, `AsyncSinc` `Balanced` resampler always on with `enable_rate_adjust`;
unit `ExecStart` = `arecord ... | camilladsp`. The loopback rate shift is never used. The module options are unchanged (no reload). Two follow-ups
found while deploying: the manager parsed the port from the whole .env (now by key), and a unit already running when the manager first syncs
(the installer restarts units with the previous files) is now restarted instead of started. Third, see 11.4.

The primary (mains) leg IS resampled (AsyncSinc Balanced, ratio about 0.9999 to 1.0002) in its bridge while extras run, not only the extra cards;
without extras the main still plays straight to the primary, bit exact, byte-identical `active.yml`. Quality/CPU of the other profiles was not
measured (Balanced costs about 3.5 % of one core per bridge).

### 11.4 Soak on the deployed units (rear = CODEC, main -40 dB, noise -50 dBFS, nothing audible)

- 09:37 to 10:53 (two soaks of 32 min and 34 min, a bridge restart between them): 0 main underruns in 76 min (`journalctl -u camilladsp`).
  Before: 3 in 15 min (6 in 23 min in section 10).
- Main buffer level 1022 (890-1220), main rate adjust 0.99986-1.00003, load 1.35 %; main CPU 2.2 % of a core.
- Bridges: HDMI (primary) level 1034 (566-1989), rate adjust 0.9995-1.00024, 3.5 % CPU; CODEC level 1046 (759-1551), rate adjust 0.99974-1.00012,
  3.2 % CPU; arecord 0.4 % each. Leg fill in the loopback 1596 frames.
- NOT clean: the HDMI bridge underran 27+ times in the first soak starting at about 19 min (09:57): its resampler ratio ran away to 0.9989
  and never came back until the unit was restarted (the CODEC bridge and the main were fine). It did not recur in the second soak (34 min, only 2
  underruns during the first 3 min after the restart). Cause unknown (one-off disturbance, possibly the parallel test run on the Pi). Mitigation
  (b36f38b): the bridge manager restarts a bridge that underruns 3 times within 60 s. A longer soak with the real panel/AVR would be wise.
- Latency: CODEC playback delay 2209 frames vs HDMI 1549 (mean), lag 660 frames = 15 ms, so `outputs.bridge_latency_ms` stays 15. Added latency
  against playing to the card directly: leg fill 1596 + bridge capture side (dsnoop/arecord/pipe, not measured separately, assumed about the 690 of
  section 9) + one chunk 1024 + resampler (about 100) + card 1549, against about 1200 direct: roughly 80 ms, the same as section 9.2's 78 ms
  (an estimate, not a new end-to-end measurement).
- `outputs.remove_extra rear`: direct HDMI output again, both bridge units stopped, `active.yml` md5 `db7310ec1e4d0a52cc7c8f4202f819eb`.

## 12. Real playback soak, main real-time priority, clock master, latency (Pi 5, 2026-12-13/14)

Pi at `cab0e22`, bench: primary = the HDMI test output (no DAC8x), extra1 = the CODEC (`usb:08bb:2902@usb1/1-2`), bridges `alsa-sndrpihifiberry`
(the primary's, to HDMI) and `usb-08bb-2902-usb1-1-2`. Source: MPD playing the NAS playlist (DLNA `ilmare`, 21 mp3 tracks, repeat on) through
PipeWire, main volume -40 dB (the user's own setting; nothing louder). Sampler `tools/measure/bridge_soak.py` (CamillaDSP websocket of every
instance every 5 s: processing load, buffer level, rate adjust, CPU %, scheduling class), underruns counted from `journalctl -u camilladsp -u
'amber-bridge@*'` over the exact window, PipeWire from `pw-top` ERR (start/end) and the user journal. Every run was started after the chain had
played for at least a minute. The user's settings (`settings.json` content, `active.yml` md5 `e8157452...`, volume -40, source spotify, display off)
were restored afterwards; MPD playlist untouched.

Correction to an older reading: CamillaDSP's "processing load" of 0.8-1.2 is a PERCENT of the chunk time (it matches the 1.3-2 % CPU), not 0.8-1.2 of the
available time. The main is lightly loaded.

### 12.1 Underruns during real playback

| run | window | main CamillaDSP | primary (HDMI) bridge | CODEC bridge | PipeWire |
|---|---|---|---|---|---|
| A extras ON (extra1 mapped), music | 22:43:08 - 23:09:09 (26 min) | 0 | **14**, first 23:00:23, then every 30-60 s: 23:01:24, :02:14, :02:56, :03:31, :04:11, :04:54, :05:32, :06:06, :06:36, :07:02, :07:56, :08:22, :08:52 | 0 | 0 (ERR 0, no journal entries) |
| B extras OFF (main plays HDMI directly), music | 23:09:52 - 23:35:53 (26 min) | 0 | - | - | 0 |
| F extras ON, the four 5-min cases of 12.2 | 23:39 - 23:59 | 0 | 3 (all in the last 5 min, after 23:54, main already FIFO) | 0 | - |

Run A before 23:00: bridges clean for 17 min. Then the primary bridge's resampler ratio walks away (rate adjust 0.9999 -> 0.9993 and stays
there, level swinging 585-1631 frames around a 1024 target) and it underruns every 26-61 s, which is audible as a dropout on the MAINS. The
manager's restart rule (`XRUN_RESTART` = 3 underruns in 60 s, `bridges.py`) did NOT restart it: no `restarting it` line in the backend journal
(only the 23:09:44 stop when I removed the extra). By the code it should have fired where 3 underruns fell within 56 s (23:07:56, 08:22, 08:52), but that
window is so tight that the poll every 5 s (`POLL_S` in `bridges.py`) plus journalctl time can miss it, and the other gaps are wider. Not explained further: the rule is marginal
for 26-61 s gaps (an "N in 5 min" rule would catch them). This is the third occurrence (the same bench produced
27 on 2026-12-10 at about 19 min), always on the primary/HDMI bridge, never on the CODEC one, never with extras off. It starts 11-20 min after the
bridges start. Not NTP (kernel clock frequency -3.8 ppm, `timesyncd` log empty), not PipeWire (ERR 0). CPU (mean over run A): main 2.0 %, primary
bridge 3.4 %, CODEC bridge 3.0 % of one core; main load 1.15 % (max 1.96); buffer levels main 894-1155, CODEC bridge 649-1598.
With the DAC8x as primary (I2S, not HDMI) this may not happen; not testable on the bench. Decision for the user: until the DAC8x exists, a bench
with extras on and the HDMI test output as primary will drop out on the mains after about 17 minutes.

### 12.2 Main CamillaDSP as SCHED_FIFO 40 (extras on, music, 5 min each; harness `chrt -f -a -p 40` on the live main, 8 busy `while :` loops at nice 0 on the 4 cores, `/proc/<pid>/task/*/schedstat` summed over all threads: field 1 = run ns, field 2 = run-queue wait ns, field 3 = number of time slices; per slice = wait delta / slices delta; harness `tools/measure/rt_sched.sh LABEL SECONDS LOADERS`, run on the Pi as `/tmp/ib/rt.sh`)

| case | main underruns | CPU run time | run-queue wait total | per slice |
|---|---|---|---|---|
| SCHED_OTHER nice -10, idle | 0 | 5.96 s | 1.67 s | 35 us |
| SCHED_OTHER nice -10, 8 busy loops | 0 | 6.21 s | 5.37 s | 63 us |
| SCHED_FIFO 40, 8 busy loops | 0 | 6.64 s | 0.006 s | 0 us |
| SCHED_FIFO 40, idle | 0 | 5.83 s | 0.005 s | 0 us |

(23:39 - 23:59.) Real-time priority removes the scheduling wait completely, but the MAIN never underran in any of the four cases, even with 8 busy loops at nice -10 (the 3 underruns of row F are the primary BRIDGE's, after
23:54, FIFO main did not prevent them: that is the run-A failure of 12.1), so this is
margin against future load (backend, Chromium, an update or test run on the Pi) and not a fix for an observed underrun; the main never underran in
A or B either. Cost: none measurable (the main uses 2 % of a core; the kernel RT throttle 950000/1000000 us bounds a runaway). Implemented:
`camilladsp.service` gets `CPUSchedulingPolicy=fifo`, `CPUSchedulingPriority=40` (same as the bridges), test
`test_main_and_bridge_units_run_realtime_fifo`. Deploying restarts camilladsp once (unit file changed).

### 12.3 Primary as clock master, lighter resampler

Tried on the Pi (maintenance windows with snd-aloop reloaded `timer_source=,hw:vc4hdmi0.0.0` for Loopback2, `/etc/modprobe.d` untouched,
original parameters restored after each; the throwaway units on ports 1236/1237 and a temporary `/etc/alsa/conf.d/61-ib.conf`, removed):

1. **Bridged primary as the clock master (the HANDOVER idea): deadlock.** Loopback2 timer-slaved to the HDMI card, the primary bridge reading leg 0
   with no resampler and no rate adjust (hand-edited yml via a unit drop-in). 00:01 - 00:02: both bridges `PREPARED`, HDMI card never started,
   the main blocked in its Loopback2 write (buffer level 0). The HDMI card only starts when the bridge writes to it, and the bridge only gets data when
   the HDMI timer ticks. It would need the primary bridge to start its card with silence first (not what CamillaDSP does with a stdin capture). Not
   pursued; back on the original options at 00:03 (about 2 min of silence, music resumed).
2. **Primary written directly by the main in a `multi`, only the extras bridged** (`ib_multi` = `hdmi:CARD=vc4hdmi0,DEV=0` + `hw:Loopback2,1,0`, the
   timer-slaved leg read by the CODEC bridge with the normal stdin + AsyncSinc Balanced; section 9.1's arrangement now that nothing uses the rate
   shift; main FIFO 40, volume -40 dB as a Gain filter). 00:06:33 - 00:46:36 (40 min, music): clean for 11 min (started 00:06:33), then the MAIN underran 15 times
   (00:17:58, 00:20:08, 00:21:28, 00:22:21, 00:23:07, 00:24:02, 00:24:46, 00:26:07, 00:39:28, 00:41:28, 00:42:27, 00:43:15, 00:44:07, 00:45:07, 00:45:57) and the throwaway CODEC bridge once (00:39:35; that is the transient unit `ib-bridge`, whose camilladsp logs under its `sh` pid 173222, so `journalctl -u 'amber-bridge@*'` correctly shows nothing for it); the CODEC
   bridge's ratio swung to 1.0007 (level 22 at 00:18:34). Delays: HDMI 1180 frames, CODEC 2100. So the mains stay exact in principle but the whole
   arrangement misbehaves from the same 11-20 min point as run A, which suggests (hypothesis, not measured: e.g. the HDMI audio clock, which derives from the display's pixel clock) the HDMI card/clock rather
   than the resampler or the fabric. Not implementable on this evidence, and it would also need the installer to set
   `timer_source` per primary card and reload snd-aloop whenever the primary changes, and the multi PCM to depend on the primary's device name.
3. **Lighter resampler.** (`tools/measure/resampler_cpu.py`, one run of 6 x 40 s on 2026-12-14 shortly after the 12.3 case 2 run, real chain playing meanwhile.) CPU of one CamillaDSP stdin bridge with a paced stereo 44.1 kHz feed (percent of one core, includes about 0.7 % base):
   AsyncSinc VeryFast 1.26, Fast 1.63, Balanced 2.40, Accurate 4.72, AsyncPoly Cubic 0.80, no resampler 0.69. Balanced costs about 1.7 % of a core per
   bridge, Fast would save 0.8 %. Not worth a quality change, and the runaway in 12.1 is not a CPU problem. Kept at Balanced.

Recommendation: keep the fabric as it is. Bit-exact mains while extras run needs the DAC8x to be tested as the primary (an I2S card has its own,
steady clock; the HDMI bench card may be the reason for the 17 minute dropouts). Next steps once it is attached: repeat run A for 60 min with the
DAC8x as primary; if the primary bridge is clean there, the extra latency (12.4) is the only price left. If an HDMI primary matters, a periodic
restart of a bridge whose rate adjust leaves 0.999-1.001, or a restart rule on "N underruns in 5 min", would hide the symptom; neither is done.

### 12.4 Latency and the mains-vs-extra offset

Click method (`tools/measure/click_latency.py`: `arecord` on the UCA, a 4 ms 2 kHz burst through `pw-play`, onset in the recording, N repeats; only
differences between configurations are meaningful because process start-up times are included) could NOT be run: with main volume -40, -30 and
-24 dB (music and 0 dBFS bursts) the UCA recording is silent (peak 3 to 8 LSB of 32768, the same as with the player paused, noise std 1.7 LSB, no
50 Hz hum), whereas the 2026-12-09 rig saw the sweep at -53 dBFS and a hum floor of -70 dBFS (tools/measure/RESULTS.md). The loop is open: the
cable panel headphone out -> Behringer UCA LINE IN is not connected or the panel's headphone out is off. Please check that cable (3.5 mm from the
panel's headphone jack into the UCA's LINE IN) and I can run the click measurement; louder levels were not tried (quiet rule).

What the wiring allows even with the cable back: the click goes through the primary (HDMI -> panel -> headphone out) only. The offset to the CODEC
would need its LINE OUT recorded as well; the UCA has one stereo input, so this needs a second capture (a second card) or a Y/mix cable (CODEC
LINE OUT left -> input left, panel out right -> input right). That cable change was not made.

ALSA delay readings (`/proc/asound/cardN/pcm0p/sub0/status`, frames at 44.1 kHz, mean of samples every 10 s):

| topology | HDMI | CODEC | CODEC minus HDMI |
|---|---|---|---|
| extras on (deployed fabric), 00:57 - 00:59, music | 1733 | 2213 | 480 frames = 10.9 ms |
| extras off (main to HDMI directly), music | 1797 | - | - |
| 12.3 case 2 (multi, HDMI direct), 40 min | 1180 | 2100 | 920 frames = 20.9 ms |
| section 9.2 / 11.4 (earlier, fabric) | 1528 / 1549 | 2196 / 2209 | 668 / 660 frames = 15 ms |

So the card-level lag of the CODEC behind the primary was 11-15 ms in the deployed fabric (it varies by a few ms between starts: the card delay
includes the bridge's buffer, 600-1600 frames) and the default `outputs.bridge_latency_ms` of 15 ms is at the upper end of that. It compensates
only the card-level delay: the HDMI sink's own processing (panel/AVR) and the UCA's converter and USB latency are not in these numbers.
Added latency of the fabric against direct playing (components, not an end-to-end measurement): Loopback2 playback delay 960-1740 (mean about 1350;
the main's side) + the bridge's capture side (arecord period 512, the dsnoop, the pipe) about 500-1000 + one bridge chunk 1024 + resampler about
100, so 2600-3900 frames = 59-88 ms (mid-points sum to about 3200 frames = 73 ms, the figure I claim), consistent with section 9.2's 78 ms. Open: the true end-to-end figures and the true mains-vs-extra
offset need the click/second-capture measurement above.
