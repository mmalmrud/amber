#!/bin/sh
# Start the Amber UI in a Chromium --app window (no --kiosk: it forces every window fullscreen, which hides the on-screen keyboard) once the backend answers; respawn if it exits.
until curl -sf http://127.0.0.1:8080/api/state >/dev/null; do sleep 0.5; done
while true; do
    {{AMBER_HOME}}/.config/amber/chromium.sh --app=http://127.0.0.1:8080/ &
    CHROMIUM_PID=$!
    # fallback for the invisible-until-painted shell window (sway config, opacity 0): show it after 20 s whatever the page does
    # (one short-lived sleeper per respawn; harmless: a no-op swaymsg when the window is already visible)
    ( sleep 20; swaymsg '[app_id="^chrome-127\.0\.0\.1__-"] opacity 1' >/dev/null 2>&1 ) &
    wait $CHROMIUM_PID
    sleep 1
done
