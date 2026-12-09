# DSP measurement results (on-Pi rig)

Date: 2026-12-09. Software under test: deployed f79d9b2 (src and config as deployed; tools from a04d48c).
Rig: panel headphone/test output -> (new cable) -> Behringer USB CODEC line-in in the Pi, 16-bit/48 kHz, recorded with
`arecord -D hw:CARD=CODEC,DEV=0`. Played through the main chain (`pw-play --target amber_loopback`), main volume -30 dB,
sweep -11 dBFS (sum -41 dB, inside the -40 dB guard). Tolerance 0.75 dB over 40-12500 Hz, measured relative to the `flat` run.
Run dir on the Pi: `~/amber/data/measure/20261209-232921/`.

## Rig facts
- Both channels present and equal: 1 kHz tone L -53.4 / R -53.5 dBFS, sweep gain L -34.4 / R -34.5 dB, response L/R within 0.15 dB.
- **L and R are swapped in the loop** (the L sweep arrives on the capture's second channel). analyze.py now detects and corrects this
  (`channels_swapped` in the JSON, a NOTE in the report). Cause is the cable/adapter wiring or the panel output; not determined.
- Peak -43 dBFS (no clipping). Noise floor -69.8 dBFS. Sweep SNR is limited by the -40 dB level guard; a mains hum line at 50 Hz
  (about -75 dBFS) makes the 50 Hz point scatter by +-0.3 dB between runs. THD+N, crosstalk and polarity are not meaningful at this SNR
  (the sync click is below the noise, so the polarity value is not trustworthy).
- Analog path roll-off (in `flat`, relative to 1 kHz): -0.8 dB at 8 kHz, -1.8 dB at 12.5 kHz, -3.3 dB at 16 kHz, -16 dB at 20 kHz;
  -2 dB at 20 Hz. Cancelled in the other cases by the flat reference.

## Cases (max |measured - expected| over 40-12500 Hz, worst of L/R)
| case | max dev (dB) | at | result |
|---|---|---|---|
| flat (reference, judged on L/R match) | 0.08 L/R diff | - | pass |
| band1_plus6 | 0.60 | 50 Hz | pass |
| band1_minus6 | 0.50 | 40 Hz | pass (failed once at 0.82 in an earlier run: 50 Hz hum scatter) |
| band2_plus6 | 0.60 | 50 Hz | pass |
| band2_minus6 | 0.22 | 50 Hz | pass |
| band3_plus6 | 0.55 | 50 Hz | pass |
| band3_minus6 | 0.15 | 1 kHz | pass |
| band4_plus6 | 0.22 | 50 Hz | pass |
| band4_minus6 | 0.13 | 3.15 kHz | pass |
| band5_plus6 | 0.28 | 50 Hz | pass |
| band5_minus6 | 0.41 | 50 Hz | pass |
| bass_plus6 | 0.27 | 50 Hz | pass |
| bass_minus6 | 0.78 | 50 Hz (R) | FAIL by 0.03 dB, at the hum bin; rig-limited |
| treble_plus6 | 0.73 | 50 Hz (R) | pass (marginal, same bin) |
| treble_minus6 | 0.43 | 50 Hz | pass |
| balance_plus6 | 0.43 | 50 Hz | pass |
| balance_minus6 | 0.14 | 2 kHz | pass |
| eq_boost_for_comparison | 0.23 | 50 Hz | pass |
| bypass_level_match | 0.66 | 50 Hz (R) | pass |
| preset_flat | 0.42 | 50 Hz | pass |
| preset_warm | 0.34 | 50 Hz | pass |
| preset_bright | 0.40 | 50 Hz | pass |
| preset_vocal | 0.29 | 50 Hz | pass |
| preset_loudness | 0.16 | 40 Hz / 2 kHz | pass |
| sub_mono, sub_stereo | - | - | not run (need hardware.test_output.pair=sub and a camilladsp restart) |

Almost every worst point is the 50 Hz bin, which is mains hum plus low sweep energy under the level guard: rig, not generator or CamillaDSP.
Away from 50 Hz the deviations are 0.1-0.4 dB, so the generator's expected curves and CamillaDSP agree with the measurement.
