#!/bin/sh
# Run Chromium with Amber's profile. Used by shell.sh (the UI window) and by the backend (the Spotify sign-in window), so
# every window belongs to the same browser process and shares one profile.
# Usage: chromium.sh --app=URL [more chromium flags]
CHROMIUM=$(command -v chromium || command -v chromium-browser)
exec "$CHROMIUM" --ozone-platform=wayland \
    --enable-wayland-ime --wayland-text-input-version=3 \
    --user-data-dir={{AMBER_ROOT}}/data/chromium-profile \
    --disk-cache-dir=/tmp/amber-chromium-cache \
    --default-background-color=ff000000 --noerrdialogs --disable-session-crashed-bubble --no-first-run --password-store=basic \
    --check-for-update-interval=31536000 \
    --disable-features=TouchDragAndContextMenu,Translate \
    --autoplay-policy=no-user-gesture-required "$@"
