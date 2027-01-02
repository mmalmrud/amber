# Amber team brief (shared rules for every pair)

Lead: the main session. Repo checkout on the lead's machine: /home/claude/projects/amber (branch `main`,
GitHub github.com/mmalmrud/amber). Read docs/HANDOVER.md and docs/ARCHITECTURE.md first.

## The Pi
- `ssh mikael@10.10.30.17` (hostname samwise, Pi 5, trixie), checkout `~/amber`. Wi-Fi is flaky: wrap every
  ssh/scp in `for i in $(seq 1 10); do ssh -o ConnectTimeout=10 ... && break; sleep 15; done`.
- Deploys (install.sh, merging into ~/amber) are LEAD ONLY. Teammates may read logs, run measurements,
  start throwaway processes, and temporarily change a running service for a measurement, but must restore
  the audio chain before stopping. Never leave audio down. Snd-aloop reloads only while nothing plays.
- Audible tests: quiet (main -30 dB or lower) and short.
- Never print, log or commit anything under `~/amber/data/secrets/`.
- Logs: `journalctl -u amber-backend`, `journalctl -u camilladsp`, bridges `amber-bridge@*`;
  user units: `journalctl --user -u amber-soloist|mpd|pipewire`.
- Backend from a shell: one `{"type":"cmd","id":..,"cmd":..,"args":..}` over ws://127.0.0.1:8080/ws with
  ~/amber/.venv/bin/python + aiohttp; state: `curl 127.0.0.1:8080/api/state`.

## Tests
- Locally (lead's machine): create a venv in the scratch area, `pip install -r deps/requirements-dev.txt`,
  then `PYTHONPATH=src python -m pytest -q --ignore=tests/e2e tests/<files you touched>`.
- Reviewers run only the tests for touched files; the lead runs the full suite at merge, tests/e2e included (it is up to date since 2026-12-19: a UI change that breaks it must fix it). Pi test venv: /tmp/amber-test-venv (rebuild: python3 -m venv --system-site-packages, pip install -r deps/requirements-dev.txt playwright).
- On the Pi tests run only in a worktree (`git worktree add /tmp/amber-wt <commit>`), never in ~/amber.

## Git
- Each implementer works in its own git worktree/branch under /home/claude/projects/amber/.claude/worktrees/<name>.
- Commit messages end with: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. No model names elsewhere. This holds for every teammate, whatever model it runs on or its own session reminder says; reviewers do not flag it.
- Do not push to GitHub; the lead merges and pushes. Lead: push to GitHub only after the Pi full suite is green — the Pi has automatic updates on, so a push to origin/main is a deploy within minutes.

## Loop
Implementer -> reviewer via SendMessage (what changed, how verified). Reviewer replies APPROVED or a concrete
issue list. Repeat; after ~4 rounds without converging, escalate to the lead. On APPROVED the implementer sends
the lead ONE short report naming the approved commit.

## Ownership map (current, round of 2026-12-14 "fix/amend")
Backlog items live in the design plan doc ("Backlog: UI changes"); each pair's brief quotes its items.
Shared files: `src/amber/backend/controller.py` is touched by several pairs; change only the functions named in
your brief, no reformatting or moves, so merges stay clean. `shell/js/lang_sv.js`: add new strings only, in a block
marked `// <pair-name>` at the end of the table. Tests: add new test files rather than editing shared ones.
- (merged earlier: queue, settings, src, standby, idem, timeout, toast. impl-now was merged then reverted in b7a7a65.)
Round of 2026-12-19:
- now pair (impl-now / rev-now): re-land the NOW timing work on a fresh branch from main and fix the USB test.
  Owns shell/js/screens/now.js, NOW CSS rules in screens.css, NOW parts of store.js, its tests.
- bar pair (impl-bar / rev-bar): remove the bottom "restart needed" bar entirely; every non-live setting gets a
  sub-menu with choices, text, APPLY and RETURN; re-read the running rate after APPLY. Owns the applybar/install-note
  code in store.js and controls.js, shell/js/screens/sys.js and other SYS settings screens, config/schema.json,
  backend settings pending/apply code (settings module, settings handlers in controller.py, updates.py),
  `// impl-bar` block in lang_sv.js, mock.js settings parts, tests.
- stall pair (impl-stall / rev-stall): browsing stops answering after a while. Owns src/amber/backend/app.py
  command dispatch, and the specific handlers it fixes (name them), mpd.py/bluetooth.py only where needed, tests.
- Nobody touches install.sh or system/ this round.

Round of 2026-12-19, second wave (now, stall merged; bar approved, merging next):
- gap pair (impl-gap / rev-gap): NAS skip leaves 10-15 s of silence (MPD sits at position 0.0 after next/jump).
  Owns src/amber/backend/mpd.py, the NAS provider/transport code it needs (name it), MPD config generation only if
  the cause is there (tell the lead first: config under system/ stays off limits), tests under tests/backend.
  Must not touch shell/ or settings code (bar pair's).
- logo (impl-logo, no reviewer, sketches only): 3-4 Amber logo sketches for the cover placeholder, 1960s DEC/IBM
  look, space-age type or symbol. Writes only under .claude/screens/logo/. No code changes.

Round of 2026-12-19, third wave (now, stall, bar merged at d932d22 and deployed; gap closed with no code change):
- e2e pair (impl-e2e / rev-e2e): bring tests/e2e/test_backend_shell.py up to date (4 of 8 fail on main: DSP tab
  "PRESET", encoder volume step, DSP and settings round trips). Owns tests/e2e/ only. If a failure is a real
  product bug rather than a stale test, report it to the lead instead of changing product code.
- osupd pair (impl-osupd / rev-osupd): OS updates (Raspberry Pi OS packages and firmware). Owns
  src/amber/backend/updates.py and a new osupdates module, the SYS > UPDATE screen file(s) in shell/js/screens/,
  a `// impl-osupd` block in lang_sv.js, mock.js update parts, the files under system/ and install.sh lines it
  needs for the nightly security job (allowed for this pair only; name them), tests.

Round of 2026-12-19, fourth wave (osupd and e2e merged at c0f3cdb, deployed):
- btpin pair (impl-btpin / rev-btpin): PIN challenge on Bluetooth pairing, user chose a matching 6-digit code.
  Owns src/amber/backend/bluetooth.py and its BlueZ agent code, the Bluetooth screen(s) in shell/js/screens/,
  a `// impl-btpin` block in lang_sv.js, mock.js Bluetooth parts, Bluetooth tests. Not mpd.py/nas code.
- gap2 pair (impl-gap2 / rev-gap2): shorten the NAS skip silence on weak Wi-Fi: user said try bigger MPD buffers
  or preloading the next NAS track. Owns src/amber/backend/mpd.py, nas_queue.py and NAS provider code, the MPD
  config template under system/ (or wherever install renders mpd.conf; name it), tests. Not bluetooth or shell.

- logo pair (impl-logo2 / rev-logo2): build sketch 1 (DEC-style tiles, user's pick) as the cover placeholder.
  Owns shell/js/dither.js (placeholder(), not phonePlaceholder() unless asked), a new logo asset if any under
  shell/img/, cover CSS in shell/css/screens.css only where needed, tests. Not bluetooth screens, not backend.

Round of 2026-12-19, UX2 fixes (user: "do the ui fixes next"). Findings: .claude/screens/ux2/index.html (section id="UX2-nn"),
page https://claude.ai/artifact/Vt1iM4aUKEX7EjCHBVjasP. Main is at 29e2a89 (+ logofix) or later.
- btscroll pair (impl-btscroll / rev-btscroll): Bluetooth settings page does not scroll. Owns the Bluetooth settings screen file.
- hp pair (impl-hp / rev-hp): UX2-01 headphone plug-in hijacks DSP. Owns the DSP screen files in shell/js/screens/ and the
  plug-event handler lines in main.js (mark them `// impl-hp`), a `// impl-hp` block in lang_sv.js and in screens.css, tests.
- notes pair (impl-notes / rev-notes): UX2-02 timed top-bar notes are toasts, UX2-03 no visible result for ADD TO QUEUE /
  PLAY NEXT. Owns ctx.note and the note/status area code (store.js/controls.js/link.js: name them), browse action-sheet code,
  the NOW QUEUE button label, a `// impl-notes` block in lang_sv.js and screens.css, tests. Must not touch DSP screens or the
  plug handler in main.js (hp pair); if it must edit main.js, only inside a `// impl-notes` block.
- sv pair (impl-sv / rev-sv): UX2-08 SV apply-note clipping, UX2-09 SETTINGS/ÄNDRA naming, UX2-10 SV leftovers. Owns
  existing string entries in lang_sv.js (not other pairs' marked blocks), EN label strings at their call sites only where a
  rename is needed (name the files; not DSP screens' structure, not notes' sheet code), the apply sub-menu note CSS/markup in
  shell/js/screens/apply.js, tests/shell i18n tests.
- sysmenu pair (impl-sysmenu / rev-sysmenu): UX2-11 SYS menu duplicates/placeholder summaries, UX2-12 two parallel update
  flows. Owns shell/js/screens/sys.js menu structure, the update screens (update.js and the OS updates screen), the system
  info page, a `// impl-sysmenu` block in lang_sv.js and screens.css, tests. Not DSP screens (hp), not sheets/notes code
  (notes), not apply.js (sv). OUTPUT MODE entry on DSP > CROSSOVER is the hp pair's file: list such lines for the lead.
- bt pair (impl-bt / rev-bt): UX2-15 Bluetooth pairing/settings split. Owns shell/js/screens/bluetooth.js, btconfirm.js,
  the Bluetooth parts of screens.css (in a `/* impl-bt */` block), tests/shell/test_shell_bluetooth*.py and test_shell_btpin.py.
  Do not touch lang_sv.js entries the sv pair changed: deleting a stale EN key may leave an orphan SV entry; list it for the lead.
- sleep pair (impl-sleep / rev-sleep): UX2-13 sleep timer off SRC. Branch from impl-notes (approved 19e637c, merges first).
  Owns shell/js/screens/strip.js, the sleep control in now.js (a `// impl-sleep` block), a new shell/js/screens/sleep.js if
  needed, `// impl-sleep` blocks in lang_sv.js and screens.css, tests. Not browse.js (sheet pair), not sys.js (sysmenu).
- sheet pair (impl-sheet / rev-sheet): UX2-14 track row tap / '+' / sheet labels. Branch from impl-notes. Owns the row and
  sheet code in shell/js/screens/browse.js and queue.js row actions, `// impl-sheet` blocks in lang_sv.js and screens.css,
  tests. Keep impl-notes' IN QUEUE (n) / QUEUED feedback. Not now.js, not strip.js.
- widgets pair (impl-widgets / rev-widgets): UX2-05 solid fill meaning + UX2-06 settings widgets. Branch from main dc921f0.
  Owns control rendering in shell/js/controls.js, row/toggle/stepper styles in screens.css (a `/* impl-widgets */` block; may
  edit existing rules for .on fills), the row/value markup in settings screens (dsp.js, sys.js, system.js, outputs.js,
  network.js, update.js, bluetooth.js, spotify/youtube_settings.js, usb.js, nas.js, roomcorr.js) and browse PLAY/FAVOURITE
  buttons, `// impl-widgets` blocks in lang_sv.js, tests. Also the lead follow-up dsp.js:85/:98 (below). NOT the subhead()
  breadcrumb helper or crumb/title strings (crumbs pair).
- crumbs pair (impl-crumbs / rev-crumbs): UX2-07 breadcrumb header. Branch from main dc921f0. Owns the subhead() helper (shell/js/screens/dsp.js:13; may move it to its own module) and its
  CSS (`/* impl-crumbs */` block), the crumb/title string passed to subhead() in every screen file (one-line edits only), the
  crumb SV strings (`// impl-crumbs` block in lang_sv.js), tests. Nothing else in the screen files (widgets pair).
- dim pair (impl-dim / rev-dim): pre-existing bug found at the crumbs merge: in power=dim the tab buttons stay visible above
  #dim (test_shell_bluetooth.py::test_screen_is_a_stacking_context_so_dim_covers_the_tabs; it only ran once pillow was in
  the test venv, and pillow is now in deps/requirements-dev.txt). Branch from main 9926408. Owns the #screen/#dim/tab stacking
  rules (chrome CSS, index.html structure if needed), that test, tests. Not screens.css pair blocks.
- Rule for all UX2 pairs: no toasts, no bottom bar; any replacement feedback is inline and persistent where the action is
  (a button state, a row marker, a count, an inline reason), not a timed message. EN + SV. Before/after screenshots.

UI changes: before/after screenshots in EN and SV under .claude/screens/<pair>/ (see the local browser section).
Usage budget is tight: keep exploration focused, read what you need, don't re-run the full suite (the lead does).

## Local browser (shell) tests on the lead's machine
PLAYWRIGHT_BROWSERS_PATH=/tmp/claude-1000/-home-claude-projects/fa83b7a8-bb9d-5643-bd34-212e228be323/scratchpad/pw LD_LIBRARY_PATH=/tmp/claude-1000/-home-claude-projects/fa83b7a8-bb9d-5643-bd34-212e228be323/scratchpad/libs/root/usr/lib/x86_64-linux-gnu:/tmp/claude-1000/-home-claude-projects/fa83b7a8-bb9d-5643-bd34-212e228be323/scratchpad/libs/root/usr/lib/x86_64-linux-gnu/nss
(scratchpad: lost on reboot; the Pi's /tmp/amber-test-venv with AMBER_CHROME=/usr/bin/chromium is the fallback)

Lead follow-ups (route to a later pair):
- dsp.js:85 (NOTHING TO DELETE / BUILT-IN PRESETS STAY) and dsp.js:98 (NO SUB IN STEREO MODE) are ctx.note calls that after the
  notes merge show as persistent error notes. Replace with inline state (disabled control + permanent explanation line). Give to
  the UX2-06 widgets pair.
- Orphan SV keys from impl-bt, lead removes at bt merge: 'CANCEL {time}' and the old 'ON/OFF NEEDS A BACKEND RESTART ...' note.

## UX2 polish (POLISH items, branch from main 8af195c)
Same rules as UX2 fixes (no toasts, no bottom bar, apply sub-menu for non-live, encoder everywhere, EN+SV screenshots under
.claude/screens/<pair>/ uncommitted, trailer Opus 5.5, reviewers run touched test files one at a time, Pillow is in dev deps).
New CSS goes in your own `/* impl-<pair> */` block in screens.css; edit an existing rule only for selectors you own below.
- states pair (impl-states / rev-states): UX2-17 disabled-looking vs active, UX2-18 error state RETRY as a real button,
  UX2-20 link-down banner over the sub-header. Owns shell/js/banner.js, the banner/error CSS, the error-state markup (the
  NETWORK DOWN / RETRY line wherever it is built), and the dim/disabled styling of rows that are actually tappable (e.g. NAS
  LIBRARY / NOT SET UP on SRC). Not the top bar/tab bar (layout), not network.js/apply.js/display page (pages).
- layout pair (impl-layout / rev-layout): UX2-25 header button sizes, UX2-26 tab bar width shift EN/SV, UX2-27 page insets and
  list gutters, UX2-29 KBD/TGB button, UX2-31 scroll cue and 28 px scroll strip. Owns base.css chrome (top bar, tab bar),
  shell/index.html chrome, the tab/top-bar code in main.js, shell/js/scrollbar.js, the subhead right-button sizing CSS, the
  global row inset/gutter rules. Not banner.js (states), not the page bodies of network.js/apply.js/display (pages).
- pages pair (impl-pages / rev-pages): UX2-28 network page layout, UX2-30 apply sub-menu redundancy/double marker, UX2-32
  DISPLAY & IDLE labels and timer ordering. Owns shell/js/screens/network.js, apply.js, the DISPLAY & IDLE page code (find
  where it is built), their CSS blocks, tests. Not chrome/insets (layout), not banner/error (states).
- From pages merge (24d2053): the network list shows only ~1 network row under the 64 px bars at 544 px height; trim later.
  UX2-32's "offer language on first run" DROPPED by the user 2026-12-30: English default is fine.

## UX2 polish, second batch (branch from main d21f5c9)
- confirm pair (impl-confirm / rev-confirm): UX2-19 one confirmation pattern. Owns the sheet/confirm helpers (find where
  confirm pages and sheets are built: controls.js / dom.js helpers, the confirm builders in update.js/system.js, the DSP
  DELETE / SAVE AS sheet code, the FORGET sheet in bluetooth.js), their CSS (`/* impl-confirm */`), tests. Keep btconfirm.js's
  passkey screen (a different job) but align its button order. Not now.js, not browse.js/nas.js.
- nowpol pair (impl-nowpol / rev-nowpol): UX2-21 NOW mute indicators, control clusters, metadata line. Owns shell/js/screens/now.js
  and the NOW CSS, the top-bar MUTE chip code (main.js status line only), tests. The transport row must still end <= 944 px.
- nasroot pair (impl-nasroot / rev-nasroot): UX2-24 NAS root and category rows. Owns the NAS root/category row code in
  browse.js / nas.js, their CSS block, tests. Not the sheet code (confirm), not now.js.


## UX2-33 Wi-Fi scan list (FIX, from user 2026-12-30; branch from main b5f52d3)
- wifi pair (impl-wifi / rev-wifi): owns the network page's scan-list layout in shell/js/screens/network.js and a `/* impl-wifi */` CSS block, plus tests/shell/test_shell_network*.py.
- The confirm pair also edits network.js, for the DISCONNECT confirm only. Don't touch the DISCONNECT confirm code. The lead resolves merge conflicts.
- Goal: the scan result list gets most of the page height, with at least 4 network rows visible at once at 960x544 in EN and SV. Status and controls are compacted or moved to make room. Scrolling and encoder reach are kept. No toasts, no bottom bar.
- Follow-ups from the confirm review (2026-12-30): (a) an SV BT list row with a long name truncates; (b) the outputs.js:279 and nas.js:249 REMOVE sheets are not built with confirmButtons, so migrate them; (c) roomcorr.js:219 puts KEEP GOING left and CANCEL as the action on the right, so align it to the pattern. Also: the UX2-24 "SEARCH NAS" scope label is not done; an album over ~200 chars on NOW can run onto the seek bar.

## UX2 follow-ups (POLISH; branch from main b791aeb)
- follow pair (impl-follow / rev-follow): one small item per commit.
  (1) Migrate the outputs.js and nas.js REMOVE sheets to confirmButtons from shell/js/confirm.js.
  (2) roomcorr.js cancel confirm: CANCEL left and focused (keeps going), with the dangerous verb on the right, solid. SV string check.
  (3) The SV Bluetooth list row with a long device name truncates: ellipsis or wrap per list-row rules, no clipped letters.
  (4) The SEARCH header button says what it searches (SEARCH NAS, SEARCH SPOTIFY, ...) in EN and SV, fitting the header.
  (5) NOW album over ~200 chars: cap at 3 lines with an ellipsis, never overlapping the seek bar.

## UX2 NEW FUNCTIONS, batch 1 (branch from main ca873f2)
- rowplay pair (impl-rowplay / rev-rowplay), UX2-04: a play affordance on collection rows (albums, playlists, artists' top tracks) in browse lists. Owns the browse.js row builders, a `/* impl-rowplay */` CSS block and tests/shell/test_shell_rowplay.py.
- enc pair (impl-enc / rev-enc), UX2-16: encoder acceleration (fast turns move further in long lists and volume, with careful limits on volume). Owns the encoder/input handling code (find it: shell/js input/encoder module and/or the backend encoder reader), its tests and a `/* impl-enc */` block if needed. Volume safety (lead ruling 2026-12-30): an upward step per detent is at most max(configured volume_step_db, 2 dB); acceleration never adds above that. Slow turns unchanged. Test with mocks only; no audible tests.
- jump pair (impl-jump / rev-jump), UX2-22: from NOW, jump to the playing album or artist (Spotify and NAS; YouTube: channel if available, else none). Owns now.js (the NOW tap targets), a `/* impl-jump */` CSS block and tests/shell/test_shell_jump.py. Opens existing browse pages through the existing navigation API; it must NOT edit browse.js row builders (rowplay owns them). Ask the lead if browse.js needs a new entry point.
- Shared files: lang_sv.js gets one `// impl-<pair>` block per pair; mock.js changes go in a marked block per pair.

## UX2 NEW FUNCTIONS, batch 2 (branch from main 098c9f1)
- lib pair (impl-lib / rev-lib), UX2-23: Spotify library entries (e.g. saved albums/playlists/liked songs as browse roots) and YouTube recents. Owns the Spotify/YouTube browse roots in browse.js and src.js (not the row builders' PLAY control, which is rowplay's merged work: reuse it), backend endpoints in src/amber/backend/spotify.py / youtube*.py as needed, mock.js and lang_sv.js marked `impl-lib` blocks, `/* impl-lib */` CSS, tests/shell/test_shell_lib.py and backend tests. No secrets in logs or tests (Spotify tokens live in data/secrets).

## UX2-34 backlight off on blank (FIX, from user 2026-12-30; branch from main d346e0b)
- blank pair (impl-blank / rev-blank): when the screen blanks (power/dim state "off"/blank), the panel backlight must turn off; wake restores previous brightness. Owns the backend power/brightness/blank code and its tests (find it), plus any install.sh/udev permission line needed for the backlight sysfs node.
- Pi access: read-only inspection of the Pi (`ssh mikael@10.10.30.17`, e.g. ls/cat /sys/class/backlight/*, journalctl -u amber-backend, reading ~/amber code) is allowed. No writes on the Pi, no service restarts, no deploys (lead only). Never read ~/amber/data/secrets.

## UX2-35 wake animation (NEW FUNCTION, user picked concept F 2026-12-31; branch from main 5de28cf)
- wake pair (impl-wake / rev-wake). Reference: .claude/screens/wake/f-delivery.dc.html (approved draft; the SVG + CSS keyframes
  are the spec; ignore the x-dc/support.js wrapper) and .claude/screens/wake/f-final.png (last frame = the exact logo).
- What it is: the logo's double rules run full width as rails (below) and overhead wire (above). A cab, as tall as the tiles,
  pulls the 5 AMBER tiles in from the right, stops with the tiles exactly at the logo position, uncouples and drives off left;
  then the rails/wire retract from the screen edges to logo width. Logo geometry must match shell/js/dither.js / the logo SVG.
- When: at shell boot (first load) and on wake from deep sleep (standby). NOT on wake from dim or blank. About 4.4 s plus a
  short hold, max 5 s. It may cover backend connecting / status checks: if the shell isn't ready when it ends, hold the
  final logo until ready (no spinner text). Touch or encoder skips it to the UI (that input must not also act on the UI).
- Motion (user ruling 2026-12-31): plays in full even with display.motion reduced; only prefers-reduced-motion (or motion "off", if it exists) shows the still logo.
- Owns: new shell/js/wake.js, a minimal hook in main.js (or wherever boot / standby wake is handled; find it), a
  `/* impl-wake */` CSS block, mock.js `// impl-wake` block if needed, tests/shell/test_shell_wake.py. No backend change
  unless standby wake isn't visible to the shell; ask the lead first. No toasts, no texts besides AMBER.
- Done: tests (boot plays, standby wake plays, dim/blank wake doesn't, skip works and the input is swallowed, reduced motion,
  final frame matches logo geometry), plus screenshots of 4 frames saved in .claude/screens/wake/ (no language text, so one set).
- UX2-35 FIX round (user report 2026-12-31 after deploy e6bc376, real panel): (a) waking with a touch did NOT play the
  animation; (b) at boot it played but "super sped up", over in ~0.5 s. Find the root cause on the real kiosk (Pi read-only:
  journalctl -u amber-backend / the kiosk service, /api/state, ~/amber code; the Pi may be rebooting, retry). Likely areas:
  (a) which state the panel was in (standby vs blank/off) and how the shell sees the transition; ask the lead before changing
  which states play it. (b) Web Animations clock: started before first paint / while the page or timeline was throttled or
  hidden, so currentTime caught up; start only after the overlay has painted (double rAF) and the document is visible.
  Tests must reproduce both (e.g. late-start / visibility) before the fix. Branch impl-wake-fix from main e6bc376.

## Wi-Fi connect times out (FIX, user 2026-12-31; branch from main e6bc376)
- wificon pair (impl-wificon / rev-wificon): connecting to a network from the panel fails with "FEL: TIDEN GICK UT" (SV for
  the timeout error). Find the root cause: shell network page connect flow + the backend Wi-Fi connect code (nmcli / NetworkManager
  calls, their timeout, how the result reaches the shell). The Pi is on wlan0 "Micci" now. Owns the backend network/Wi-Fi module,
  its tests, the connect flow in shell/js/screens/network.js (not the scan-list layout, unless needed), tests/shell/test_shell_network*.py.
  The wake pair owns wake.js/main.js/input.js: don't touch them.
- Pi: read-only inspection is allowed (journalctl -u amber-backend, nmcli dev/con show, reading code). Do NOT run a connect or
  disconnect on the Pi's Wi-Fi: it is the only link to the Pi (eth0 unavailable); losing it strands the lead. Ask the lead for any live
  test; the user can try a connect on the panel. Never print Wi-Fi passwords or NetworkManager secrets (nmcli -s, psk) in logs, tests or messages.

## UX2-36 dim state looks green (FIX, user 2026-12-31; branch from main deab1b8)
- dimhue pair (impl-dimhue / rev-dimhue): in the dimmed state the darker amber lines (#805500 / #B87800 rules, borders)
  look green on the real panel. Find how dim is applied (shell CSS filter/opacity/overlay, backend brightness, sway/gamma)
  and make dimming keep the amber hue at every shade (e.g. scale the palette / use a hue-preserving method, avoid mixing
  toward grey or 8-bit quantisation that drops red faster than green). Owns the dim code it finds and a `/* impl-dimhue */`
  CSS block; NOT wake.js/main.js/input.js (wake pair) or the `/* impl-wake */` block. Verify with pixel checks in tests
  (dimmed #805500/#B87800 keep R > G > B and hue within a few degrees of 41°) and before/after screenshots in
  .claude/screens/dimhue/ (EN+SV). Pi read-only; no screenshots of the real panel while it may show a login page.

## UX2-37 restart sub-menu radio box (POLISH, user 2026-12-31; branch from main 44d1d49)
- Reuses the dimhue pair (impl-dimhue / rev-dimhue). In the APPLY/RETURN sub-menus for settings that need a restart, the
  options (radio buttons) sit in a bounding box that is badly aligned. Remove the box; the options on one row are hint enough.
  Keep focus/selected states, encoder reach and touch targets. Owns that sub-menu's CSS (find it) in a `/* impl-radiobox */` block
  or the existing rule, and its tests. EN+SV before/after screenshots in .claude/screens/radiobox/.

## UX2-38 / UX2-39 polish (user 2026-12-31; branch from main 7946cad)
- UX2-38, wake pair (impl-wake / rev-wake): after waking from standby, no source is selected (the previously active
  source is un-selected; playback stays stopped as standby already does). Find where the source/selection lives
  (backend state.now.source / src.js) and clear it on standby entry or wake, without breaking a source the user picks
  during the wake animation. Owns that code and its tests; not now.js/screens.css (UX2-39).
- UX2-39, dimhue pair (impl-dimhue / rev-dimhue): on NOW, the artist and album buttons (UX2-22 jump targets) lose their
  bounding box; keep touch targets, focus state and the 944 px transport limit. Owns the NOW artist/album CSS in a
  `/* impl-nowbox */` block and its tests; EN+SV before/after screenshots in .claude/screens/nowbox/.

## UX2-40 NOW progress bar out of sync (FIX, user 2026-12-31; branch from main 7946cad)
- seek pair (impl-seek / rev-seek): the NOW progress bar "syncs badly, often just showing 0:00 0:11" (position stuck at
  0:00, a wrong-looking duration). Find the root cause per source (Spotify/Soloist, Bluetooth AVRCP, NAS, YouTube): how
  now.position / duration / updated_at are produced in the backend, and how the shell extrapolates between pushes.
  Read the Pi's live /api/state and journal (read-only) while something plays, if it does. Reproduce in tests, fix.
  Owns the backend now-playing position code per source and the shell's progress/seek-bar code; coordinate with the lead
  if now.js must change, because impl-dimhue edits NOW CSS (`/* impl-nowbox */`) only — CSS is theirs, JS seek code is yours.
  Never read ~/amber/data/secrets; no audible tests.
- UX2-35 FIX round 2 (user 2027-01-01, deployed 9069a22): (a) no animation at all after waking from sleep; (b) at boot a
  partially rendered UI shows before the animation starts. Diagnose on the real Pi (read-only): what state transitions the
  shell actually got (is "sleep" standby, screen-off, or the sleep timer? add temporary console logging only in a branch, not
  deployed), whether the #wake overlay is opaque from the very first paint at boot (it should cover the UI before sway reveals
  the window, e.g. black overlay in index.html/CSS by default, removed by wake.js), and whether the 3.5 s settle / visibility /
  rAF gate ever fires after a standby wake on the kiosk Chromium (DPMS off may hide or throttle the page; rAF may stall).
  Reproduce in tests, fix. Branch impl-wake-fix2 from main 9069a22.

## UX2-41 Bluetooth idle logo (POLISH, user 2027-01-01; queued for after the weekly reset)
- The Bluetooth "no device paired / not playing" screen shows the Amber tile logo (as in shell/js/dither.js / the wake
  animation's final frame) in place of the Bluetooth symbol. User confirmed: the Amber tile logo, not a recoloured BT symbol.
  EN+SV before/after screenshots.

## UX2-42 screen starts dimmed after reboot (POLISH, user 2027-01-01; queued for the wake pair after round 3)
- After a reboot the panel comes up dimmed. It should boot fully on (power "on"), with the dim/off/standby idle timers
  starting at boot. Likely the saved idle/power state or an idle clock measured from before the reboot. Test: boot -> power on.

## UX2-16 remainder (NEW FUNCTION, 2027-01-02; branch from main f2d8896)
- enc2 pair (impl-enc2 / rev-enc2). The encoder acceleration part of UX2-16 is done (5e238e1). What remains, per the design
  doc item UX2-16 (block m568eh1pc51.98468, Claude Doc container 3b351f8e-ee33-4179-98f1-b1042b31717a, node 90e93623-0be3 —
  read it first, it is the spec): letter jump on a held push in long lists, a longer NAV (encoder navigation) timeout, and the
  double-push shortcut. Owns the shell encoder/input code (shell/js/input.js, accel.js, focus/NAV code), a `/* impl-enc2 */`
  CSS block if a letter overlay is needed, and tests/shell/test_shell_enc2.py. wake.js's input hook in input.js must keep working.
  Volume rule unchanged: never clamp Volume.step; the accel cap stays in the shell. EN+SV screenshots for any visible UI
  (e.g. the letter indicator). If the doc leaves a behaviour open, pick the simplest and note it, or ask the lead.

## UX2-43 mouse pointer at boot (POLISH, user 2027-01-02; branch from main f2d8896)
- Reuses the dimhue pair (impl-dimhue / rev-dimhue). A mouse pointer is visible for a short while at boot. The kiosk must never
  show a pointer: find which layer draws it (sway seat cursor before Chromium starts, Chromium before its CSS loads, the
  greeter/getty) and hide it at that layer (e.g. sway `seat * hide_cursor` / an invisible cursor theme, plus `cursor:none`
  from the first paint in index.html). Owns the sway/kiosk config files in the repo (config/, install.sh lines for them) and
  index.html's head only for cursor CSS; not wake.js/main.js/input.js (enc2 pair owns input.js now). Touch must keep working.
  Pi read-only; the lead deploys. Tests where possible (config content, CSS cursor:none from first paint).

## UX2-44 · Encoder nav toggle (pair: impl-enc2 / rev-enc2, after the enc2 test fix lands)
User request 2027-01-02: a setting that turns encoder navigation on or off.
- On (default) means the encoder works as it does today.
- Off means the encoder is a plain remote:
  - turn = volume, keeping the accelerated volume step and the shell accel cap (never clamp Volume.step);
  - push = play/pause;
  - long push = power, meaning standby toggle (the lead's default, the user may change it);
  - no NAV mode, no focus cursor, no letter jump, no double-push back.
- A push while dimmed, off or in standby still only wakes, as today.
- A live setting: it applies at once, with no APPLY sub-menu. It is saved by the backend settings, so it survives a reboot. It sits next to the other input or display settings.
- EN and SV strings. Before and after screenshots in EN and SV go in .claude/screens/encnav/.
- Tests: shell tests for both modes; backend tests for persisting the setting.
- Owns: shell/js/input.js, shell/js/focus.js, the settings screen file, the backend setting and its tests. It doesn't touch wake.js or idle.py beyond reading power state.
- Decided 2027-01-02 (lead): with nav off, sheets, confirm pages and dialogs are touch-only; the knob only does volume, play/pause and standby. The backend skips `app_home` for a grabbed long push then.
