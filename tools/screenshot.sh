#!/bin/sh
# Screenshot the Pi's screen for debugging. Run over SSH as the login user (no backend needed):
#   ssh pi ~/amber/tools/screenshot.sh [out.png]   then   scp pi:/tmp/amber-shot.png .
OUT=${1:-/tmp/amber-shot.png}
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
SWAYSOCK=$(ls "$XDG_RUNTIME_DIR"/sway-ipc.*.sock 2>/dev/null | head -n1)
WAYLAND_DISPLAY=$(ls "$XDG_RUNTIME_DIR"/wayland-* 2>/dev/null | grep -v '\.lock$' | head -n1 | xargs -r basename)
[ -n "$WAYLAND_DISPLAY" ] || { echo "no wayland socket in $XDG_RUNTIME_DIR (is sway running?)" >&2; exit 1; }
export SWAYSOCK WAYLAND_DISPLAY
grim "$OUT" && echo "$OUT"
