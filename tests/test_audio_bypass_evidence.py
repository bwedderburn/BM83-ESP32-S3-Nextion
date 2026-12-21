"""Fabricated records exercise the file checker only. Never physical evidence."""
import hashlib
import json

import pytest

from tools.audio_sync import bypass_evidence as evidence


@pytest.fixture
def synthetic(tmp_path):
    trace = tmp_path / "synthetic.csv"
    trace.write_bytes(b"fabricated fixture for schema tests only")
    digest = hashlib.sha256(trace.read_bytes()).hexdigest()
    doc = evidence.worksheet()
    doc.update(origin="synthetic", all_attempts_retained=True)
    doc["setup"] = dict.fromkeys(evidence.SETUP, "synthetic fixture")
    doc["setup"]["acquisition_utc"] = "2026-12-20T00:00:00Z"
    for i, row in enumerate(doc["rows"]):
        start = 1000000*i
        row.update(origin="synthetic", attempt=i+1, event_id=f"test-{i}", trace_file=trace.name,
                   sha256=digest, start_ns=start, event_ns=start+10, selected_ns=start+15,
                   end_ns=start+999999, gain_down=True, stimulus_verified=True,
                   observed_path="delayed" if row["trial"] == "recovery" else "direct",
                   cross_power_check="synthetic rails", panel="not_equipped")
        if row["stage"] == "dual_dac":
            row.update(panel="connected", residual_panel_us=9.5)
        for flag in row["hazards"]:
            row["hazards"][flag] = False
        for name, signal in row["waveforms"].items():
            signal.update(channel=name, verified=True, gap_us=2, skip_us=3, click=False)
    return doc


def test_blank_is_blocked_and_init_cannot_overwrite(tmp_path, capsys):
    bench = tmp_path / "bench"
    assert evidence.main(["init", str(bench)]) == 0
    assert (bench / "README.md").is_file()
    blank = bench / "worksheet.json"
    before = blank.read_bytes()
    assert json.loads(before) == evidence.worksheet()
    assert evidence.main(["init", str(bench)]) == 2
    assert blank.read_bytes() == before
    capsys.readouterr()
    assert evidence.main(["check", str(blank)]) == 2
    assert json.loads(capsys.readouterr().out)["physical_acceptance"] is False


def test_synthetic_screen_is_never_physical(synthetic, tmp_path, capsys):
    sheet = tmp_path / "worksheet.json"
    synthetic["rows"][0]["waveforms"]["test_load"]["click"] = True
    sheet.write_text(json.dumps(synthetic), encoding="utf-8")
    assert evidence.main(["check", str(sheet)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report == {
        "origin": "synthetic", "physical_acceptance": False, "status": "SYNTHETIC_ONLY",
        "rows": 221, "distinct_traces": 1, "max_selection_ns": 5, "max_gap_us": 2,
        "max_skip_us": 3, "waveforms_with_clicks": 1, "panel_observations": 110,
        "max_panel_residual_us": 9.5,
    }
    synthetic["origin"] = "measured"
    with pytest.raises(ValueError, match="origin"):
        evidence.validate(synthetic, tmp_path)
    # Even falsely relabeling every row cannot cause automatic physical signoff.
    for row in synthetic["rows"]:
        row["origin"] = "measured"
    report = evidence.validate(synthetic, tmp_path)
    assert report["status"] == "REQUIRES_PHYSICAL_REVIEW"
    assert report["physical_acceptance"] is False


@pytest.mark.parametrize("hazard", evidence.HAZARDS)
def test_hazard_or_omission_blocks(synthetic, tmp_path, hazard):
    flags = synthetic["rows"][1]["hazards"]
    flags[hazard] = True
    with pytest.raises(ValueError, match="hazard"):
        evidence.validate(synthetic, tmp_path)
    del flags[hazard]
    with pytest.raises(ValueError, match="hazard"):
        evidence.validate(synthetic, tmp_path)


@pytest.mark.parametrize("key,value", [
    ("gain_down", 1), ("stimulus_verified", False), ("origin", "measured"),
    ("event_id", "TEST-0"), ("repeat", 1), ("stage", "dual_dac"),
    ("attempt", 3), ("attempt", 1), ("attempt", None),
    ("event_ns", 0), ("selected_ns", 1000009), ("start_ns", 0),
    ("trace_file", "../synthetic.csv"), ("trace_file", "COM1"), ("sha256", "0"*64),
    ("cross_power_check", ""), ("panel", "connected"), ("residual_panel_us", 0),
])
def test_invalid_row(synthetic, tmp_path, key, value):
    synthetic["rows"][1][key] = value
    with pytest.raises(ValueError):
        evidence.validate(synthetic, tmp_path)


@pytest.mark.parametrize("key,value", [
    ("verified", False), ("channel", "uda1334a"), ("click", None),
    ("gap_us", float("nan")), ("skip_us", -1), ("skip_us", True),
])
def test_incomplete_second_dac(synthetic, tmp_path, key, value):
    synthetic["rows"][-2]["waveforms"]["pcm5100"][key] = value
    with pytest.raises(ValueError):
        evidence.validate(synthetic, tmp_path)


def test_distinct_consecutive_and_restoration_required(synthetic, tmp_path):
    rows = synthetic["rows"]
    for stage in ("isolated", "dual_dac"):
        for trial in evidence.TRIALS:
            assert [r["repeat"] for r in rows if r["stage"] == stage and r["trial"] == trial] == list(range(1, 11))
    assert rows[-1]["trial"] == "harness_removed"
    rows.pop()
    with pytest.raises(ValueError, match="restoration"):
        evidence.validate(synthetic, tmp_path)


def test_stale_pcm_even_with_live_heartbeat_requires_fallback(synthetic, tmp_path):
    target = next(r for r in synthetic["rows"] if r["trial"] == "heartbeat_alive_pcm_stale")
    target["observed_path"] = "delayed"
    with pytest.raises(ValueError, match="expected observed direct"):
        evidence.validate(synthetic, tmp_path)


def test_capture_identity_and_scope_are_required(synthetic, tmp_path):
    row = synthetic["rows"][1]
    copy = tmp_path / "renamed.csv"
    copy.write_bytes((tmp_path / row["trace_file"]).read_bytes())
    row.update(trace_file=copy.name, start_ns=0)
    with pytest.raises(ValueError, match="overlapping"):
        evidence.validate(synthetic, tmp_path)
    copy.write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256"):
        evidence.validate(synthetic, tmp_path)
    copy.unlink()
    with pytest.raises(ValueError, match="missing"):
        evidence.validate(synthetic, tmp_path)


def test_panel_disposition_and_recovery_required(synthetic, tmp_path):
    row = synthetic["rows"][-2]
    row["residual_panel_us"] = None
    with pytest.raises(ValueError, match="residual"):
        evidence.validate(synthetic, tmp_path)
    row.update(panel="disconnected", observed_path="direct")
    with pytest.raises(ValueError, match="delayed"):
        evidence.validate(synthetic, tmp_path)


def test_setup_and_history_required(synthetic, tmp_path):
    synthetic["all_attempts_retained"] = False
    with pytest.raises(ValueError, match="history"):
        evidence.validate(synthetic, tmp_path)
    synthetic["all_attempts_retained"] = True
    del synthetic["setup"]["phase1_reference"]
    with pytest.raises(ValueError, match="traceability"):
        evidence.validate(synthetic, tmp_path)


def test_ambiguous_json_is_blocked(tmp_path):
    path = tmp_path / "worksheet.json"
    path.write_text('{"origin":"synthetic","origin":"measured"}', encoding="utf8")
    assert evidence.main(["check", str(path)]) == 2
