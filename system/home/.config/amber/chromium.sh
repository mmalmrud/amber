#!/bin/sh
# Run Chromium with Amber's profile and extension. Used by shell.sh (kiosk) and by the backend (app.launch),
# so every window belongs to the same browser process: one login, one Widevine, one extension load.
# Usage: chromium.sh --app=URL [more chromium flags]
CHROMIUM=$(command -v chromium || command -v chromium-browser)
EXT={{AMBER_ROOT}}/shell/extension
# The Debian/Pi wrapper adds --load-extension=<system extensions> before our flags, and Chromium keeps only the
# LAST --load-extension, so ours replaces it. Re-add whatever the system provides to keep both.
SYS=$(ls -dm /usr/share/chromium/extensions/* 2>/dev/null | tr -d '\n ')
LOAD="$EXT${SYS:+,$SYS}"
# apps.user_agent: "mobile" (default; Spotify then serves its touch UI), "desktop" (no override) or a literal UA.
# Browser-wide: app windows join this process, so a per-window flag is not possible.
UA_SETTING={{AMBER_USER_AGENT}}
case "$UA_SETTING" in
    desktop) UA="" ;;
    mobile|"")
        VER=$("$CHROMIUM" --version 2>/dev/null | grep -o '[0-9][0-9]*' | head -n1)
        UA="Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${VER:-120}.0.0.0 Mobile Safari/537.36" ;;
    *) UA="$UA_SETTING" ;;
esac
echo "amber chromium.sh: --load-extension=$LOAD args: $*" >&2
exec "$CHROMIUM" --ozone-platform=wayland \
    --enable-wayland-ime --wayland-text-input-version=3 \
    --user-data-dir={{AMBER_ROOT}}/data/chromium-profile \
    --disk-cache-dir=/tmp/amber-chromium-cache \
    --load-extension="$LOAD" \
    ${UA:+"--user-agent=$UA"} \
    --noerrdialogs --disable-session-crashed-bubble --no-first-run --password-store=basic \
    --check-for-update-interval=31536000 \
    --autoplay-policy=no-user-gesture-required "$@"
