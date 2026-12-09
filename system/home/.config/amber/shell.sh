#!/bin/sh
# Start the Amber UI in Chromium kiosk mode once the backend answers; respawn if it exits.
until curl -sf http://127.0.0.1:8080/api/state >/dev/null; do sleep 0.5; done
while true; do
    {{AMBER_HOME}}/.config/amber/chromium.sh --app=http://127.0.0.1:8080/ --kiosk
    sleep 1
done
