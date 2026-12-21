"""Offline records only. No physical battery, speaker or UX result."""
import hashlib
import json

import pytest

from tools.audio_sync import panel_bench as bench


def test_blank_demo_and_no_overwrite(tmp_path, capsys):
    folder = tmp_path / "bench"
    assert bench.main(["init", str(folder)]) == 0
    assert (folder / "README.md").read_text(encoding="utf-8") == bench.GUIDE
    assert bench.main(["init", str(folder)]) == 2
    for action in ("fit", "check"):
        assert bench.main([action, str(folder / "worksheet.json")]) == 2
        capsys.readouterr()
        assert bench.main([action, str(folder / "synthetic.json")]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["status"] == "SYNTHETIC_ONLY"
        assert report["physical_acceptance"] is False
        assert report["candidate_ratio"] == pytest.approx(2.47)
        assert report["validation_checked"] == (action == "check")
    assert report["tested_ratio"] == report["baseline_ratio"] == 2.485
    assert report["validation_count"] == 16
    assert 0.02 < report["max_gauge_error_v"] < 0.03
    assert report["max_conversion_error_v"] < report["max_display_error_v"] < 0.03


def test_trim_edges_and_independent_fit(tmp_path):
    doc = bench.demo()
    doc["calibration"][0]["raw32"] = [0, 1700, 4095, 1700] * 8
    doc["validation"] = []
    assert bench.fit(doc, tmp_path, set())["candidate_ratio"] == pytest.approx(2.47)
    with pytest.raises(ValueError, match="missing validation"):
        bench.check(doc, tmp_path)
    doc["calibration"][0]["raw32"][1] = 0
    with pytest.raises(ValueError, match="rail"):
        bench.fit(doc, tmp_path, set())


def test_no_automatic_physical_acceptance(tmp_path):
    doc = bench.demo()
    doc["origin"] = "measured"
    with pytest.raises(ValueError, match="filename"):
        bench.check(doc, tmp_path)
    trace = tmp_path / "fixture.bin"
    trace.write_bytes(b"synthetic fixture only")
    doc.update(trace_file=trace.name, sha256=hashlib.sha256(trace.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="mixed"):
        bench.check(doc, tmp_path)
    for r in doc["calibration"] + doc["validation"] + doc["tones"] + [doc["ux"]]:
        r["origin"] = "measured"
    report = bench.check(doc, tmp_path)
    assert report["status"] == "REQUIRES_PHYSICAL_REVIEW"
    assert report["physical_acceptance"] is False
    trace.write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256"):
        bench.check(doc, tmp_path)


def test_tolerance_inclusive_and_candidate_is_separate(tmp_path):
    doc = bench.demo()
    row = doc["validation"][0]
    row["battery_dmm_v"] = 3.67  # display 3.57, telemetry 3.571, raw conversion 3.57057...
    assert bench.check(doc, tmp_path)["candidate_within_0_10_v"] is False
    row["battery_dmm_v"] += 0.00001
    with pytest.raises(ValueError, match="displayed voltage exceeds 0.10 V"):
        bench.check(doc, tmp_path)


@pytest.mark.parametrize("count,ratio,volts,reported,displayed", [
    (1805, 2.485, 3.6146280765533447, 3.615, 3.61),  # rounding telemetry again would give 3.62
    (1575, 2.47, 3.134999990463257, 3.135, 3.14),  # binary32 product rounds up to 313.5
    (1365, 2.485, 2.7335000038146973, 2.734, 2.73),  # binary64 arithmetic would report 2.733
])
def test_binary32_matches_panel_formatting(count, ratio, volts, reported, displayed):
    assert bench.gauge_values([count] * 32, ratio) == (volts, reported, displayed)


def test_display_is_required_for_every_case(tmp_path):
    for i in range(16):
        doc = bench.demo()
        del doc["validation"][i]["displayed_v"]
        with pytest.raises(ValueError, match="displayed voltage"):
            bench.check(doc, tmp_path)


@pytest.mark.parametrize("i,meter", [(0, 3.4709), (3, 3.7368)])
def test_telemetry_or_raw_error_alone_can_block(tmp_path, i, meter):
    doc = bench.demo()
    row = doc["validation"][i]
    row["battery_dmm_v"] = meter
    assert abs(row["displayed_v"] - meter) < 0.10
    with pytest.raises(ValueError, match="tested gauge exceeds 0.10 V"):
        bench.check(doc, tmp_path)


@pytest.mark.parametrize("path,value", [
    (("calibration", 1, "stable"), False), (("calibration", 1, "wifi_active"), False),
    (("calibration", 1, "raw32"), [True] * 32), (("calibration", 1, "raw32"), [1234] * 31),
    (("calibration", 1, "raw32"), [1700] * 32), (("calibration", 1, "battery_dmm_v"), 3.98),
    (("calibration", 1, "midpoint_dmm_v"), 1.0), (("calibration", 1, "battery_dmm_v"), float("nan")),
    (("tested_ratio",), 2.47), (("ratio_review",), ""), (("independent_run",), False),
    (("validation", 0, "record_id"), "synthetic-0"), (("validation", 0, "usb_present"), True),
    (("validation", 0, "inferred_supply"), "?"), (("validation", 0, "inferred_supply"), "usb"),
    (("validation", 0, "display"), "dim"), (("validation", 0, "mode"), "playing"),
    (("validation", 2, "displayed_v"), 3.62), (("validation", 2, "displayed_v"), 3.615),
    (("validation", 2, "reported_v"), 3.6148), (("validation", 2, "displayed_v"), False),
    (("validation", 1, "percent"), -1), (("validation", 2, "voltage_updates"), 1),
    (("validation", 3, "percent_updates"), 0), (("validation", 7, "average_ma"), 200),
    (("validation", 9, "peak_ma"), 1000), (("validation", 12, "sag_mv"), -1),
    (("validation", 14, "hotspot_c"), float("inf")), (("validation", 15, "condition_verified"), False),
    (("limits", "peak_ma"), None), (("limits", "sag_mv"), 10), (("limits", "hotspot_c"), 25),
    (("ux", "battery_play_idle_s"), 600), (("ux", "battery_off_sleep_s"), 599),
    (("ux", "usb_off_idle_s"), 600), (("tones", 1, "channel"), "left"),
    (("tones", 0, "speaker_vrms"), 0), (("tones", 1, "speaker_vrms"), 0.11),
    (("tones", 0, "distinct_marker_verified"), False),
] + [(("ux", k), False) for k in bench.UI] + [(("validation", 0, "errors", k), 1) for k in bench.ERRORS])
def test_bad_evidence(tmp_path, path, value):
    doc = bench.demo()
    row = doc
    for part in path[:-1]:
        row = row[part]
    row[path[-1]] = value
    with pytest.raises(ValueError):
        bench.check(doc, tmp_path)


def test_stale_percentage_and_missing_reading(tmp_path):
    doc = bench.demo()
    for row in doc["validation"]:
        row["percent"] = 45
    with pytest.raises(ValueError, match="response"):
        bench.check(doc, tmp_path)
    del doc["validation"][0]["reported_v"]
    with pytest.raises(ValueError, match="gauge"):
        bench.check(doc, tmp_path)
