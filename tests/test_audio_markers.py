"""Synthetic PCM and timing counterexamples. No hardware or playback."""
from array import array
import json
import sys
import wave

import pytest

from tools.audio_sync import markers as m


@pytest.mark.parametrize("rate", m.RATES)
def test_repeated_markers_are_distinct_and_low(tmp_path, rate):
    path = tmp_path / "source.wav"
    info = m.source(path, rate, 6)
    assert not info["physical_acceptance"]
    assert info["sha256"] == m.digest(path)
    with wave.open(str(path), "rb") as wav:
        assert wav.getparams()[:4] == (2, 2, rate, 6*rate)
        for i in range(6):
            x = array("h", wav.readframes(rate))
            if sys.byteorder != "little":
                x.byteswap()
            assert x[::2] == x[1::2] and max(map(abs, x)) <= 1024
            a, b = rate//4, rate//4 + rate*8//100
            assert not any(x[:2*a]) and not any(x[2*b:])
            assert x[2*a:2*b:2] == m.marker(rate, i)
    with pytest.raises(FileExistsError):
        m.source(path, rate, 6)
    assert info["sha256"] == m.digest(path)


def config(roles=("dac1", "panel"), count=4, rate=48000):
    cfg = m.settings(roles)
    cfg.update(origin="synthetic", run_id="experiment", operating_hz=rate, route="delayed", count=count,
               common_clock_reference="model clock", chain_calibration_reference="independent split")
    for ch in cfg["channels"]:
        ch.update(chain_delay_us=0., uncertainty_us=25.)
    return cfg


def test_block_incomplete_configuration_and_refuse_overwrite(tmp_path):
    blank = tmp_path / "blank.json"
    assert m.main(["config", str(blank), "dac1", "panel"]) == 0
    assert m.main(["config", str(blank), "dac2", "panel"]) == 2
    assert m.read(blank)["channels"][0]["name"] == "dac1"
    assert m.main(["analyze", str(blank), str(blank), str(blank)]) == 2
    for key, value in [("origin", None), ("route", "unknown"), ("common_clock_reference", ""),
                       ("count", True), ("first_s", -.05), ("radius_s", .51), ("operating_hz", 16000)]:
        with pytest.raises(ValueError):
            m.validate(dict(config(), **{key: value}))
    for key, value in [("name", "panel"), ("chain_delay_us", float("nan")),
                       ("uncertainty_us", 0), ("uncertainty_us", -5)]:
        cfg = config()
        cfg["channels"][0][key] = value
        with pytest.raises(ValueError):
            m.validate(cfg)


def test_quantization_bound_and_tail_outlier():
    cfg = config(count=100)
    roles = m.validate(cfg)
    rows = [{"dac1": {"sample": 900}, "panel": {"sample": 900}} for _ in range(100)]
    rows[-1]["panel"]["sample"] += 45
    a = m.summarize(rows, 48000, roles, "panel", "dac1")
    assert a["corrected"]["p95_abs_us"] == a["corrected"]["median_us"] == 0
    assert a["corrected"]["worst_abs_us"] < 1000 < a["corrected"]["worst_plus_bound_us"]
    assert not a["within_1ms"]
    rows[-1]["panel"]["sample"] = 900-44
    assert m.summarize(rows, 48000, roles, "panel", "dac1")["within_1ms"]
    rows[0]["panel"]["sample"] = None
    assert not m.summarize(rows, 48000, roles, "panel", "dac1")["within_1ms"]
    assert m.distribution([], 25) is None
    assert m.distribution([(0, 60), (10, 80), (20, 100)], 25)["slope_ppm"] == 2


@pytest.fixture
def np():
    return pytest.importorskip("numpy")


def save(path, rate, signal, width=2):
    with wave.open(str(path), "wb") as w:
        w.setparams((signal.shape[1], width, rate, 0, "NONE", ""))
        x = signal.astype("<i4") << (8*(width-2))
        raw = x.view("u1").reshape(-1, 4)[:, :width].tobytes()
        w.writeframes(raw)
    return path


def record(np, rate, offsets):
    data = np.zeros((len(offsets)*rate, len(offsets[0])), dtype=np.int16)
    for i, positions in enumerate(offsets):
        for c, shift in enumerate(positions):
            if shift is None:
                continue
            at = i*rate + rate//4 + shift
            code = m.marker(rate, i)
            data[at:at + len(code), c] = code
    return data


@pytest.mark.parametrize("rate,width", [(44100, 3), (48000, 2), (96000, 4)])
def test_common_clock_per_channel_and_silence(np, tmp_path, rate, width):
    cfg = config(("dac1", "dac2", "panel"))
    cfg["channels"][2]["chain_delay_us"] = 10.e6 / rate
    signal = record(np, rate, [(0, 20, 10), (0, 20, 14), (0, 20, 18), (0, 20, 22)])
    result = m.analyze(save(tmp_path/"test.wav", rate, signal, width), cfg)
    a, b = (result["pairs"]["panel_minus_" + d] for d in m.DACS)
    assert a["within_1ms"] and b["within_1ms"] and not result["physical_acceptance"]
    assert a["corrected"]["median_us"] == pytest.approx(6.e6/rate)
    assert b["corrected"]["median_us"] == pytest.approx(-14.e6/rate)
    assert b["corrected"]["slope_ppm"] == pytest.approx(4.e6/rate)
    silent = record(np, rate, [(0, 0, None)]*2)
    a = m.analyze(save(tmp_path/"quiet.wav", rate, silent), cfg)
    assert a["events"][-1]["panel"]["error"] == "short_recording"
    for pair in a["pairs"].values():
        assert pair["corrected"] is None and not pair["within_1ms"]
        assert pair["missing_ids"] == list(range(4)) and pair["missing_groups"] == 1


def test_false_sync_and_jump(np, tmp_path):
    rate = 48000
    cfg = config(count=8)
    x = record(np, rate, [(0, 0)]*6 + [(0, 72), (0, 0)])
    x[rate:2*rate, 1] = x[:rate, 1]  # one-second-old audio
    x[2*rate:3*rate, 1] *= -1
    x[3*rate:4*rate, 1] += np.roll(x[3*rate:4*rate, 1], 4800)  # reflection
    x[4*rate:5*rate, 1] //= 500  # faint bleed
    x[5*rate+rate//4, 1] = 32767
    result = m.analyze(save(tmp_path/"faults.wav", rate, x), cfg)
    reasons = [row["panel"]["error"] for row in result["events"]]
    assert reasons == [None, "missing_or_weak", "polarity", "ambiguous", "missing_or_weak", "clip", None, None]
    pair = result["pairs"]["panel_minus_dac1"]
    assert pair["corrected"]["median_us"] == 0 and pair["corrected"]["worst_abs_us"] == 1500
    assert pair["missing_groups"] == 1 and not pair["within_1ms"]


def test_added_delay_uses_same_digital_reference(np, tmp_path):
    paths = []
    for name, latency, instrument in [("direct", 9, 5), ("delayed", 9+5760, 45)]:
        cfg = config(("reference", "dac2"))
        cfg.update(run_id=name, route=name)
        cfg["channels"][1]["chain_delay_us"] = instrument * 1.e6 / 48000
        file = tmp_path / (name+".json")
        file.write_text(json.dumps(cfg))
        x = record(np, 48000, [(0, latency + instrument)]*4)
        src = save(tmp_path/(name+".wav"), 48000, x)
        dest = tmp_path/(name+"-report.json")
        assert m.main(["analyze", str(src), str(file), str(dest)]) == 0
        paths.append(dest)
    out = tmp_path/"pair.json"
    assert m.main(["added", *map(str, paths), str(out)]) == 0
    a = m.read(out)["added"]["dac2"]
    assert a["within_delay_band"] and a["corrected"]["median_us"] == pytest.approx(120000)
    direct, delayed = map(m.read, paths)
    delayed["events"][1]["dac2"]["sample"] = None
    assert not m.added(direct, delayed)["added"]["dac2"]["within_delay_band"]
    delayed["config"]["common_clock_reference"] = "other"
    with pytest.raises(ValueError):
        m.added(direct, delayed)


def test_calibration_and_panel_added_delay(np, tmp_path):
    roles = ("reference", "dac1", "panel")
    cfg = config(roles)
    cfg.update(route="calibration", run_id="cal")
    signal = record(np, 48000, [(0, 6, 24)] * 4)
    raw = m.analyze(save(tmp_path/"split.wav", 48000, signal), cfg)
    measured = m.calibration(raw)
    assert measured["estimates"]["panel"]["relative_us"] == 500
    assert measured["estimates"]["dac1"]["relative_us"] == 125
    raw["events"][0]["dac1"]["sample"] = None
    with pytest.raises(ValueError):
        m.calibration(raw)
    observations = []
    for route, shifts in [("direct", (0, 6)), ("delayed", (0, 5766, 5808))]:
        cfg = config(roles[:len(shifts)])
        cfg.update(route=route, run_id=route)
        for channel in cfg["channels"]:
            channel["chain_delay_us"] = measured["estimates"][channel["name"]]["relative_us"]
        x = record(np, 48000, [shifts]*4)
        observations.append(m.analyze(save(tmp_path/(route+".wav"), 48000, x), cfg))
    results = m.added(*observations)["added"]
    assert results["dac1"]["corrected"]["median_us"] == 120000
    # The extra 24 output frames belong to the playback path and must survive calibration.
    assert results["panel_vs_direct_dac1"]["corrected"]["median_us"] == 120500
    observations[1]["events"][0]["panel"]["error"] = "polarity"
    with pytest.raises(ValueError):
        m.added(*observations)


@pytest.mark.parametrize("rate", m.RATES)
def test_inverted_one_second_replay(np, rate):
    # The old 0.60 screen admitted a shifted peak in an inverted copy
    # of marker 74 when searching for marker 75, even with a low rival.
    x = np.zeros((1, rate//3))
    stale = np.asarray(m.marker(rate, 74)) / 32768
    start = rate//12
    x[0, start:start+len(stale)] = -stale
    pick = m.locate(x, rate, 75)[0]
    assert .60 < pick["score"] < .62
    assert pick["sample"] is None and pick["error"] == "missing_or_weak"
