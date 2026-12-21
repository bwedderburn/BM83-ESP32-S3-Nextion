"""Only artificial records and temporary local files, never physical evidence."""
import hashlib
import json

import pytest

from tools.audio_sync import playback_bench as bench


def test_init_is_non_destructive_and_blank_is_blocked(tmp_path, capsys):
    path = tmp_path / "bench"
    assert bench.main(["init", str(path)]) == 0
    assert (path / "README.md").read_text(encoding="utf-8") == bench.GUIDE
    sheet = path / "worksheet.json"
    before = sheet.read_bytes()
    assert json.loads(before) == bench.worksheet()
    assert bench.main(["init", str(path)]) == 2 and sheet.read_bytes() == before
    assert bench.main(["check", str(sheet)]) == 2
    capsys.readouterr()
    assert bench.main(["check", str(path / "synthetic.json")]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "SYNTHETIC_ONLY" and report["physical_acceptance"] is False
    assert len(report["pairs"]) == 4 and report["recoveries"] == 10
    assert report["worst_steady_us"] == 550 and report["worst_recovery_us"] == 500
    assert report["pairs"]["44100_busy"]["pcm5100"]["endpoint_drift_ppm"] == pytest.approx(1 / 6)


def test_rate_selection_and_duplicate_keys(tmp_path):
    path = tmp_path / "one"
    assert bench.main(["init", str(path), "--rates", "32000"]) == 2
    assert bench.main(["init", str(path), "--rates", "48000"]) == 0
    assert bench.main(["check", str(path / "synthetic.json")]) == 0
    ambiguous = tmp_path / "ambiguous.json"
    ambiguous.write_text('{"origin":"measured","origin":"synthetic"}', encoding="ascii")
    assert bench.main(["check", str(ambiguous)]) == 2


def relabel_for_hash_test(obj):
    if isinstance(obj, dict):
        if "origin" in obj:
            obj["origin"] = "measured"
        for value in obj.values():
            relabel_for_hash_test(value)
    elif isinstance(obj, list):
        for value in obj:
            relabel_for_hash_test(value)


def attach(tmp_path, row, role, name):
    path = tmp_path / name
    path.write_bytes(b"not evidence " + name.encode())
    row[role + "_file"] = name
    row[role + "_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()


def test_hash_verification_never_confers_acceptance(tmp_path):
    doc = bench.demo()
    relabel_for_hash_test(doc)
    with pytest.raises(ValueError, match="evidence"):
        bench.check(doc, tmp_path)
    attach(tmp_path, doc, "evidence", "archive.bin")
    for run in doc["runs"]:
        for p in run["pairs"].values():
            attach(tmp_path, p, "trace", p["capture_id"] + ".wav")
            attach(tmp_path, p, "report", "timing.txt")
    report = bench.check(doc, tmp_path)
    assert report["status"] == "REQUIRES_PHYSICAL_REVIEW" and report["physical_acceptance"] is False
    (tmp_path / "timing.txt").write_bytes(b"altered")
    with pytest.raises(ValueError, match="report SHA"):
        bench.check(doc, tmp_path)
    (tmp_path / "shared-0.wav").unlink()
    with pytest.raises(ValueError, match="missing"):
        bench.check(doc, tmp_path)


def test_uncertainty_included_at_both_edges(tmp_path):
    doc = bench.demo()
    p = doc["runs"][0]["pairs"]["uda1334a"]
    p["timing"].update(raw_min_us=-850, raw_max_us=950)
    p["delay"].update(main_min_ms=100.2, main_max_ms=159.8)
    doc["recoveries"][1]["lag"]["pcm5100"]["max_abs_us"] = 900
    r = bench.check(doc, tmp_path)
    assert r["worst_steady_us"] == r["worst_recovery_us"] == 1000
    p["timing"]["raw_min_us"] -= 0.01
    with pytest.raises(ValueError, match="lag"):
        bench.check(doc, tmp_path)


def test_longer_pair_runs_and_distinct_capture_rules(tmp_path):
    doc = bench.demo()
    p = doc["runs"][1]["pairs"]["pcm5100"]
    p["expected_markers"] = 1802
    for s in p["signals"].values():
        s["markers"] = 1802
    assert bench.check(doc, tmp_path)["pairs"]["44100_busy"]["pcm5100"]["seconds"] == 1801
    p["capture_id"] = "SHARED-0"
    with pytest.raises(ValueError, match="reused"):
        bench.check(doc, tmp_path)


def test_recovery_coverage_and_same_track(tmp_path):
    doc = bench.demo()
    attempts = doc["recoveries"]
    assert sum(r["change"] == "same_track" for r in attempts) == 9
    assert bench.check(doc, tmp_path)["max_outage_ms"] == 190000
    attempts[4].update(change="seek")
    with pytest.raises(ValueError, match="offline track change"):
        bench.check(doc, tmp_path)
    attempts[4].update(change="track")
    attempts[1].update(kind="link_loss", failed_auto_joins=None, retry_exhausted_ms=None)
    with pytest.raises(ValueError, match="retry exhaustion"):
        bench.check(doc, tmp_path)
    attempts[1].update(kind="ap_beyond_retries", failed_auto_joins=3, retry_exhausted_ms=155000)
    attempts[0].update(kind="link_loss", previous_session=1234)
    with pytest.raises(ValueError, match="startup without AP"):
        bench.check(doc, tmp_path)


def test_overlap_combined_tolerance_and_no_overlap(tmp_path):
    doc = bench.demo()
    fault = doc["faults"][0]
    fault.update(selection_ms=8, residual_ms=12, overlap_ms=4.1, overlap_tolerance_ms=0.1)
    assert bench.check(doc, tmp_path)["max_overlap_ms"] == 4.1
    fault.update(overlap_ms=3.89)
    with pytest.raises(ValueError, match="overlap inconsistent"):
        bench.check(doc, tmp_path)
    fault.update(selection_ms=15, overlap_ms=0)
    assert bench.check(doc, tmp_path)["max_overlap_ms"] == 4
    fault.update(overlap_ms=1)
    with pytest.raises(ValueError, match="overlap inconsistent"):
        bench.check(doc, tmp_path)


@pytest.mark.parametrize("field,value", [
    ("rates_verified", False), ("observed_rates_hz", [48000]), ("observed_rates_hz", [44100, 44100]),
    ("observed_rates_hz", [32000, 48000]), ("setup.observed_rates_reference", ""),
    ("setup.direct_delay_reference", None), ("setup.calibration_reference", "TBD"), ("setup.busy_profile", ""),
    ("runs.1.load", "normal"), ("runs.0.rate_hz", 48000), ("runs.2.both_dacs_connected", 1),
    ("runs.3.origin", "measured"), ("runs.3.missed_polls", 1), ("runs.0.battery_max_error_v", 0.101),
    ("runs.0.pairs.pcm5100.signals.main.channel", "uda1334a"), ("runs.0.pairs.pcm5100.capture_id", "other"),
    ("runs.1.pairs.pcm5100.capture_id", "paired-1-uda1334a"), ("runs.0.pairs.uda1334a.common_clock", "other"),
    ("recoveries", []), ("recoveries.1.attempt", 1), ("recoveries.0.auto_reconnected", False),
    ("recoveries.1.before_marker", "new-2"), ("recoveries.2.missed_recoveries", 1),
    ("recoveries.3.stop_ms", 2001), ("recoveries.4.fade_ms", 0), ("recoveries.4.offline_change_verified", False),
    ("recoveries.0.previous_session", 55), ("recoveries.0.stop_ms", 1), ("recoveries.1.outage_ms", 155000),
    ("recoveries.1.failed_auto_joins", 2), ("recoveries.1.retry_exhausted_ms", 190000),
    ("recoveries.1.retry_exhausted_ms", None), ("recoveries.3.new_session", 3), ("recoveries.4.new_session", 1),
    ("recoveries.4.new_session", 2**64), ("recoveries.5.session_verified", False),
    ("recoveries.6.stale_frames", 1), ("recoveries.7.lag.uda1334a.max_abs_us", 901),
    ("recoveries.8.silent_until_locked", False), ("recoveries.9.record_id", "recovery-1"),
    ("listening.1.host", "iphone"), ("listening.1.actual_apple_music", False),
    ("listening.0.distances_m.panel", 0), ("listening.0.observations", None), ("listening.0.echo", True),
    ("listening.0.speaker_spacing_m.uda1334a", 3), ("listening.0.speaker_spacing_m.pcm5100", None),
    ("listening.1.distances_m.panel", 5), ("faults.1.selector_feedback_verified", False),
    ("faults.1.actual_selector", "delayed"), ("faults.2.lease_expiry_verified", False),
    ("faults.0.new_session", 10), ("faults.0.new_session", 0), ("faults.1.overlap_tolerance_ms", None),
    ("faults.0.unsafe_transition", True), ("faults.2.overlap_ms", 13), ("faults.1.unacceptable_overlap", True),
    ("faults.0.direct_both_dacs", False), ("idle.battery_play_idle_s", 600), ("idle.usb_idle_s", 600),
] + [(f"runs.3.controls.{k}", False) for k in bench.CONTROL] + [(f"idle.{k}", False) for k in bench.IDLE]
    + [("runs.1.pairs.pcm5100." + k, v) for k, v in [
        ("period_ms", 0), ("expected_markers", 1800), ("full_span_verified", False), ("complete_sequence", False),
        ("report_id", None), ("delay_record_id", "run-2"), ("clock_verified", False), ("trace_file", "bogus"),
        ("signals.panel.min_marker_rms", 0), ("signals.main.noise_rms", 0.1), ("signals.main.markers", 1800),
        ("signals.main.channel", "panel"), ("timing.uncertainty_us", 0), ("timing.raw_first_us", 301),
        ("timing.fixture_offset_us", float("nan")), ("timing.runaway_drift", True), ("timing.origin", "measured"),
        ("timing.raw_max_us", 951), ("delay.main_min_ms", 100), ("delay.panel_max_ms", 160),
        ("delay.uncertainty_ms", float("inf")),
    ]] + [(f"runs.2.pairs.uda1334a.errors.{k}", 1) for k in bench.NO_GAPS])
def test_bad_evidence(tmp_path, field, value):
    doc = bench.demo()
    parts = field.split(".")
    row = doc
    for part in parts[:-1]:
        row = row[int(part) if part.isdigit() else part]
    row[parts[-1]] = value
    with pytest.raises(ValueError):
        bench.check(doc, tmp_path)
