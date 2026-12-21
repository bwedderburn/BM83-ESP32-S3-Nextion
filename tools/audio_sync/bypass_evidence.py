"""Offline completeness screen for private bypass evidence. No device I/O.

The tool checks declarations, trace identity and consistency. It cannot tell
whether a trace was actually measured or adjudicate its electrical limits.
"""
import argparse
import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path
import re


TRIALS = (
    "power_up_controller_absent", "controller_reset", "software_reload",
    "controller_power_loss", "heartbeat_stuck_high", "heartbeat_stuck_low",
    "heartbeat_alive_pcm_stale", "clock_loss", "boot_loop",
    "forced_underrun", "recovery",
)
REPEATS = 10
OUTPUTS = {"isolated": ("test_load",), "dual_dac": ("uda1334a", "pcm5100"),
           "restored": ("uda1334a", "pcm5100")}
SETUP = ("run_id", "operator", "acquisition_utc", "hardware_revision",
         "firmware_id", "instruments", "stimulus", "phase1_reference",
         "electrical_limits_reference")
HAZARDS = ("contention", "uncontrolled_pulse", "backfeed", "stuck_delayed",
           "stuck_silent", "unsafe_transition")


def matrix():
    for stage in ("isolated", "dual_dac"):
        for trial in TRIALS:
            for repeat in range(1, REPEATS + 1):
                yield stage, trial, repeat
    yield "restored", "harness_removed", 1


def worksheet():
    rows = []
    for stage, trial, repeat in matrix():
        rows.append({
            "stage": stage, "trial": trial, "repeat": repeat,
            "origin": None, "attempt": None, "event_id": None, "trace_file": None, "sha256": None,
            "start_ns": None, "event_ns": None, "selected_ns": None, "end_ns": None,
            "gain_down": None, "stimulus_verified": None, "observed_path": None,
            "cross_power_check": None, "panel": None, "residual_panel_us": None,
            "hazards": dict.fromkeys(HAZARDS),
            "waveforms": {name: dict.fromkeys(("channel", "verified", "gap_us", "click", "skip_us"))
                          for name in OUTPUTS[stage]},
        })
    return {"schema": 1, "origin": None, "setup": dict.fromkeys(SETUP),
            "all_attempts_retained": None, "rows": rows}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and value.strip().casefold() not in {
        "", "-", "?", "tbd", "n/a", "unknown", "none", "pending", "unmeasured"
    }


def duration(value):
    return (type(value) in (int, float) and 0 <= value and
            (type(value) is int or math.isfinite(value)))


def trace_digest(root, name, cache):
    # Only local regular files directly beside the worksheet. In particular
    # never treat a Windows device name, alternate stream or UNC path as data.
    require(text(name) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name)
            and not name.endswith(".")
            and not re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", name.split(".")[0], re.I)
            and name.lower() not in ("worksheet.json", "readme.md"), "invalid trace filename")
    if name not in cache:
        path = root / name
        require(not path.is_symlink() and path.is_file() and path.resolve().parent == root
                and path.stat().st_size > 0, "missing, empty or linked trace")
        with path.open("rb") as source:
            cache[name] = hashlib.file_digest(source, "sha256").hexdigest()
    return cache[name]


def validate_row(row, expected, origin, root, seen, ends, cache):
    stage, trial, repeat = expected
    require(isinstance(row, dict) and type(row.get("repeat")) is int
            and (row.get("stage"), row.get("trial"), row["repeat"]) == expected,
            "missing or out-of-order trial/repeat")
    require(row.get("origin") == origin, "mixed or missing evidence origin")
    event = row.get("event_id")
    require(text(event) and event.strip().casefold() not in seen, "missing or reused event ID")
    seen.add(event.strip().casefold())
    require(row.get("gain_down") is True and row.get("stimulus_verified") is True,
            "gain or challenge not confirmed")
    target = "delayed" if trial == "recovery" else "direct"
    require(row.get("observed_path") == target, f"expected observed {target} path")
    require(text(row.get("cross_power_check")), "missing cross-power observation")
    flags = row.get("hazards")
    require(isinstance(flags, dict) and set(flags) == set(HAZARDS)
            and all(v is False for v in flags.values()), "hazard present or unchecked")

    panel = row.get("panel")
    require(panel in ("connected", "disconnected", "not_equipped")
            and "residual_panel_us" in row, "missing panel disposition")
    residual = row["residual_panel_us"]
    if stage == "isolated":
        require(panel != "connected", "isolated stage requires an isolated load")
    require(duration(residual) if panel == "connected" else residual is None,
            "missing or inapplicable panel residual")

    waveforms = row.get("waveforms")
    require(isinstance(waveforms, dict) and set(waveforms) == set(OUTPUTS[stage]),
            "wrong waveform channels for stage")
    channels = set()
    for output, signal in waveforms.items():
        require(isinstance(signal, dict) and signal.get("verified") is True
                and text(signal.get("channel")) and type(signal.get("click")) is bool
                and duration(signal.get("gap_us")) and duration(signal.get("skip_us")),
                f"incomplete or failed {output} waveform")
        channels.add(signal["channel"].strip().casefold())
    require(len(channels) == len(waveforms), "DAC channels must be distinct")

    stamps = [row.get(key) for key in ("start_ns", "event_ns", "selected_ns", "end_ns")]
    require(all(type(t) is int for t in stamps), "need integer capture timestamps")
    start, trigger, selected, end = stamps
    require(start < trigger <= selected < end, "invalid measurement window")
    digest = trace_digest(root, row.get("trace_file"), cache)
    require(row.get("sha256") == digest, "trace SHA-256 mismatch")
    require(start >= ends.get(digest, start), "overlapping, reused or reversed trace windows")
    ends[digest] = end
    return selected - trigger


def validate(doc, directory):
    """Return a review summary, or raise ValueError on the first blocker."""
    require(isinstance(doc, dict) and type(doc.get("schema")) is int and doc["schema"] == 1,
            "invalid schema")
    origin = doc.get("origin")
    require(origin in ("measured", "synthetic"), "blank or invalid origin")
    setup = doc.get("setup")
    require(isinstance(setup, dict) and all(text(setup.get(k)) for k in SETUP),
            "incomplete setup or traceability")
    require(datetime.fromisoformat(setup["acquisition_utc"]).tzinfo == timezone.utc,
            "need UTC acquisition time with explicit offset")
    require(doc.get("all_attempts_retained") is True, "attempt history not confirmed")
    rows = doc.get("rows")
    expected = list(matrix())
    require(isinstance(rows, list) and len(rows) == len(expected),
            f"expected {len(expected)} rows including restoration")
    seen, ends, cache = set(), {}, {}
    root = Path(directory).resolve(strict=True)
    delays, tails, signals = [], [], []
    for i, (row, spec) in enumerate(zip(rows, expected), 1):
        try:
            delays.append(validate_row(row, spec, origin, root, seen, ends, cache))
            attempt = row.get("attempt")
            require(type(attempt) is int and attempt > 0 and
                    (spec[2] == 1 or attempt == rows[i - 2]["attempt"] + 1),
                    "missing or nonconsecutive recorded attempt")
        except ValueError as exc:
            raise ValueError(f"row {i} {spec}: {exc}") from exc
        if row["panel"] == "connected":
            tails.append(row["residual_panel_us"])
        signals.extend(row["waveforms"].values())
    return {
        "status": "SYNTHETIC_ONLY" if origin == "synthetic" else "REQUIRES_PHYSICAL_REVIEW",
        "physical_acceptance": False, "origin": origin, "rows": len(rows),
        "distinct_traces": len(ends), "max_selection_ns": max(delays),
        "max_gap_us": max(s["gap_us"] for s in signals),
        "max_skip_us": max(s["skip_us"] for s in signals),
        "waveforms_with_clicks": sum(s["click"] for s in signals),
        "panel_observations": len(tails), "max_panel_residual_us": max(tails, default=None),
    }


GUIDE = """# Phase 3 private bypass evidence

This is a blank record for a separately authorized, qualified bench session.
It does not authorize energizing the harness or setting electrical limits.
Use a separate folder for every setup and keep raw evidence private. The
checker validates declarations, ordering and hashes. It cannot inspect the
waveforms or prove hardware provenance. It never grants physical acceptance.

## Before recording

Use one origin throughout, either `measured` for actual instrument captures
or `synthetic` for models and training data. Never relabel simulations. Record
the run ID, operator, UTC start such as YYYY-MM-DDTHH:MM:SSZ, hardware revision,
firmware identifiers, instruments and calibration, stimulus, Phase 1 evidence
and the reviewed electrical limits reference. A change of setup needs its
own record. Leave unknowns null. A blank, missing or failed check blocks review.

## Trial order

Keep gain down. Establish safe operation on an isolated test load first.
Only proceed to both DACs after the isolated results have been reviewed.
In each stage retain ten consecutive, distinct transitions for every listed
challenge. Preserve aborted and failed runs separately. Never replace a failed
row with a later success. Start a fresh record after correction. Confirm
`all_attempts_retained` only when that history is preserved. Finally verify
both DACs on the original direct path after harness removal.

## Record each event

- Keep the prefilled stage, trial and repeat in order. Enter the positive
  `attempt` number from the original run log and a unique instrument event
  ID. Attempts must be consecutive within each stage and trial. Put each
  nonempty trace bundle beside this file with
  a simple local filename and its lowercase SHA-256. Keep raw traces, channel
  mapping and setup evidence together. Multiple events in one capture need
  chronological, nonoverlapping windows. Use its native time origin.
- Record integer nanoseconds for window start, stimulus event, first confirmed
  stable selection and window end. Selection delay is selected minus event.
  If the direct path was already stable, document that observation and use
  the event time for selection. Verify the actual path independently of the
  command. Recovery requires qualified delayed playback. All other trials
  require direct routing, including a live heartbeat with stalled PCM.
- Set `gain_down` and `stimulus_verified` from observed evidence. Record
  rail readings with units and power states in `cross_power_check`. Mark each
  hazard explicitly true or false. A hazard blocks review. Evaluate against
  the documented setup limits, including any unacceptable clicks or skips.
- For each required waveform give the unique instrument channel or trace
  reference, verified signal recovery, measured gap and forward skip in
  microseconds, and a boolean click observation from the waveform. Verify
  both DAC outputs independently. With clocks absent, record the interruption
  and assess audio after the clocks and valid stimulus return. Do not treat
  an inactive source as evidence of healthy fallback.
- Record `panel` as `disconnected` or `not_equipped` for the isolated load.
  Leave `residual_panel_us` null whenever unobserved for these reasons.
  For a `connected` panel, record measured residual audio after the event
  in microseconds, including any queued output. Zero requires evidence.
  Unobserved panel behavior remains unverified.

## Review

From the checkout run `python -B -m tools.audio_sync.bypass_evidence check
<path-to-worksheet.json>` on one line. Exit 2 means blocked. Exit 0 only
indicates that the record passed consistency checks. Synthetic results remain
SYNTHETIC_ONLY. Measured records require separate human review of every
trace, the full consecutive attempt history, gain settings, cross-power,
selection delays, discontinuities and residual panel sound. No electrical
or acoustic thresholds are inferred from these records.
"""


def unique_keys(pairs):
    result = {}
    for name, value in pairs:
        require(name not in result, f"duplicate JSON key {name}")
        result[name] = value
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "check"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args(argv)
    path = args.path
    try:
        if args.action == "init":
            path.mkdir(mode=0o700)
            for name, content in (("README.md", GUIDE), ("worksheet.json", json.dumps(worksheet(), indent=2))):
                with (path / name).open("x", encoding="utf-8") as f:
                    f.write(content.rstrip() + "\n")
            report = {"status": "BLANK", "physical_acceptance": False, "rows": len(list(matrix()))}
        else:
            doc = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
            report = validate(doc, path.parent)
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "BLOCKED", "physical_acceptance": False, "reason": str(exc)}))
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
