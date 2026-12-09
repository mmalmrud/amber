-- WirePlumber 0.4 (Bookworm): same as ../wireplumber.conf.d/51-amber.conf
-- (disables every ALSA card, including the Pi's vc4-hdmi audio; the loopback sink is not a card)
alsa_monitor.rules = alsa_monitor.rules or {}
table.insert(alsa_monitor.rules, {
  matches = { { { "device.name", "matches", "alsa_card.*" } } },
  apply_properties = { ["device.disabled"] = true },
})
