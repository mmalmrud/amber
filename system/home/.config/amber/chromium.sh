#!/bin/sh
# Run Chromium with Amber's profile. Used by shell.sh (the UI window) and by the backend (the Spotify sign-in window), so
# every window belongs to the same browser process and shares one profile.
# Usage: chromium.sh --app=URL [more chromium flags]
CHROMIUM=$(command -v chromium || command -v chromium-browser)
# Why each flag (a touch-only kiosk cannot dismiss prompts or undo gestures):
#   --overscroll-history-navigation=0   no edge-swipe back/forward that would leave the UI page
#   --disable-pinch                     no pinch zoom that would scale the fixed 960x544 layout
#   --disable-background-timer-throttling, --disable-renderer-backgrounding, --disable-backgrounding-occluded-windows
#                                       the UI window starts at opacity 0 and the sign-in window can cover it: Chromium must not
#                                       throttle its timers/renderer, or the UI would stall (clock, meters, websocket)
#   --disable-field-trial-config        no field-trial (A/B) overrides: the same behaviour on every boot
#   --disable-features=TouchDragAndContextMenu,Translate,HardwareMediaKeyHandling
#                                       no touch long-press menu or drag; no translate offer on the Swedish UI; Chromium does not take the media keys (no policy exists,
#                                       only this feature), so a knob or remote sending them reaches Amber
# Prompts and autofill are switched off by the managed policy /etc/chromium/policies/managed/amber.json (see docs/ARCHITECTURE.md).
# No mouse pointer, not even before the page CSS (cursor:none) loads: the invisible theme from system_files.blank_cursor_theme (UX2-43).
export XCURSOR_THEME=amber-blank XCURSOR_SIZE=24
exec "$CHROMIUM" --ozone-platform=wayland \
    --enable-wayland-ime --wayland-text-input-version=3 \
    --user-data-dir={{AMBER_ROOT}}/data/chromium-profile \
    --disk-cache-dir=/tmp/amber-chromium-cache \
    --default-background-color=ff000000 --noerrdialogs --disable-session-crashed-bubble --no-first-run --password-store=basic \
    --check-for-update-interval=31536000 \
    --disable-features=TouchDragAndContextMenu,Translate,HardwareMediaKeyHandling \
    --overscroll-history-navigation=0 --disable-pinch \
    --disable-background-timer-throttling --disable-renderer-backgrounding --disable-backgrounding-occluded-windows \
    --disable-field-trial-config \
    --autoplay-policy=no-user-gesture-required "$@"
