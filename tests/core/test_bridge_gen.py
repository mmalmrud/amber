"""Output bridges (generator side): which devices get a bridge, the bridge config (rate, resampler, format, dither), the
main config with extra blocks, latency compensation, and that no mapped extras leave today's config text alone."""
import copy

import pytest
import yaml

from amber import camilla_gen as g
from amber import settings

DAC = "alsa:sndrpihifiberry"
CODEC = "usb:08bb:2902@usb1/1-2"
OTHER = "usb:1234:abcd:SER1"


def out(device=DAC, channels=(0, 1), trim=0.0, delay=0.0, mute=False):
    return {"device": device, "channels": list(channels), "trim_db": trim, "delay_ms": delay, "mute": mute}


def card(name="USB Audio CODEC", card_id="CODEC", rates=(32000, 44100, 48000), formats=("S16_LE", "S8", "U8"), channels=2):
    return {"name": name, "card_id": card_id, "channels": channels, "rates": list(rates), "formats": list(formats),
            "role": "extra", "last_seen": None, "kind": "usb"}


@pytest.fixture
def cfg(env):
    c = settings.effective()
    c["hardware"]["dac_present"] = True
    c["devices"][CODEC] = card()
    return c


def plans(c, active="mapped"):
    return g.bridge_plans(c, set(g.extra_devices(c)) if active == "mapped" else active)


def extra_plans(c):
    return [p for p in plans(c) if p.role == "extra"]


def with_rear(cfg, **kw):
    c = copy.deepcopy(cfg)
    c["outputs"]["extra"] = {"rear": out(CODEC, (0, 1), **kw)}
    return c


# ------------------------------------------------------------------ helpers

def test_slug_is_unit_safe():
    assert g.bridge_slug(CODEC) == "usb-08bb-2902-usb1-1-2"
    assert g.bridge_slug("usb:1234:abcd:SER 1/x") == "usb-1234-abcd-ser-1-x"
    assert g.bridge_slug("alsa:Foo_Bar") == "alsa-foo-bar"


@pytest.mark.parametrize("main,rates,want", [
    (44100, [32000, 44100, 48000], 44100),        # the card has the main rate
    (44100, [48000], 48000),                       # 48 k only: the rate above
    (44100, [16000, 48000, 96000], 48000),         # lowest above
    (96000, [44100, 48000], 48000),                # nothing above: the highest
    (44100, [], 44100),                            # unknown: no resampling
])
def test_card_rate_preference(main, rates, want):
    assert g.card_rate(main, rates) == want


@pytest.mark.parametrize("formats,want", [
    (["S16_LE", "S8"], "S16LE"), (["S16_LE", "S32_LE"], "S32LE"), (["S24_3LE", "S16_LE"], "S24LE3"),
    (["S24_LE", "S24_3LE"], "S24LE"), ([], "S16LE"), (["U8"], "S16LE")])
def test_card_format_preference(formats, want):
    assert g.card_format(formats) == want


# ------------------------------------------------------------------ plans and bridge configs

def test_no_extras_no_bridges_not_even_for_the_primary(cfg):
    assert plans(cfg) == []
    assert g.extra_devices(cfg) == []


def test_codec_bridge_is_44k_s16_with_dither(cfg):
    plan, = extra_plans(with_rear(cfg))
    assert (plan.device, plan.slug, plan.card_id, plan.slot, plan.channels, plan.role) == (CODEC, "usb-08bb-2902-usb1-1-2", "CODEC", 1, 2, "extra")
    assert plan.capture_device == "amber_multi_leg_8_1_1_44100_S32LE" and plan.capture_format == "S32LE"
    assert (plan.rate, plan.main_rate, plan.resample, plan.format, plan.dither) == (44100, 44100, False, "S16LE", True)
    conf = g.render_bridge(plan)
    d = conf["devices"]
    assert d == {"samplerate": 44100, "chunksize": 1024, "queuelimit": 4, "enable_rate_adjust": True,
                 "resampler": {"type": "AsyncSinc", "profile": "Balanced"},
                 "capture": {"type": "Stdin", "channels": 2, "format": "S32LE"},
                 "playback": {"type": "Alsa", "channels": 2, "device": "hw:CARD=CODEC,DEV=0", "format": "S16LE"}}
    assert "capture_samplerate" not in d       # same rate: the resampler only follows the card clock
    assert conf["filters"]["dither"]["parameters"] == {"type": "Flat", "amplitude": 1.0, "bits": 16}
    assert conf["pipeline"] == [{"type": "Filter", "channels": [0, 1], "names": ["dither"]}]
    assert "mixers" not in conf


def test_card_without_main_rate_converts_in_the_same_async_resampler(cfg):
    cfg["devices"][CODEC] = card(rates=(48000,))
    plan, = extra_plans(with_rear(cfg))
    d = g.render_bridge(plan)["devices"]
    assert (d["samplerate"], d["capture_samplerate"], d["resampler"]) == (48000, 44100, {"type": "AsyncSinc", "profile": "Balanced"})
    assert d["enable_rate_adjust"] is True


def test_24_bit_card_needs_no_dither(cfg):
    cfg["devices"][CODEC] = card(formats=("S16_LE", "S32_LE"))
    plan, = extra_plans(with_rear(cfg))
    conf = g.render_bridge(plan)
    assert plan.format == "S32LE" and not plan.dither
    assert "filters" not in conf and "pipeline" not in conf


def test_16_bit_main_output_makes_16_bit_legs_and_no_second_dither(cfg):
    cfg["audio"]["output_bits"] = 16
    plan, = extra_plans(with_rear(cfg))
    assert plan.capture_format == "S16LE" and plan.format == "S16LE" and not plan.dither


def test_test_output_format_is_the_leg_format(cfg):
    cfg["hardware"].update(dac_present=False)
    cfg["hardware"]["test_output"]["enabled"] = True
    plan, = extra_plans(with_rear(cfg))
    assert plan.capture_format == cfg["hardware"]["test_output"]["format"] == "S16LE" and not plan.dither


def test_primary_bridge_plays_the_dac_in_its_own_format_without_dither_or_resampling(cfg):
    primary, rear = plans(with_rear(cfg))
    assert (primary.device, primary.card_id, primary.channels, primary.playback_device) == (DAC, "sndrpihifiberry", 8, "hw:sndrpihifiberry")
    assert (primary.format, primary.capture_format, primary.dither, primary.resample) == ("S32LE", "S32LE", False, False)
    conf = g.render_bridge(primary)
    assert conf["devices"]["capture"] == {"type": "Stdin", "channels": 8, "format": "S32LE"}
    assert primary.capture_device == "amber_multi_leg_8_1_0_44100_S32LE"
    assert conf["devices"]["playback"] == {"type": "Alsa", "channels": 8, "device": "hw:sndrpihifiberry", "format": "S32LE"}
    assert conf["devices"]["enable_rate_adjust"] is True and "filters" not in conf


def test_primary_bridge_of_the_hdmi_test_output_mixdown(cfg):
    cfg["hardware"].update(dac_present=False)
    cfg["hardware"]["test_output"]["enabled"] = True
    primary, rear = plans(with_rear(cfg))
    assert (primary.channels, primary.playback_device, primary.format, primary.card_id) == (2, "hdmi:CARD=vc4hdmi0,DEV=0", "S16LE", "vc4hdmi0")
    assert primary.capture_device == "amber_multi_leg_2_1_0_44100_S16LE" and not primary.dither and rear.slot == 1


def test_bridge_files_carry_the_port_and_the_capture_for_the_unit(cfg):
    plan, = extra_plans(with_rear(cfg))
    files = g.bridge_files(plan, 1241)
    assert files["bridge-usb-08bb-2902-usb1-1-2.env"] == (
        "AMBER_BRIDGE_PORT=1241\nAMBER_BRIDGE_CAPTURE=amber_multi_leg_8_1_1_44100_S32LE\nAMBER_BRIDGE_FORMAT=S32_LE\n"
        "AMBER_BRIDGE_CHANNELS=2\nAMBER_BRIDGE_RATE=44100\n")
    text = files["bridge-usb-08bb-2902-usb1-1-2.yml"]
    assert text.startswith(g.HEADER) and yaml.safe_load(text) == g.render_bridge(plan)


def test_primary_gets_leg_0_and_two_cards_get_the_next_legs_in_output_order(cfg):
    c = with_rear(cfg)
    c["devices"][OTHER] = card("Other", "Other", rates=(44100,), formats=("S32_LE",))
    c["outputs"]["extra"]["aux"] = out(OTHER, (0, 1))
    ps = plans(c)
    assert [(p.slug, p.role, p.slot, p.capture_device) for p in ps] == [
        ("alsa-sndrpihifiberry", "primary", 0, "amber_multi_leg_8_2_0_44100_S32LE"),
        ("usb-1234-abcd-ser1", "extra", 1, "amber_multi_leg_8_2_1_44100_S32LE"),
        ("usb-08bb-2902-usb1-1-2", "extra", 2, "amber_multi_leg_8_2_2_44100_S32LE")]   # "aux" sorts before "rear"
    assert g.layout(c, {CODEC, OTHER}).bases == {DAC: 0, OTHER: 8, CODEC: 10}


# ------------------------------------------------------------------ the main config

def test_inactive_device_is_not_rendered(cfg):
    c = with_rear(cfg)
    assert g.render(c, "sub_off", active=set()) == g.render(cfg, "sub_off")
    assert g.render(c, "sub_off", active={CODEC})["mixers"]["to10"]["channels"]["out"] == 10
    assert g.bridge_plans(c, active=set()) == [] and g.bridge_plans(c) == []


def test_master_switch_off_renders_no_extras(cfg):
    c = with_rear(cfg)
    c["outputs"]["extra_enabled"] = False
    assert g.render(c, "sub_off", active={CODEC}) == g.render(cfg, "sub_off")
    assert g.bridge_plans(c, active={CODEC}) == []


def test_without_a_playback_clock_extras_are_not_rendered(cfg):
    c = with_rear(cfg)
    c["hardware"]["dac_present"] = False                  # no DAC and no test output: the main output is a file
    plain = copy.deepcopy(cfg)
    plain["hardware"]["dac_present"] = False
    conf = g.render(c, "sub_off", active={CODEC})
    assert conf == g.render(plain, "sub_off") and conf["devices"]["playback"]["type"] == "File"
    assert g.bridge_plans(c, active={CODEC}) == []


def test_only_the_first_two_channels_of_an_extra_card_are_bridged(cfg):
    c = with_rear(cfg)
    c["outputs"]["extra"]["rear"]["channels"] = [2, 3]
    with pytest.raises(ValueError, match="only the first 2 channels"):
        g.layout(c, {CODEC})


def test_main_playback_is_the_multi_device_of_legs_while_extras_run(cfg):
    pb = g.render(with_rear(cfg), "sub_off", active={CODEC})["devices"]["playback"]
    assert pb == {"type": "Alsa", "channels": 10, "device": "amber_multi_8_1", "format": "S32LE"}
    c = with_rear(cfg)
    c["outputs"]["extra"]["front"] = out(OTHER, (0, 1))
    c["devices"][OTHER] = card("Other", "Other")
    assert g.render(c, "sub_off", active={CODEC, OTHER})["devices"]["playback"]["device"] == "amber_multi_8_2"
    assert g.render(cfg, "sub_off")["devices"]["playback"]["device"] == "hw:sndrpihifiberry"


def test_test_output_with_extras_mixes_down_the_pair_and_passes_the_blocks(cfg):
    c = with_rear(cfg)
    c["hardware"].update(dac_present=False)
    c["hardware"]["test_output"].update(enabled=True)
    conf = g.render(c, "sub_off", active={CODEC})
    assert conf["devices"]["playback"] == {"type": "Alsa", "channels": 4, "device": "amber_multi_2_1", "format": "S16LE"}
    m = conf["mixers"]["test_out"]
    assert m["channels"] == {"in": 10, "out": 4}
    assert [(x["dest"], x["sources"][0]["channel"]) for x in m["mapping"]] == [(0, 0), (1, 1), (2, 8), (3, 9)]


def test_multi_asound_is_one_loopback_subdevice_with_a_snoop_and_a_route_per_leg(cfg):
    text = g.multi_asound("amber_multi", "Loopback2")
    assert "type multi" not in text and "timer" not in text.replace("timer_source)", "")
    for pc in (2, 8):
        for legs in (1, 2, 3, 4):
            block = text[text.index(f"pcm.amber_multi_{pc}_{legs} {{"):]
            block = block[:block.index("\n}\n")]
            assert 'card "Loopback2"' in block and "device 1" in block and "subdevice 0" in block      # all channels, one cable
    snoop = text[text.index("pcm.amber_multi_snoop_8_2_44100_S32LE {"):]
    snoop = snoop[:snoop.index("\n}\n")]
    assert 'slave { pcm "hw:Loopback2,0,0"  channels 12  format S32_LE  rate 44100  period_size 512  buffer_size 4096 }' in snoop
    leg2 = text[text.index("pcm.amber_multi_leg_8_2_2_44100_S32LE {"):]
    leg2 = leg2[:leg2.index("\n}\n")]
    assert "type route" in leg2 and 'pcm "amber_multi_snoop_8_2_44100_S32LE"  channels 12' in leg2
    assert "ttable.0.10 1" in leg2 and "ttable.1.11 1" in leg2 and "ttable.2" not in leg2
    leg0 = text[text.index("pcm.amber_multi_leg_8_2_0_44100_S32LE {"):]
    assert "ttable.7.7 1" in leg0[:leg0.index("\n}\n")]
    assert "pcm.amber_multi_leg_2_1_1_96000_S16LE {" in text and "pcm.amber_multi_leg_2_4_4_48000_S32LE {" in text
    keys = [int(x.split()[1]) for x in text.splitlines() if x.strip().startswith("ipc_key")]
    assert len(keys) == len(set(keys))                                  # one shared-memory key per snoop


def test_every_planned_bridge_capture_name_is_defined_in_the_asound_file(cfg):
    text = g.multi_asound("amber_multi", "Loopback2")
    c = with_rear(cfg)
    c["devices"][OTHER] = card("Other", "Other", rates=(44100,), formats=("S32_LE",))
    c["outputs"]["extra"]["aux"] = out(OTHER, (0, 1))
    for conf in (c, with_rear(cfg)):
        for rate in (44100, 48000, 96000):
            for bits in (16, 24):
                conf["audio"].update(sample_rate=rate, output_bits=bits)
                for p in plans(conf):
                    assert f"pcm.{p.capture_device} {{" in text


def test_without_an_active_set_nothing_extra_is_rendered(cfg):
    assert g.render(with_rear(cfg), "sub_off") == g.render(cfg, "sub_off")


def test_trim_delay_mute_of_the_extra_output_are_in_the_main_config(cfg):
    conf = g.render(with_rear(cfg, trim=-3.0, delay=4.0, mute=True), "sub_off", active={CODEC})
    assert conf["filters"]["out_rear_trim"]["parameters"] == {"gain": -3.0, "scale": "dB", "inverted": False, "mute": True}
    assert conf["filters"]["out_rear_delay"]["parameters"]["delay"] == 4.0
    steps = [s["names"] for s in conf["pipeline"] if s["type"] == "Filter" and s["channels"] == [8]]
    assert any("out_rear_trim" in n and "out_rear_delay" in n for n in steps)


def test_bridge_latency_delays_the_primary_outputs_only_while_extras_run(cfg):
    c = with_rear(cfg, delay=1.5)
    c["outputs"]["bridge_latency_ms"] = 60.0
    on = g.render(c, "sub_off", active={CODEC})
    assert on["filters"]["out_mains_delay"]["parameters"]["delay"] == 60.0
    assert on["filters"]["out_headphones_delay"]["parameters"]["delay"] == 60.0
    assert on["filters"]["out_rear_delay"]["parameters"]["delay"] == 1.5        # the extra card is the late one
    off = g.render(c, "sub_off", active=set())
    assert not [k for k in off["filters"] if k.endswith("_delay") and k.startswith("out_")]
    assert off == g.render(cfg, "sub_off")                                       # nothing mapped/active: today's config
    c["outputs"]["mains"]["delay_ms"] = 2.0
    assert g.render(c, "sub_off", active={CODEC})["filters"]["out_mains_delay"]["parameters"]["delay"] == 62.0


def test_default_bridge_latency_is_the_measured_15_ms(cfg):
    assert settings.load_defaults()["outputs"]["bridge_latency_ms"] == 15.0
    conf = g.render(with_rear(cfg), "sub_off", active={CODEC})
    assert conf["filters"]["out_mains_delay"]["parameters"]["delay"] == 15.0


def test_zero_bridge_latency_keeps_the_primary_untouched(cfg):
    cfg["outputs"]["bridge_latency_ms"] = 0.0
    conf = g.render(with_rear(cfg), "sub_off", active={CODEC})
    assert "out_mains_delay" not in conf["filters"]
