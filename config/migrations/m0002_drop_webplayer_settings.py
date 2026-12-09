"""Schema 1 -> 2: the Chromium Spotify web player and its extension are gone (Spotify plays through Soloist).

Drops the settings only that code used: apps.user_agent, apps.extension_id, apps.spotify (mode, url, app_id, filter, zoom,
zoom_mode, osk_on_focus) and apps.youtube (YouTube will use mpv, not a Chromium window). apps.launcher, apps.shell and
apps.spotify_login stay. Empty `apps` sections left behind are removed too. Idempotent.
"""
REMOVED = ("user_agent", "extension_id", "spotify", "youtube")


def migrate(data, ctx):
    apps = data.get("apps")
    if isinstance(apps, dict):
        for key in REMOVED:
            apps.pop(key, None)
        if not apps:
            del data["apps"]
    return data
