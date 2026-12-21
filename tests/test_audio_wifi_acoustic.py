"""Offline synthetic microphone pairs. No hardware, playback or network."""
import wave

import pytest

from tools.audio_sync import markers
from tools.audio_sync.wifi import acoustic as a


def record(path, delays, rate=48000, width=2, fault=None):
    np = pytest.importorskip("numpy")
    x = np.zeros((rate * len(delays), 2), dtype="<i4")
    for i, delay in enumerate(delays):
        code = markers.marker(rate, i)
        start = rate * i + rate // 4
        x[start:start+len(code), 0] = code
        start += delay
        x[start:start+len(code), 1] = code
    if fault == "silence":
        x[:rate, 1] = 0
    elif fault == "clip":
        x[-1, 1] = 32767  # well beyond the search window
    elif fault == "rival":
        x[:rate, 1] += np.roll(x[:rate, 1], rate // 6)
    elif fault == "polarity":
        x[:, 1] *= -1
    elif fault == "stale":
        x[rate:2*rate, 1] = x[:rate, 1]
    elif fault == "mono":
        x = x[:, :1]
    with wave.open(str(path), "wb") as w:
        w.setparams((x.shape[1], width, rate, 0, "NONE", ""))
        scaled = (x << (8 * (width - 2))).astype("<i4")
        w.writeframes(scaled.view("u1").reshape(-1, 4)[:, :width].tobytes())
    return path


def scan(path):
    return a.measure(path, "synthetic", "fixture", 3, .4, .38)


def test_cli_roundtrip_and_no_overwrite(tmp_path):
    source, cal, result = [str(tmp_path / name) for name in ("chirps.wav", "cal.json", "result.json")]
    options = ["--count", "3", "--origin", "synthetic", "--clock", "fixture"]
    assert a.main(["source", source, "--count", "3"]) == 0
    with wave.open(source, "rb") as w:
        codes = {w.readframes(48000) for _ in range(3)}
        assert len(codes) == 3 and w.getnchannels() == 2
    assert a.main(["source", source]) == 2
    equal = record(tmp_path / "equal.wav", [12, 12, 12])
    paths = record(tmp_path / "both.wav", [108, 108, 108])
    assert a.main(["calibrate", str(equal), cal, *options, "--uncertainty-us", "35"]) == 0
    command = ["analyze", str(paths), result, "--calibration", cal, "--delay-ms", "120", "--trim-ms", "1", *options]
    assert a.main(command) == 0
    r = markers.read(tmp_path / "result.json")
    assert not r["physical_acceptance"] and r["origin"] == "synthetic"
    assert r["panel_minus_main"]["median_us"] == pytest.approx(2000)
    assert (r["suggestion"]["delay_ms"], r["suggestion"]["trim_ms"]) == (110, 9)
    assert a.main(command) == 2


@pytest.mark.parametrize("rate,width", [(44100, 3), (48000, 2), (96000, 4)])
def test_calibrated_sign_drift_and_error_budget(tmp_path, rate, width):
    cal = a.calibration(scan(record(tmp_path / "cal.wav", [11, 12, 13], rate, width)), 35)
    r = a.analyze(scan(record(tmp_path / "sound.wav", [-8, -4, 0], rate, width)), cal, 120, 3)
    unit = 1e6 / rate
    s = r["panel_minus_main"]
    assert s["median_us"] == pytest.approx(-16 * unit)
    assert s["p95_abs_us"] == s["worst_abs_us"] == pytest.approx(20 * unit)
    assert s["slope_ppm"] == pytest.approx(4 * unit)
    assert s["worst_plus_bound_us"] == pytest.approx(23 * unit + 35)


@pytest.mark.parametrize("fault", ["silence", "clip", "rival", "polarity", "stale", "mono"])
def test_unreliable_input_refused(tmp_path, fault):
    path = record(tmp_path / "bad.wav", [12] * 3, fault=fault)
    with pytest.raises(ValueError):
        scan(path)


def test_short_duplicate_and_inconsistent_calibration(tmp_path):
    path = record(tmp_path / "capture.wav", [0] * 3)
    with pytest.raises(ValueError, match="identical"):
        scan(path)
    path = record(path, [5] * 3)
    capture = scan(path)
    cal = a.calibration(capture, 20)
    with pytest.raises(ValueError, match="separate"):
        a.analyze(capture, cal, 120, 0)
    other = scan(record(tmp_path / "another.wav", [6] * 3))
    for key, value in (("origin", "measured"), ("clock", "another"), ("rate_hz", 44100),
                       ("calibration_bound_us", 0), ("panel_minus_main_chain_us", 2), ("lag_samples", [5, 5])):
        with pytest.raises(ValueError):
            a.analyze(other, dict(cal, **{key: value}), 120, 0)
    for bound in (0, -1, float("nan")):
        with pytest.raises(ValueError):
            a.calibration(capture, bound)
    path.write_bytes(path.read_bytes()[:-8])
    with pytest.raises(ValueError, match="truncated"):
        scan(path)


@pytest.mark.parametrize("lag,coarse,fine,clamp", [
    (100000, 40, 0, True), (-200000, 250, 9, True), (-3900, 120, 7, False), (700, 120, 3, False),
])
def test_trim_direction_bounds_and_uncertainty(lag, coarse, fine, clamp):
    stats = markers.distribution([(0, lag), (1, lag)], 800)
    proposal = a.suggestion(stats, 120, 3)
    assert (proposal["delay_ms"], proposal["trim_ms"], proposal["clamped"]) == (coarse, fine, clamp)
    assert proposal["remeasure_required"]
    for bad in ((30, 1), (50, 10), (130, -1), (41, 0), (260, 0)):
        with pytest.raises(ValueError):
            a.suggestion(stats, *bad)
