"""Room-correction maths on synthetic rooms with known modes: sweep deconvolution, smoothing, calibration files, averaging, the PEQ fit and its guard rails."""
import numpy as np
import pytest

from amber import rcmath as m

FS = 48000
G = m.GRID
MODES = [(45.0, 8.0, 3.0), (110.0, 6.0, 3.0), (160.0, -4.0, 2.0)]       # freq, gain dB, Q


def room_db(f, modes=MODES):
    d = np.zeros_like(f, dtype=float)
    for f0, g, q in modes:
        d += m.peq_response(f, f0, q, g)
    return d


def record(modes=MODES, noise=1e-5, level=-20.0, sweep_s=6.0, delay=2000, seed=0):
    nfft = 1 << 16
    f = np.fft.rfftfreq(nfft, 1 / FS)
    f[0] = 1
    ir = np.roll(np.fft.irfft(10 ** (room_db(f, modes) / 20), nfft), delay) * 0.5
    sig = np.concatenate([np.zeros(24000), m.sweep(sweep_s, FS, level_db=level), np.zeros(96000)])
    rng = np.random.default_rng(seed)
    return m.fft_convolve(sig, ir)[:len(sig)] + rng.standard_normal(len(sig)) * noise


def response(modes=MODES, **kw):
    r = m.impulse_response(record(modes, **kw), FS, 6.0, kw.get("level", -20.0))
    return r, m.smoothed_response(r["ir"], FS)


def test_deconvolution_recovers_the_room_and_the_delay():
    r, resp = response()
    assert r["delay_s"] == pytest.approx(0.5 + 2000 / FS, abs=0.002)        # 0.5 s of leading silence plus the room's delay
    err = np.abs(m.normalise(resp) - m.normalise(room_db(G)))
    band = (G > 30) & (G < 5000)
    assert np.max(err[band]) < 3.5                                           # smoothing (1/6 oct) of Q=3 modes costs about 1 dB
    assert np.mean(err[band]) < 0.5
    assert r["snr_db"] > 60 and not r["clipped"] and r["noise_dbfs"] < -90


def test_absolute_gain_is_relative_to_the_level_played():
    _, resp = response()
    _, resp2 = response(level=-35.0)
    assert float(np.mean(resp[m.ref_mask()] - resp2[m.ref_mask()])) == pytest.approx(0.0, abs=0.3)   # the sweep level cancels


def test_clipping_and_noise_are_reported():
    rec = record() * 40000
    assert m.impulse_response(rec, FS, 6.0, -20.0)["clipped"]
    clean, _ = response()
    noisy, _ = response(noise=3e-3, level=-40.0)
    assert noisy["snr_db"] < clean["snr_db"] - 30


def test_smoothing_of_a_unit_impulse_is_flat():
    ir = np.zeros(4096)
    ir[0] = 1.0
    assert m.smoothed_response(ir, FS) == pytest.approx(np.zeros(len(G)), abs=1e-6)


CAL = '"Sens Factor =-1.378dB, AGain =18dB, SERNO: 7012345"\n' + "\n".join(
    f"{f:g}\t{(-1.5 + 0.0002 * f) if f < 1000 else 0.2:.3f}" for f in [20 * 1.12 ** i for i in range(0, 62)] if f <= 20500)


def test_calibration_file_parsing_and_header():
    cal = m.parse_cal(CAL.encode())
    assert cal["serial"] == "7012345" and cal["sens_factor_db"] == -1.378 and cal["again_db"] == 18
    assert cal["f_lo"] == 20 and cal["f_hi"] > 18000 and len(cal["freqs"]) > 50
    assert not m.cal_on_grid(None).any()
    on = m.cal_on_grid(cal)
    assert on.shape == G.shape and on[0] == pytest.approx(-1.5, abs=0.05) and abs(on[-1] - 0.2) < 0.01


def rows(freqs, v=0):
    return "\n".join(f"{f} {v}" for f in freqs)


GOOD = [20, 30, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]


@pytest.mark.parametrize("text,why", [
    ("hello world", "NO FREQUENCY"),
    (rows(range(100, 5000, 100)), "COVER 20 HZ"),
    (rows(GOOD[:6]) + "\n1000 50\n" + rows(GOOD[7:]), "OUT OF RANGE|INCREASE"),
    (rows([20, 30, 50, 100, 200, 150, 500, 1000, 2000, 5000, 10000, 20000]), "INCREASE"),
    (rows(GOOD) + "\nabc def", "BAD LINE"),
])
def test_calibration_file_rejections(text, why):
    with pytest.raises(m.CalError, match=why):
        m.parse_cal(text.encode())


def test_calibration_file_range_check_names_the_limit():
    with pytest.raises(m.CalError, match="OUT OF RANGE"):
        m.parse_cal((rows([20, 30, 50, 100, 200, 500]) + "\n" + rows([1000], 50) + "\n" + rows(GOOD[7:])).encode())


def test_calibration_file_size_and_binary_are_refused():
    with pytest.raises(m.CalError, match="TOO LARGE"):
        m.parse_cal(b"1 1\n" * 70000)
    with pytest.raises(m.CalError, match="NOT A TEXT"):
        m.parse_cal(b"\x00\x01\x02" * 20)


def test_calibration_is_removed_from_the_measurement():
    cal = m.parse_cal(CAL.encode())
    base = room_db(G)
    raw = base + m.cal_on_grid(cal)                      # the mic colours the measurement
    with_cal = m.design([raw], cal=cal, max_hz=300)
    without = m.design([raw], cal=None, max_hz=300)
    assert np.max(np.abs(with_cal["measured"] - m.normalise(base))) < 0.01
    assert np.max(np.abs(without["measured"] - m.normalise(base))) > 0.1


def test_position_average_is_power_based_and_flags_an_outlier():
    base = room_db(G)
    good = [base + np.random.default_rng(i).normal(0, 0.3, len(G)) + i for i in range(3)]       # level differs per position: ignored
    out = room_db(G, [(60.0, -14.0, 1.5), (90, 12, 2)])
    assert m.average_positions(good + [out], G)["outliers"] == [3]
    assert m.average_positions(good, G)["outliers"] == []
    a, b = np.zeros(len(G)), np.zeros(len(G))
    b[(G > 100) & (G < 110)] = -40.0                      # a null at one position only
    p = m.average_positions([a, b], G)["avg"]
    assert p[(G > 100) & (G < 110)].max() > -4            # power average: the null does not drag the mean down to -20


def test_targets_are_zero_in_the_reference_band_and_shaped_below():
    for n in m.TARGETS:
        assert float(np.mean(m.target_curve(n)[m.ref_mask()])) == pytest.approx(0.0, abs=1e-9)
    assert not m.target_curve("flat").any()
    assert m.target_curve("harman")[0] > m.target_curve("warm")[0] > 1.5
    with pytest.raises(ValueError):
        m.target_curve("nope")


def fit(modes=MODES, **kw):
    return m.design([room_db(G, modes)], **kw)


def test_fit_cuts_the_modal_peaks_and_improves_the_response():
    d = fit(max_hz=300)
    band = (G >= 25) & (G <= 300)
    before = np.sqrt(np.mean(d["measured"][band] ** 2))
    after = np.sqrt(np.mean(d["corrected"][band] ** 2))
    assert after < before * 0.5
    assert any(40 <= round(b["freq"]) <= 50 for b in d["bands"] if b["gain"] < 0)       # the 45 Hz room mode is cut
    assert d["issues"] == []


def test_fit_respects_the_guard_rails():
    d = fit(max_hz=300, max_boost_db=2.0)
    for b in d["bands"]:
        assert 25 <= b["freq"] <= 300 and b["gain"] <= 2.0 and b["gain"] >= -m.MAX_CUT_DB and m.Q_MIN <= b["q"] <= m.Q_MAX
        assert b["gain"] <= 0 or b["q"] <= m.BOOST_Q_MAX
    assert len(d["bands"]) <= m.MAX_BANDS
    assert np.max(m.composite(d["bands"])) + d["preamp_db"] <= m.MAX_TOTAL_GAIN_DB + 0.1
    assert all(b["gain"] <= 0 for b in fit(max_boost_db=0.0)["bands"])


def test_fit_stays_inside_the_frequency_limits():
    d = fit(max_hz=100, min_hz=40)
    assert d["bands"] and all(40 <= b["freq"] <= 100 for b in d["bands"])


def test_a_narrow_null_is_never_boosted():
    d = m.design([room_db(G, [(80.0, -14.0, 9.0)])], max_hz=300, max_boost_db=6.0)
    assert not [b for b in d["bands"] if b["gain"] > 0 and abs(b["freq"] - 80) < 15]


def test_a_flat_room_needs_no_correction():
    d = m.design([np.zeros(len(G))], max_hz=300)
    assert d["bands"] == [] and d["preamp_db"] == 0.0


def test_target_curve_is_followed_within_the_boost_cap():
    d = m.design([np.zeros(len(G))], target="harman", max_hz=300, max_boost_db=6.0)
    assert d["bands"] and d["bands"][0]["gain"] > 0
    assert max(b["gain"] for b in d["bands"]) <= 6.0


def test_guard_issues_catch_violations_independently_of_the_fit():
    ok = [{"freq": 50.0, "q": 3.0, "gain": -4.0}]
    kw = dict(min_hz=25, max_hz=300, max_boost_db=3.0)
    assert m.guard_issues(ok, 0.0, **kw) == []
    assert "BOOST" in m.guard_issues([{"freq": 50.0, "q": 2.0, "gain": 5.0}], -5.0, **kw)[0]
    assert any("OUTSIDE" in i for i in m.guard_issues([{"freq": 900.0, "q": 2.0, "gain": -3.0}], 0.0, **kw))
    assert any("OUTSIDE" in i for i in m.guard_issues([{"freq": 10.0, "q": 2.0, "gain": -3.0}], 0.0, **kw))
    assert any("NARROW" in i for i in m.guard_issues([{"freq": 50.0, "q": 4.0, "gain": 2.0}], -2.0, **kw))
    assert any("TOTAL GAIN" in i for i in m.guard_issues([{"freq": 50.0, "q": 2.0, "gain": 3.0}], 0.0, **kw))
    assert any("CUT" in i for i in m.guard_issues([{"freq": 50.0, "q": 2.0, "gain": -20.0}], 0.0, **kw))
    assert any("MORE THAN" in i for i in m.guard_issues(ok * 11, 0.0, **kw))
    assert any("PREAMP" in i for i in m.guard_issues(ok, 1.0, **kw))


def test_camilla_filter_round_trip_and_preamp():
    bands = [{"freq": 45.0, "q": 3.0, "gain": -4.5}, {"freq": 110.0, "q": 2.0, "gain": 2.0}]
    fl = m.camilla_filters(bands, -2.0)
    assert fl[0]["type"] == "Gain" and fl[0]["parameters"]["gain"] == -2.0
    assert fl[1] == {"type": "Biquad", "parameters": {"type": "Peaking", "freq": 45.0, "q": 3.0, "gain": -4.5}}
    assert m.bands_from_filters(fl) == (bands, -2.0)
    assert m.camilla_filters(bands, 0.0)[0]["type"] == "Biquad"


def test_level_match_reports_the_difference_between_a_and_b():
    assert abs(fit()["level_match_db"]) < 3.0
    assert m.level_match_db([], 0.0) == pytest.approx(0.0)


def test_end_to_end_from_a_recording():
    _, resp = response()
    d = m.design([resp], max_hz=300)
    assert d["issues"] == [] and d["bands"]


def test_calibration_sign_is_subtracted():
    """A cal file is the mic's own deviation (REW: subtracted from the measurement). A flat room heard through a tilted mic must
    come out flat; the wrong sign would leave twice the tilt."""
    tilt = 4.0 - 8.0 * np.log10(G / 20) / np.log10(1000)           # +4 dB at 20 Hz, -4 dB at 20 kHz
    text = "\n".join(f"{f:.3f} {t:.3f}" for f, t in zip(G, tilt))
    cal = m.parse_cal(text)
    flat_room = np.zeros(len(G))
    heard = flat_room + tilt                                       # what the mic reports
    d = m.design([heard], cal=cal, max_hz=300)
    assert np.max(np.abs(d["measured"])) < 0.05                    # flat again
    assert d["bands"] == []
    wrong = heard + tilt
    assert np.max(np.abs(m.normalise(wrong))) > 3.0
