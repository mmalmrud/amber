#!/bin/sh
# Start the Amber UI in Chromium kiosk mode once the backend answers; respawn if it exits.
until curl -sf http://127.0.0.1:8080/api/state >/dev/null; do sleep 0.5; done
CHROMIUM=$(command -v chromium || command -v chromium-browser)
while true; do
    "$CHROMIUM" --app=http://127.0.0.1:8080/ --kiosk --ozone-platform=wayland \
        --user-data-dir={{AMBER_ROOT}}/data/chromium-profile \
        --disk-cache-dir=/tmp/amber-chromium-cache \
        --noerrdialogs --disable-session-crashed-bubble --no-first-run --password-store=basic \
        --check-for-update-interval=31536000 \
        --autoplay-policy=no-user-gesture-required
    sleep 1
done
