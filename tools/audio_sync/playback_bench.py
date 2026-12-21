"""Offline Phase 5 evidence screen. No capture, stimulus playback or device access."""
import argparse
import json
import math
from pathlib import Path

from tools.audio_sync.bypass_evidence import require, text, trace_digest, unique_keys


RATES = (44100, 48000)
DACS = ("uda1334a", "pcm5100")
HOSTS = ("iphone", "windows")
FAULTS = ("controller_loss", "clock_loss", "forced_underrun")
# Current AP policy, full timeouts with a continuously fresh peer. See
# network_recovery_policy.h and network_setup.cpp. Actual exhaustion is logged.
RETRY_REFERENCE_MS = 5_000 + 30_000 + 60_000 + 3 * 20_000
SETUP = ("run_id", "operator", "date_utc", "hardware", "firmware", "instruments", "observed_rates_reference",
         "calibration_reference", "uncertainty_budget", "direct_delay_reference", "busy_profile",
         "bypass_review", "battery_review", "stimulus_reference")
CONTROL = ("nextion", "crowpanel", "esp_now", "host_commands", "artwork", "metadata", "battery_voltage",
           "battery_percent", "battery_supply", "controls_during_playback", "ble_volume", "eq", "touch",
           "transport", "no_unintended_main_switch", "usb_insert", "usb_remove", "backlight_dim", "backlight_restore")
IDLE = ("starts_off", "user_mute_persists", "disabled_stays_silent", "main_unaffected", "no_stale_audio",
        "dim_without_interruption", "battery_sleep_after_off", "boot_wake", "usb_did_not_sleep")
NO_GAPS = ("missing", "duplicates", "ambiguous", "dropouts", "unexpected_silence", "clipped", "clock_slips")
RECOVERY = ("outage_ms", "stop_ms", "rejoin_ms", "fade_ms", "change", "before_marker", "after_marker",
            "auto_reconnected", "both_dacs_continuous", "silent_until_locked", "fresh_buffer", "fade_verified",
            "offline_change_verified", "missed_recoveries", "stale_frames", "audible_clicks", "kind",
            "previous_session", "new_session", "session_verified", "retry_exhausted_ms", "failed_auto_joins")


def blank(fields):
    return dict.fromkeys(fields)


def record(**fields):
    return dict(origin=None, record_id=None, **fields)


def pair():
    return record(
        capture_id=None, trace_file=None, trace_sha256=None, report_file=None, report_sha256=None,
        report_id=None, common_clock=None, clock_verified=None, delay_record_id=None,
        expected_markers=None, period_ms=None, complete_sequence=None, full_span_verified=None, errors=blank(NO_GAPS),
        signals={s: blank(("channel", "markers", "min_marker_rms", "noise_rms")) for s in ("main", "panel")},
        timing=blank(("raw_min_us", "raw_max_us", "raw_first_us", "raw_last_us", "fixture_offset_us",
                      "uncertainty_us", "drift_reviewed", "runaway_drift")),
        delay=blank(("main_min_ms", "main_max_ms", "panel_min_ms", "panel_max_ms", "uncertainty_ms")))


def worksheet(rates=RATES):
    require(all(type(r) is int and r in RATES for r in rates) and rates and len(set(rates)) == len(rates),
            "need distinct supported observed rates")
    runs = [record(rate_hz=rate, load=load, capture_mode=None, both_dacs_connected=None,
                   load_verified=None, controls=blank(CONTROL), missed_polls=None, battery_max_error_v=None,
                   pairs={dac: pair() for dac in DACS}) for rate in rates for load in ("normal", "busy")]
    return dict(
        schema=1, origin=None, setup=blank(SETUP), observed_rates_hz=list(rates), rates_verified=None,
        evidence_file=None, evidence_sha256=None, runs=runs,
        recoveries=[record(attempt=i, **blank(RECOVERY),
                           lag={dac: blank(("max_abs_us", "uncertainty_us")) for dac in DACS})
                    for i in range(1, 11)],
        listening=[record(host=h, actual_apple_music=None, program=None, listener=None, simultaneous=None,
                          observations=None, distances_m=blank((*DACS, "panel")), speaker_spacing_m=blank(DACS),
                          echo=None, drift=None,
                          dropouts=None, controls_verified=None) for h in HOSTS],
        faults=[record(fault=f, direct_both_dacs=None, no_stuck_output=None, panel_stopped=None,
                       actual_selector=None, selector_feedback_verified=None, lease_expiry_verified=None,
                       previous_session=None, new_session=None, session_verified=None,
                       selection_ms=None, residual_ms=None, overlap_ms=None, overlap_tolerance_ms=None, overlap_review=None,
                       unacceptable_overlap=None, unsafe_transition=None) for f in FAULTS],
        idle=record(**blank(IDLE), battery_play_idle_s=None, battery_off_sleep_s=None, usb_idle_s=None))


def numeric(value):
    return type(value) in (float, int) and math.isfinite(value)


def positive(value):
    return numeric(value) and value > 0


def flags(row, *keys):
    require(all(row.get(k) is True for k in keys), "missing or failed checks for " +
            ", ".join(k for k in keys if row.get(k) is not True))


def zero(row, keys):
    require(isinstance(row, dict) and all(type(row.get(k)) is int and row[k] == 0 for k in keys),
            "nonzero or missing error count")


def rows(value, n):
    require(isinstance(value, list) and len(value) == n, f"expected {n} records")
    return value


def fields(value, keys):
    require(isinstance(value, dict) and set(value) == set(keys), f"expected fields {keys}")
    return value


def check_origins(item, origin):
    if isinstance(item, dict):
        require(item.get("origin", origin) == origin, "mixed origins")
        for value in item.values():
            check_origins(value, origin)
    elif isinstance(item, list):
        for value in item:
            check_origins(value, origin)


class Evidence:
    def __init__(self, doc, directory):
        self.origin = doc.get("origin")
        require(self.origin in ("synthetic", "measured"), "blank or invalid origin")
        check_origins(doc, self.origin)
        self.root = Path(directory).resolve(strict=True)
        self.ids, self.cache, self.captures, self.reports = set(), {}, set(), set()
        self.archive = self.file(doc, "evidence")

    def identify(self, item, key="record_id"):
        require(isinstance(item, dict) and item.get("origin") == self.origin, "missing or mixed origin")
        value = item.get(key)
        require(text(value) and value.strip().casefold() not in self.ids, f"missing or reused {key}")
        self.ids.add(value.strip().casefold())

    def file(self, item, role):
        name, sha = item.get(role + "_file"), item.get(role + "_sha256")
        if self.origin == "synthetic":
            require(name is None and sha is None, "synthetic data cannot reference measured files")
            return None
        require(isinstance(name, str) and name.lower() != "synthetic.json", "missing or demo evidence")
        digest = trace_digest(self.root, name, self.cache)
        require(digest == sha, f"{role} SHA-256 mismatch")
        return digest


def check_lag(timing, seconds):
    require(isinstance(timing, dict), "missing timing")
    flags(timing, "drift_reviewed")
    require(timing.get("runaway_drift") is False, "unresolved drift")
    low, high, first, last, offset, error = (timing.get(k) for k in (
        "raw_min_us", "raw_max_us", "raw_first_us", "raw_last_us", "fixture_offset_us", "uncertainty_us"))
    require(all(numeric(v) for v in (low, high, first, last, offset)) and positive(error)
            and low <= first <= high and low <= last <= high, "invalid lag extrema or uncertainty")
    bound = max(abs(low - offset), abs(high - offset)) + error
    require(bound <= 1000, "calibrated lag including uncertainty exceeds 1 ms")
    return bound, (last - first) / seconds


def check_delay(delay):
    require(isinstance(delay, dict) and positive(delay.get("uncertainty_ms")), "missing delay uncertainty")
    margin = delay["uncertainty_ms"]
    for side in ("main", "panel"):
        low, high = delay.get(side + "_min_ms"), delay.get(side + "_max_ms")
        require(positive(low) and positive(high) and 100 + margin <= low <= high <= 160 - margin,
                "delay outside 100-160 ms including uncertainty")


def check_pair(p, evidence):
    evidence.identify(p)
    evidence.identify(p, "report_id")
    evidence.identify(p, "delay_record_id")
    flags(p, "clock_verified", "complete_sequence", "full_span_verified")
    require(text(p.get("common_clock")) and text(p.get("capture_id")), "missing timebase or capture")
    trace = evidence.file(p, "trace")
    report = evidence.file(p, "report")
    if report:
        evidence.reports.add(report)
    count = p.get("expected_markers")
    require(type(count) is int and count >= 1801 and p.get("period_ms") == 1000,
            "need at least 1801 consecutive one-second markers")
    zero(fields(p.get("errors"), NO_GAPS), NO_GAPS)
    channels = []
    for signal in fields(p.get("signals"), ("main", "panel")).values():
        require(isinstance(signal, dict) and text(signal.get("channel")) and type(signal.get("markers")) is int
                and signal["markers"] == count, "missing channel or unmatched markers")
        floor, level = signal.get("noise_rms"), signal.get("min_marker_rms")
        require(numeric(floor) and positive(level) and 0 <= floor < level <= 1, "silent or unresolved marker")
        channels.append(signal["channel"].strip().casefold())
    require(len(set(channels)) == 2, "duplicated channels")
    check_delay(p.get("delay"))
    bound, drift = check_lag(p.get("timing"), count - 1)
    return dict(worst_bound_us=bound, endpoint_drift_ppm=drift, seconds=count - 1,
                trace=trace, capture=p["capture_id"].strip().casefold())


def check_run(run, rate, load, evidence):
    evidence.identify(run)
    require(type(run.get("rate_hz")) is int and run["rate_hz"] == rate and run.get("load") == load,
            "missing rate or load case")
    flags(run, "both_dacs_connected", "load_verified")
    flags(fields(run.get("controls"), CONTROL), *CONTROL)
    zero(run, ("missed_polls",))
    error = run.get("battery_max_error_v")
    require(numeric(error) and 0 <= error <= 0.10, "missing or excessive battery error")
    mode = run.get("capture_mode")
    require(mode in ("shared", "paired"), "use shared or paired capture")
    pairs = fields(run.get("pairs"), DACS)
    metrics = {dac: check_pair(pairs[dac], evidence) for dac in DACS}
    a, b = (pairs[dac] for dac in DACS)
    if mode == "shared":
        require(all(a[k] == b[k] for k in ("capture_id", "common_clock", "expected_markers"))
                and metrics[DACS[0]]["trace"] == metrics[DACS[1]]["trace"]
                and a["signals"]["panel"] == b["signals"]["panel"]
                and a["signals"]["main"]["channel"].strip().casefold() != b["signals"]["main"]["channel"].strip().casefold(),
                "inconsistent shared capture or repeated DAC channel")
    for i, item in enumerate(metrics.values()):
        capture, trace = item.pop("capture"), item.pop("trace")
        if i == 0 or mode == "paired":
            require(capture not in evidence.captures and (trace is None or trace not in evidence.captures),
                    "reused data across distinct captures")
            evidence.captures.add(capture)
            if trace:
                evidence.captures.add(trace)
    return metrics


def check_session(row, retired, startup=False):
    flags(row, "session_verified")
    require("previous_session" in row, "missing session observation")
    old, new = row["previous_session"], row.get("new_session")
    if startup:
        require(old is None and row["stop_ms"] == 0, "startup has no preceding audio session")
    else:
        require(type(old) is int and 0 < old < 2**64, "missing previous session")
        retired.add(old)
    require(type(new) is int and 0 < new < 2**64 and new not in retired, "missing or reused session")
    retired.add(new)


def check_retry(row, retired):
    kind = row.get("kind")
    require(kind in ("link_loss", "ap_beyond_retries", "boot_ap_absent"), "missing recovery kind")
    check_session(row, retired, kind == "boot_ap_absent")
    require("failed_auto_joins" in row and "retry_exhausted_ms" in row, "missing retry observation")
    exhausted, failed = row["retry_exhausted_ms"], row["failed_auto_joins"]
    if kind == "ap_beyond_retries":
        require(type(failed) is int and failed == 3 and positive(exhausted)
                and row["outage_ms"] > max(RETRY_REFERENCE_MS, exhausted), "outage must extend beyond retry exhaustion")
    else:
        require(exhausted is None and failed is None, "use retry fields only for the exhaustion trial")


def check_recovery(row, attempt, evidence, retired):
    evidence.identify(row)
    require(type(row.get("attempt")) is int and row["attempt"] == attempt, "nonconsecutive recovery attempt")
    zero(row, ("missed_recoveries", "stale_frames", "audible_clicks"))
    flags(row, "auto_reconnected", "both_dacs_continuous", "silent_until_locked", "fresh_buffer", "fade_verified")
    require(row.get("change") in ("track", "seek", "same_track") and
            row.get("offline_change_verified") is (row["change"] != "same_track") and
            all(text(row.get(k)) for k in ("before_marker", "after_marker")) and
            row["before_marker"].strip().casefold() != row["after_marker"].strip().casefold(),
            "missing content observation or stale marker")
    require(all(positive(row.get(k)) for k in ("outage_ms", "rejoin_ms", "fade_ms")) and
            numeric(row.get("stop_ms")) and 0 <= row["stop_ms"] <= row["outage_ms"],
            "incomplete outage, stop, rejoin or fade timing")
    check_retry(row, retired)
    bounds = []
    for lag in fields(row.get("lag"), DACS).values():
        require(isinstance(lag, dict) and numeric(lag.get("max_abs_us")) and lag["max_abs_us"] >= 0 and
                positive(lag.get("uncertainty_us")), "missing recovery timing")
        bounds.append(lag["max_abs_us"] + lag["uncertainty_us"])
    require(max(bounds) <= 1000, "recovery lag exceeds 1 ms")
    return max(bounds)


def check_recoveries(recoveries, evidence, retired):
    bounds = [check_recovery(r, i, evidence, retired) for i, r in enumerate(recoveries, 1)]
    require({"boot_ap_absent", "ap_beyond_retries"} <= {r["kind"] for r in recoveries},
            "need both startup without AP and outage beyond retry exhaustion")
    require(any(r["change"] == "track" for r in recoveries), "missing verified offline track change")
    return bounds


def check_listening(row, host, evidence):
    evidence.identify(row)
    require(row.get("host") == host and all(text(row.get(k)) for k in ("listener", "program", "observations")),
            "missing host or listening notes")
    flags(row, "actual_apple_music", "simultaneous", "controls_verified")
    distances = fields(row.get("distances_m"), (*DACS, "panel"))
    require(all(positive(m) for m in distances.values()), "missing listening distance")
    for dac, spacing in fields(row.get("speaker_spacing_m"), DACS).items():
        a, b = distances[dac], distances["panel"]
        require(positive(spacing) and abs(a - b) <= spacing <= a + b, "inconsistent speaker spacing")
    require(row.get("echo") is False and row.get("drift") is False, "unresolved audible echo or drift")
    zero(row, ("dropouts",))


def check_fault(row, fault, evidence, retired):
    evidence.identify(row)
    require(row.get("fault") == fault, "missing fault case")
    flags(row, "direct_both_dacs", "no_stuck_output", "panel_stopped", "selector_feedback_verified",
          "lease_expiry_verified")
    require(row.get("actual_selector") == "direct", "direct physical selector not confirmed")
    check_session(row, retired)
    require(all(numeric(row.get(k)) and row[k] >= 0 for k in ("selection_ms", "residual_ms", "overlap_ms"))
            and positive(row.get("overlap_tolerance_ms")) and text(row.get("overlap_review"))
            and row.get("unacceptable_overlap") is False and row.get("unsafe_transition") is False,
            "unreviewed or unsafe bypass transition")
    expected = max(0, row["residual_ms"] - row["selection_ms"])
    require(abs(row["overlap_ms"] - expected) <= row["overlap_tolerance_ms"] + 1e-12,
            "overlap inconsistent with selection and residual timing")


def check(doc, directory):
    require(isinstance(doc, dict) and type(doc.get("schema")) is int and doc["schema"] == 1, "invalid schema")
    evidence = Evidence(doc, directory)
    setup = doc.get("setup")
    require(isinstance(setup, dict) and all(text(setup.get(k)) for k in SETUP), "missing setup or references")
    flags(doc, "rates_verified")
    rates = doc.get("observed_rates_hz")
    require(isinstance(rates, list) and rates and all(type(r) is int and r in RATES for r in rates)
            and len(set(rates)) == len(rates), "invalid or unsupported observed rates")
    runs = rows(doc.get("runs"), len(rates) * 2)
    metrics = {}
    for i, run in enumerate(runs):
        rate, load = rates[i // 2], ("normal", "busy")[i % 2]
        metrics[f"{rate}_{load}"] = check_run(run, rate, load, evidence)
    if evidence.archive:
        require(evidence.archive not in evidence.captures | evidence.reports and
                evidence.captures.isdisjoint(evidence.reports), "archive, waveform and timing report must differ")
    recoveries = rows(doc.get("recoveries"), 10)
    retired = set()
    bounds = check_recoveries(recoveries, evidence, retired)
    for row, host in zip(rows(doc.get("listening"), len(HOSTS)), HOSTS):
        check_listening(row, host, evidence)
    for row, fault in zip(rows(doc.get("faults"), len(FAULTS)), FAULTS):
        check_fault(row, fault, evidence, retired)
    idle = doc.get("idle")
    evidence.identify(idle)
    flags(idle, *IDLE)
    require(all(positive(idle.get(k)) and idle[k] > 600 for k in
                ("battery_play_idle_s", "battery_off_sleep_s", "usb_idle_s")), "incomplete idle test")
    return dict(status="SYNTHETIC_ONLY" if evidence.origin == "synthetic" else "REQUIRES_PHYSICAL_REVIEW",
                physical_acceptance=False, origin=evidence.origin, pairs=metrics, recoveries=len(bounds),
                worst_steady_us=max(m["worst_bound_us"] for run in metrics.values() for m in run.values()),
                worst_recovery_us=max(bounds), max_overlap_ms=max(r["overlap_ms"] for r in doc["faults"]),
                **{"max_" + k: max(r[k] for r in recoveries) for k in ("outage_ms", "stop_ms", "rejoin_ms", "fade_ms")})


def demo(rates=RATES):
    """Fabricated measurements and observations for exercising the schema."""
    doc = worksheet(rates)
    doc.update(origin="synthetic", rates_verified=True, setup=dict.fromkeys(SETUP, "fabricated fixture"))

    def fill(row, label, **data):
        row.update(origin="synthetic", record_id=label, **data)

    for i, run in enumerate(doc["runs"]):
        shared = i % 2 == 0
        fill(run, f"run-{i}", capture_mode="shared" if shared else "paired", both_dacs_connected=True,
             load_verified=True, controls=dict.fromkeys(CONTROL, True), missed_polls=0, battery_max_error_v=0.03)
        for name, p in run["pairs"].items():
            label = f"{i}-{name}"
            capture = f"shared-{i}" if shared else f"paired-{label}"
            fill(p, label, capture_id=capture, common_clock=f"clock-{capture}", clock_verified=True,
                 report_id=f"report-{label}", delay_record_id=f"delay-{label}", expected_markers=1801,
                 period_ms=1000, complete_sequence=True, full_span_verified=True, errors=dict.fromkeys(NO_GAPS, 0))
            for side, s in p["signals"].items():
                s.update(channel=name if side == "main" else "panel", markers=1801, min_marker_rms=0.1, noise_rms=0.005)
            p["timing"].update(raw_min_us=-400, raw_max_us=300, raw_first_us=-200, raw_last_us=100,
                               fixture_offset_us=50, uncertainty_us=100, drift_reviewed=True, runaway_drift=False)
            p["delay"].update(main_min_ms=119, main_max_ms=121, panel_min_ms=119, panel_max_ms=121, uncertainty_ms=0.2)
    for r in doc["recoveries"]:
        i = r["attempt"]
        kind = {1: "boot_ap_absent", 2: "ap_beyond_retries"}.get(i, "link_loss")
        fill(r, f"recovery-{i}", kind=kind, outage_ms=190000 if i == 2 else 2000,
             stop_ms=0 if i == 1 else 25, rejoin_ms=870, fade_ms=200, change="track" if i == 5 else "same_track",
             previous_session=None if i == 1 else i - 1, new_session=i, session_verified=True,
             retry_exhausted_ms=155000 if i == 2 else None, failed_auto_joins=3 if i == 2 else None,
             before_marker=f"old-{i}", after_marker=f"new-{i}", auto_reconnected=True, both_dacs_continuous=True,
             silent_until_locked=True, fresh_buffer=True, fade_verified=True, offline_change_verified=i == 5,
             missed_recoveries=0, stale_frames=0, audible_clicks=0)
        for lag in r["lag"].values():
            lag.update(max_abs_us=400, uncertainty_us=100)
    for r in doc["listening"]:
        fill(r, r["host"], actual_apple_music=True, program="fabricated program", listener="fixture",
             simultaneous=True, observations="fabricated observation", echo=False, drift=False, dropouts=0,
             controls_verified=True, distances_m=dict.fromkeys((*DACS, "panel"), 1.0),
             speaker_spacing_m=dict.fromkeys(DACS, 0.75))
    for i, r in enumerate(doc["faults"], 11):
        fill(r, r["fault"], direct_both_dacs=True, no_stuck_output=True, panel_stopped=True, selection_ms=8,
             actual_selector="direct", selector_feedback_verified=True, lease_expiry_verified=True, overlap_tolerance_ms=0.1,
             previous_session=i - 1, new_session=i, session_verified=True,
             residual_ms=12, overlap_ms=4, overlap_review="fabricated decision", unacceptable_overlap=False,
             unsafe_transition=False)
    fill(doc["idle"], "idle", **dict.fromkeys(IDLE, True), battery_play_idle_s=660, battery_off_sleep_s=601, usb_idle_s=660)
    return doc


GUIDE = """# Phase 5 private listening and timing record

This offline checker reviews declarations and hashes. It never grants
physical acceptance, analyzes sound, operates equipment or authorizes
setup changes. Keep evidence private. Do not record or distribute music.
Only synthetic.json contains invented numbers and simulated observations.

From the repository root use Python 3.11 or later.

    python -B -m tools.audio_sync.playback_bench init NEW_DIR --rates 44100 48000
    python -B -m tools.audio_sync.playback_bench check NEW_DIR/worksheet.json

## Evidence

Use one dated record per setup. Include every supported rate actually
observed at the BM83, verified against Phase 1. Unexpected rates block
review. The default template includes both rates. A single-rate template
is only appropriate with evidence that the other rate never occurs.
Record setup identifiers, calibration and references to physical bypass,
battery and fixture reviews. Replace nulls with measured values. Preserve
all failures and test attempts. Use measured for every origin in a physical
run. Training data stays synthetic. Never relabel the example.

For measured runs place a nonempty evidence archive, raw timing captures
and independent timing reports beside this file under distinct simple
filenames. Enter their lowercase SHA-256 digests. Include unique record_id
locators in the archive for each run, pair, recovery, fault, listening
session and idle trial. Each delay_record_id locates the separate calibrated
added-delay comparison. Each report_id identifies a unique pair result
in its timing report. Archive setup and nonmusic telemetry, operator notes,
event logs and timing evidence. The checker cannot establish authenticity,
verify the contents or prove every tested rate was declared.

## Continuous timing

For each rate under normal and busy network load, keep both DACs connected.
Use a calibrated common clock for each pair. In shared mode use a single
three-channel recording and capture_id, naming two distinct main channels
and one identical panel channel. In paired mode use two complete separate
recordings with their own concurrent main and panel channels. Never align
independent unsynchronized recordings by ear. Record enough lead and tail
to resolve every expected chirp, at least 1,801 consecutive one-second
markers spanning 1,800 seconds. Confirm the complete span in the traces.
Count missing, duplicate and ambiguous detections. Check for gaps between
markers, clock slips, clipping and unexpected silence over the entire run.
For each channel enter the minimum marker RMS and a representative noise
floor in normalized units. Review signal quality separately.

Enter uncorrected signed panel minus main lag in microseconds, including
the true extrema, first and last markers. Use the signed instrument path
offset from a separate simultaneous-input calibration. Never remove actual
speaker delay as an instrument correction. If a timing report already
subtracts this offset, add it back before filling the raw fields. Enter
a positive uncertainty bound including calibration, detection and timebase error.
Both corrected extrema plus uncertainty must fit within 1 ms. Review the
full drift trace for excursions and runaway drift. The reported endpoint
change per nominal second is descriptive. Record min and max additional
delay for each path relative to the same direct DAC baseline on a common
source timebase. Two output waveforms alone cannot show this. With separate
direct and delayed DAC runs, one conservative panel range adds the smallest
corrected panel-minus-DAC lag to the minimum added DAC delay and the largest
lag to the maximum. Use consistent millisecond units and include both
uncertainties in the common delay bound. Each range including uncertainty
must fit inside 100 to 160 ms.

Check simultaneous Nextion, CrowPanel, host and ESP-NOW controls, artwork,
metadata and fresh battery voltage, percentage and supply throughout.
Verify BLE volume, EQ, touch, transport and absence of unintended main
path switches. Record USB insertion and removal and backlight dim and
restore transitions. Use separately identified intervals for disruptive
controls. Keep the complete uninterrupted timing span in each case.
Use controls compatible with uninterrupted playback for timing trials.
Record missed polls and the largest absolute battery error against the
meter across raw, reported and displayed readings.

## Listening, failure and recovery

Keep ten consecutive recovery attempts. Use link_loss for ordinary outages.
Include a boot_ap_absent startup with the AP unavailable at power-up.
Record null previous_session and zero stop_ms for this initially silent
trial. Include a separate ap_beyond_retries outage. Log three failed
automatic joins and elapsed retry_exhausted_ms from loss. The outage
must exceed both actual exhaustion and the 155,000 ms reference for three
full 20 s timeouts plus 5, 30 and 60 s waits. These waits describe the
existing bounded policy. Leave both retry fields null for other kinds.

Use change equal to track for at least one verified track switch while
offline. Use seek or same_track for other cases. Set offline_change_verified
true for a switch or seek and false for same_track. Always record distinct
source marker IDs before and after, including the initial silent trial.
Verify each new session against the trace and enter nonzero unsigned 64-bit
session IDs. Never reuse a retired session. Measure outage length, time from loss to panel stop,
restoration to synchronized restart and actual fade duration. Verify the
main DACs remain active, no old sound plays, the panel automatically locks,
refills and fades in. Record missed recoveries, stale frames and clicks.
For each DAC record the maximum absolute calibrated lag after rejoin and
its positive uncertainty. No recovery timeout is inferred by this tool.

Listen to actual Apple Music from iPhone and Windows in separate sessions.
Record each listener-to-speaker distance in distances_m and the separate
panel-to-main speaker distances in speaker_spacing_m by DAC. Use metres
and the same physical reference points throughout. Record program, controls,
perceived echo, drift and any dropouts. Keep these observations separate
from the electrical timing measurements.

For each fault verify actual_selector is direct from physical feedback,
expiry of the last authorization, and a fresh session on qualified recovery.
Record milliseconds from fault to confirmed direct selection, milliseconds
from that same fault to final residual panel sound and measured overlap
with direct selection. The expected overlap is the larger of zero and
residual_ms minus selection_ms. Enter the positive combined measurement
uncertainty in overlap_tolerance_ms and support it in the calibration record.
Review each overlap and transition with the physical bypass record.
For clock loss confirm both DACs after valid input returns. Verify mute
and Off through reconnection, uninterrupted dimmed playback beyond ten
minutes, battery sleep after Off, BOOT wake and USB idle behavior. Use
seconds since last touch. Exit 2 means blocked. Exit 0 only indicates
record consistency. Human review of all evidence is always required.
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "check"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--rates", type=int, nargs="+")
    args = parser.parse_args(argv)
    path = args.path
    try:
        if args.action == "init":
            rates = args.rates or RATES
            data = (("README.md", GUIDE), ("worksheet.json", json.dumps(worksheet(rates), indent=2)),
                    ("synthetic.json", json.dumps(demo(rates), indent=2)))
            path.mkdir(mode=0o700)
            for name, value in data:
                with (path / name).open("x", encoding="utf-8") as out:
                    out.write(value.rstrip() + "\n")
            report = dict(status="BLANK", physical_acceptance=False)
        else:
            require(args.rates is None, "rates must come from the worksheet")
            doc = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
            report = check(doc, path.parent)
    except (ValueError, OSError, OverflowError, RecursionError) as exc:
        print(json.dumps(dict(status="BLOCKED", physical_acceptance=False, reason=str(exc))))
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
