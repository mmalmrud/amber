"""Schema 2 -> 3: flexible output routing (docs/ARCHITECTURE.md, "Output model").

hardware.channel_map and hardware.dac_device are gone. The DAC8x is now a primary entry of the device registry
(`devices`, id alsa:<card id>) and mains / vu / sub / headphones are logical outputs (`outputs.*`) that point at it.
defaults.json already carries the factory layout (1-2 mains, 3-4 VU, 5-6 sub, 7-8 headphones on alsa:sndrpihifiberry),
so only a user who changed channel_map or dac_device gets overrides, written in full (an output is replaced as a whole):

  hardware.channel_map.<name>  -> outputs.<name>.channels   (zero-based, same numbers)
  hardware.dac_device          -> a primary registry entry for that card ("hw:CARD=x,DEV=0" and "hw:x" both mean card x);
                                  the factory entry is demoted to role "extra" (it stays registered, with no outputs)
  hardware.test_output.*       unchanged: the HDMI test output stays a separate switch.

Idempotent; the rendered CamillaDSP config of the migrated settings is the same as before (tests/core/test_outputs_migration.py).
"""
import re

FACTORY_ID = "alsa:sndrpihifiberry"
FACTORY_CARD = "sndrpihifiberry"
FIXED = ("mains", "vu", "sub", "headphones")


def _card_of(dev):
    """ALSA card id out of 'hw:sndrpihifiberry', 'hw:CARD=x,DEV=0', 'plughw:x'; None when it is not a plain hw device."""
    if not isinstance(dev, str):
        return None
    m = re.match(r"^(?:plug)?hw:(?:CARD=)?([A-Za-z0-9_.-]+)", dev)
    return m.group(1) if m else None


def migrate(data, ctx):
    hw = data.get("hardware")
    if not isinstance(hw, dict):
        return data
    cmap = hw.pop("channel_map", None)
    dac = hw.pop("dac_device", None)
    if not hw:
        del data["hardware"]
    card = _card_of(dac) if dac is not None else None
    device = FACTORY_ID
    if dac is not None and card and card != FACTORY_CARD:
        device = f"alsa:{card}"
        reg = data.setdefault("devices", {})
        reg[FACTORY_ID] = {"name": "HiFiBerry DAC8x", "card_id": FACTORY_CARD, "channels": 8, "rates": [44100, 48000, 88200, 96000, 176400, 192000],
                           "formats": ["S32_LE"], "role": "extra", "last_seen": None}
        reg[device] = {"name": card, "card_id": card, "channels": 8, "rates": [44100, 48000, 88200, 96000, 176400, 192000],
                       "formats": ["S32_LE"], "role": "primary", "last_seen": None}
    if isinstance(cmap, dict) or device != FACTORY_ID:
        cmap = cmap if isinstance(cmap, dict) else {}
        factory = {"mains": [0, 1], "vu": [2, 3], "sub": [4, 5], "headphones": [6, 7]}
        outs = data.setdefault("outputs", {})
        for name in FIXED:
            chans = cmap.get(name, factory[name])
            if chans == factory[name] and device == FACTORY_ID:
                continue
            outs[name] = {"device": device, "channels": list(chans), "trim_db": 0.0, "delay_ms": 0.0, "mute": False}
        if not outs:
            del data["outputs"]
    return data
