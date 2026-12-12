# Handover: state of Amber, 2026-12-10

Written at the end of the first long build session (claude.ai, orchestrating Sonnet sub-agents, reaching the Pi
through a file-queue bridge on the Windows PC). Read this, then `docs/ARCHITECTURE.md`, before continuing.

## Where things are

- **Repo:** github.com/mmalmrud/amber, branch `main` (everything is pushed; last commit at hand-over: see `git log`).
- **Pi:** `mikael@10.10.30.17` (hostname samwise), checkout `~/amber`, Raspberry Pi OS trixie, Pi 5.
  - Deploy: `cd ~/amber && git pull --ff-only && ./install.sh --yes` (convergent; `--check` shows pending work).
  - Tests: run in a worktree, never in `~/amber`:
    `git worktree add /tmp/amber-wt <commit>` then
    `AMBER_CHROME=/usr/bin/chromium PYTHONPATH=src /tmp/amber-test-venv/bin/python -m pytest -q --ignore=tests/e2e`
    (about 730 tests, about 160 s; `/tmp/amber-test-venv` is a throwaway venv with dev deps + playwright).
  - From a Linux PC on the LAN, plain `ssh` works; the Windows `.bridge/` file queue is no longer needed.
- **Design plan (claude.ai doc):** https://claude.ai/artifact/8K3s6MwEUN4dtWb3BmgMEZ
  (milestones table in section 12, backlog right after it, open questions in section 13).
- **Control circuits (claude.ai page):** https://claude.ai/artifact/DKDB4R9eKKKjaiv8eR1enx
  (headphone plug detect + amp power, VU backlight PWM driver, GPIO map).
- **Evidence:** `docs/spikes/outputs-spike.md` (CamillaDSP in-place updates, bridges, sections 9-11),
  `tools/measure/RESULTS.md` (DSP measurement on the on-Pi rig).

## Working rules that held up

- Never print, log or commit secrets: `~/amber/data/secrets/*` (Soloist key, Spotify Client ID and refresh token).
  The Spotify client secret is not stored or used (PKCE). The Soloist binary is never committed.
- Never leave the audio chain down between steps; restore it before stopping. Keep maintenance windows short.
- Changing snd-aloop parameters reloads the module and interrupts the chain: only when nothing plays.
- No screenshots of the real panel while it may show a login page. Mock screenshots: serve `shell/` and open
  `index.html?mock=1` (scenarios: `&source=bluetooth`, `&bt=none|off`, `&outputs=extra|missing`).
- Audible tests: only quiet (main -30 dB or lower) and short, through the panel's headphone/HDMI test output.

## State

Done and deployed: milestones 0-2, Spotify S1-S5 (Soloist + Web API browse, queue, play-here takeover),
Bluetooth A2DP sink (pairing window, auto-switch, AVRCP on NOW), DSP screen (milestone 4: in-place apply,
presets, clip counter, ducking), SRC rows with EDIT (source settings), SYS > OUTPUTS, output model schema 3
(device registry, logical outputs, hot-plug), output bridges for extra USB cards, locked DAC8x outputs with
extra outputs carrying a copy of mains/sub/headphones, GPIO pins moved clear of the DAC8x/ADC8x.

Hardware on the bench: Pi 5 + Waveshare 5" HDMI panel; Behringer UCA (card id `CODEC`, `usb:08bb:2902@usb1/1-2`)
plugged into the Pi, its LINE IN fed from the panel's headphone out (L and R are swapped somewhere in that loop;
`analyze.py` corrects it), its LINE OUT unconnected. No DAC8x, encoder, meters or headphone amp yet: the HDMI
test output stands in for the DAC.

## Wi-Fi incident, 2026-12-10 (after hand-over)

After the reboots at 11:05 and 11:10 the Pi dropped off the network. At 11:16 both NetworkManager profiles
(`/etc/netplan/90-NM-*.yaml`, the Wi-Fi one included) were rewritten as empty files while the system kept running.
The cause is unknown: the journal was volatile, cloud-init did not touch the network, and no Claude session sent anything.
Fixed by recreating the profile `Micci` (keyfile in `/etc/NetworkManager/system-connections/`) from
`/boot/firmware/network-config`. The 5 GHz BSSID rejects the Pi at association (`ASSOC-REJECT status_code=16`, before the
key exchange), so the profile is pinned to 2.4 GHz (`802-11-wireless.band bg`). The journal is now persistent (50 MB cap,
`system/etc/systemd/journald.conf.d/amber.conf`), so the next incident leaves logs. Fallback when Wi-Fi is down: a direct
cable to the PC, reaching the Pi over IPv6 link-local (`ping -6 ff02::1%<ifname>`); both ends need a link-local-only
connection, else NetworkManager drops the address after each 45 s DHCP timeout.

## Open items, in rough priority

1. ~~Reboot the Pi~~ Done 2026-12-10, verified after deploying c83a417: config.txt amber block has encoder 5/6, push 17,
   headphone detect 16 and no pwm overlay; snd-aloop `index=10,11 pcm_substreams=1,5`; services active (mpd, pipewire,
   wireplumber, pipewire-pulse and amber-soloist are user units); chromium shell running; no reboot pending; no
   `amber-bridge@` units; journal has only RTKit/UPower and Wi-Fi driver noise; full test run on the Pi green
   (737 passed, 1 skipped). `active.yml` md5 is now `9bd2824a507d91e6ca840db459bb4dfe`, not `db7310ec…`, because
   **the Behringer UCA is not on the USB bus** this boot (unplugged or a cable/port fault): check it before bridge work.
   The test venv lives in `/tmp` (tmpfs) and is gone after every reboot; rebuild it with
   `python3 -m venv /tmp/amber-test-venv && /tmp/amber-test-venv/bin/pip install -r deps/requirements-dev.txt playwright`.
2. **Bridges, follow-ups:**
   - Bridge underruns (investigated 2026-12-12 on the Pi, idle, DAC8x absent so the primary bridge feeds HDMI `vc4hdmi0`
     on purpose, the default fallback): steady, not only at start, about 0.6 per minute on the HDMI bridge (6 in 10 min,
     the CODEC one 0 in that window; right after a boot both underran in bursts every 2 s). Buffers are small (chunk 1024,
     arecord 512/4096, bridge buffer level 800-1500 frames) and bridges and main ran as SCHED_OTHER (nice -10 only;
     `LimitRTPRIO` alone sets nothing). The old restart rule (3 underruns/60 s) then restarted a bridge, which itself underruns
     while starting: a restart cascade (4 restarts in 12 min). Fix: bridge unit `CPUSchedulingPolicy=fifo` priority 40
     (no added latency or buffering; tested with `chrt -f 40` on the live processes, not yet as the deployed unit: 18:44:30-18:53:54, SCHED_OTHER, 6 underruns; 18:54:10-19:04:10, FIFO, 2, one of them from the switch itself, none after 18:55:21; the kernel RT throttle is 950000/1000000 us, so a FIFO bridge cannot starve the system),
     and underrun-restarts back off (60 s doubling to 8 min, reset after 10 quiet minutes; none in the first 30 s after a
     start). Still open: the main CamillaDSP is SCHED_OTHER too and reports a processing load of 0.8-1.2 at idle (not
     tried as FIFO); the old "async resampler ran away" case (27 underruns) needs a long soak (hours) with extras mapped.
   - While extras are on, the MAINS leg is resampled too (AsyncSinc Balanced) and gains about 80 ms (estimate, not
     measured end to end). Without extras the mains are direct and bit-exact. Preferred alternative to evaluate:
     primary as clock master (mains bit-exact, only extra cards resampled), and a lighter resampler profile.
   - Measure end-to-end latency and the mains-vs-extra offset (`outputs.bridge_latency_ms`, default 15).
3. **Needs the user:** phone tests for Bluetooth and the Spotify play-here takeover (checklist in the
   Bluetooth section of ARCHITECTURE and in the chat), a real unplug/replug of the CODEC while playing, speakers
   on the Behringer to listen for clicks, the DAC8x (8-channel primary, meters, sub measurement cases).
4. **USB inputs** (SRC > USB; was "LINE IN"): implemented on branch, backend `usbin.py`, WirePlumber rule
   `53-amber-usbin.conf`, shell `screens/usb.js` (ARCHITECTURE "USB inputs"). Needs the Pi: deploy (WirePlumber restarts), then
   check the plumbing with the CODEC (nodes in `pw-dump`, `pw-top` latency and xruns, clean start/stop/unplug, trim) and, with a cable
   (panel headphone out -> CODEC LINE IN), the audio, the level meter and the auto-switch. Open list: the "not verified" bullet there.
5. **Milestone 8:** VU meter animations (startup calibration sweep with speakers hard-muted, drop to zero on
   standby/power-off, sweep on wake, no idle animation) and the VU backlight following the screen
   (GPIO12 PWM, `hardware.vu_backlight_present`). See the design plan.
6. **Backlog (design plan, "Backlog: UI changes"):**
   1. cover art: better monochrome conversion or full colour;
   2. playlists as a tile grid, and only favourites via a BROWSE -> ADD flow;
   3. reverse-order toggle and a draggable scroll bar for long lists;
   4. Swedish localisation setting in SYS;
   5. SYS > UPDATE submenu: auto-update toggle, check for updates, update now.
7. **Remaining milestones:** room correction wizard (5), YouTube (6), standby and power handling (7), NAS (postponed).
8. **Known small issues:** (fixed after hand-over: adding an album to the queue now replies after the first track and
   adds the rest in order in the background, without retrying the Web API per track once it failed; not yet tried
   on the Pi with a real album) ~~any Spotify 403 is treated as needs-reauth~~ (fixed 2026-12-10: only a missing scope asks for sign-in; player refusals
   such as NO_NEXT_TRACK or "Restriction violated" fall back to Soloist without the banner); ~~the Soloist key is visible in the process command line~~ (fixed and deployed 2026-12-10: the key is in Soloist's own
   store, not in `/proc/<pid>/cmdline` or the environment; Soloist logs in); ~~the tab-bar status line can clip~~ (fixed 2026-12-10: the output label gives way with an ellipsis, the volume and
   the alerts stay whole); the squeekboard amber styling is unverified; sub measurement cases not run yet.
