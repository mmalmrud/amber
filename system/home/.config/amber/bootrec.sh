#!/bin/sh
# One-shot boot recorder for hunting display glitches (white flash, flicker). Started by the sway config; does nothing unless the
# flag file exists:  touch {{AMBER_ROOT}}/data/bootrec.flag  then reboot.
# It consumes the flag, then screenshots the compositor output as fast as grim allows for 45 s into
# {{AMBER_ROOT}}/data/bootrec/<date>/<epoch.ms>.ppm (240x136, about 8 per second, ~40 MB) (compare with `journalctl -b -o short-precise`, same wall clock), and stops.
# Inspect on a workstation:  for f in *.ppm; do echo $f $(magick $f -format '%[fx:mean]' info:); done
# It cannot see what happens before sway starts (firmware, kernel console, HDMI resync): a flash seen on the panel but absent from
# the frames is the panel or the signal, not software.
DATA={{AMBER_ROOT}}/data
FLAG=$DATA/bootrec.flag
[ -f "$FLAG" ] || exit 0
rm -f "$FLAG"                                   # one boot only, even if this script dies
OUT=$DATA/bootrec/$(date +%Y%m%d-%H%M%S)
mkdir -p "$OUT" || exit 0
date +%s.%N > "$OUT/started"
end=$(( $(date +%s) + 45 ))
while [ "$(date +%s)" -lt "$end" ]; do
    grim -t ppm -s 0.25 "$OUT/$(date +%s.%N | cut -c1-14).ppm" 2>/dev/null || sleep 0.05
done
