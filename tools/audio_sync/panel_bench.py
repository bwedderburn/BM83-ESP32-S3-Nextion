"""Offline CrowPanel battery calibration and evidence screen. Never programs a target."""
import argparse
import itertools
import json
import math
import struct
from pathlib import Path

from tools.audio_sync.bypass_evidence import require, text, trace_digest, unique_keys


# GPIO17, firmware/crowpanel-remote/platformio.ini and src/battery.cpp.
BASELINE = 2.485
TOLERANCE_V = 0.10
MODES = ("off", "silent", "playing", "muted")
SETUP = ("run_id", "operator", "panel_revision", "firmware", "dmm_and_instruments",
         "speaker_and_fixture", "limits_reference", "gpio17_isolation_reference")
LIMITS = ("peak_ma", "sag_mv", "hotspot_c", "low_test_vrms")
ERRORS = ("invalid_readings", "missed_polls", "adc_errors", "false_supply_changes",
          "brownouts", "audio_errors")
UI = ("dim_audio_uninterrupted", "touch_wakes_without_command", "touch_controls",
      "artwork_updates", "main_controls", "local_mute_only", "off_stops_audio",
      "off_allows_battery_sleep", "boot_wake_and_reconnect", "usb_no_sleep")


def matrix():
    return itertools.product(("bat", "usb"), ("bright", "dim"), MODES)


def point():
    return dict.fromkeys(("origin", "record_id", "wifi_active", "stable", "battery_dmm_v",
                          "midpoint_dmm_v", "raw32"))


def worksheet():
    rows = []
    for source, display, mode in matrix():
        row = dict(point(), source=source, display=display, mode=mode, errors=dict.fromkeys(ERRORS))
        row.update(dict.fromkeys(("condition_verified", "usb_present", "inferred_supply",
                                  "reported_v", "displayed_v", "percent", "voltage_updates", "percent_updates",
                                  "average_ma", "peak_ma", "sag_mv", "hotspot_c")))
        rows.append(row)
    return dict(schema=1, origin=None, setup=dict.fromkeys(SETUP), trace_file=None, sha256=None,
                calibration=[point() for _ in range(3)], tested_ratio=None, ratio_review=None,
                limits=dict.fromkeys(LIMITS), independent_run=None, validation=rows,
                ux=dict(dict.fromkeys(UI), origin=None, record_id=None, battery_play_idle_s=None,
                        battery_off_sleep_s=None, usb_off_idle_s=None),
                tones=[dict(channel=c, record_id=None, origin=None, confirmed_low=None,
                            distinct_marker_verified=None, speaker_vrms=None) for c in ("left", "right")])


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def f32(value):
    return struct.unpack("f", struct.pack("f", value))[0]


def gauge_values(raw32, ratio):
    # battery.cpp computes in binary32. main.cpp renders the unrounded poll
    # twice, as %.3f telemetry and int(volts * 100.0f + 0.5f) for LVGL.
    avg = sum(sorted(raw32)[8:24]) / 16
    pin = f32(f32(avg / 4095) * f32(3.30))
    volts = f32(pin * f32(ratio))
    require(2.5 <= volts <= 4.5, "gauge would show no reading")
    return volts, float(f"{volts:.3f}"), int(f32(f32(volts * 100) + 0.5)) / 100


def identify(row, origin, seen):
    require(isinstance(row, dict) and row.get("origin") == origin, "missing or mixed origin")
    key = row.get("record_id")
    require(text(key) and key.strip().casefold() not in seen, "missing or repeated record ID")
    seen.add(key.strip().casefold())


def sample(row, origin, seen):
    identify(row, origin, seen)
    require(row.get("wifi_active") is True and row.get("stable") is True, "need stable Wi-Fi-on point")
    counts = row.get("raw32")
    require(isinstance(counts, list) and len(counts) == 32 and
            all(type(c) is int and 0 <= c <= 4095 for c in counts), "need 32 raw 12-bit readings")
    center = sorted(counts)[8:24]
    require(0 < center[0] and center[-1] < 4095, "rail reading survived trimming")
    battery, midpoint = row.get("battery_dmm_v"), row.get("midpoint_dmm_v")
    require(number(battery) and 2.50 <= battery <= 4.50 and number(midpoint)
            and 0 < midpoint < min(battery, 3.30), "invalid DMM point")
    return battery, midpoint, sum(center) / 16 / 4095 * 3.30


def worst(points, ratio):
    return max(abs(battery - pin * ratio) for battery, _, pin in points)


def fit(doc, root, seen):
    require(isinstance(doc, dict) and type(doc.get("schema")) is int and doc["schema"] == 1, "bad schema")
    origin = doc.get("origin")
    require(origin in ("measured", "synthetic"), "blank or invalid origin")
    setup = doc.get("setup")
    require(isinstance(setup, dict) and all(text(setup.get(k)) for k in SETUP), "incomplete setup")
    if origin == "measured":
        digest = trace_digest(Path(root).resolve(strict=True), doc.get("trace_file"), {})
        require(doc.get("sha256") == digest, "trace SHA-256 mismatch")
    data = doc.get("calibration")
    require(isinstance(data, list) and len(data) >= 3, "need at least three calibration points")
    pts = sorted(sample(row, origin, seen) for row in data)
    require(all(all(x < y for x, y in zip(a, b)) for a, b in zip(pts, pts[1:])),
            "need distinct increasing battery, midpoint and ADC levels")
    # The firmware uses a single multiplier, with no additive offset.
    ratio = sum(v * pin for v, _, pin in pts) / sum(pin * pin for _, _, pin in pts)
    require(worst(pts, ratio) <= TOLERANCE_V + 1e-12, "single multiplier does not fit calibration points")
    return dict(status="SYNTHETIC_ONLY" if origin == "synthetic" else "REQUIRES_PHYSICAL_REVIEW",
                physical_acceptance=False, origin=origin, baseline_ratio=BASELINE, candidate_ratio=ratio,
                calibration_count=len(pts), fit_span_v=[pts[0][0], pts[-1][0]],
                fit_max_error_v=worst(pts, ratio), validation_checked=False)


def check_load(row, limits):
    require(row.get("condition_verified") is True and
            row.get("usb_present") is (row["source"] == "usb"), "physical condition unconfirmed")
    require(row.get("inferred_supply") == row["source"], "unknown or mismatched inferred supply after step")
    errors = row.get("errors")
    require(isinstance(errors, dict) and set(errors) == set(ERRORS) and
            all(type(n) is int and n == 0 for n in errors.values()), "error observed or unchecked")
    require(all(type(row.get(k)) is int and row[k] >= 2 for k in ("voltage_updates", "percent_updates")),
            "no repeated gauge updates")
    require(type(row.get("percent")) is int and 0 <= row["percent"] <= 100, "missing or invalid percentage")
    require(all(number(row.get(k)) and row[k] <= limits[k] for k in ("peak_ma", "sag_mv", "hotspot_c"))
            and number(row.get("average_ma")) and 0 < row["average_ma"] <= row["peak_ma"]
            and row["sag_mv"] >= 0 and row["hotspot_c"] > -273.15,
            "draw, sag or temperature missing or outside fixture limits")


def check_ux(doc, seen):
    ux = doc.get("ux")
    identify(ux, doc["origin"], seen)
    require(all(ux.get(k) is True for k in UI), "failed or missing UX observation")
    require(all(number(ux.get(k)) and ux[k] > 600 for k in ("battery_play_idle_s", "usb_off_idle_s"))
            and number(ux.get("battery_off_sleep_s")) and ux["battery_off_sleep_s"] >= 600,
            "incomplete idle or sleep check")
    tones = doc.get("tones")
    require(isinstance(tones, list) and len(tones) == 2, "need left and right tests")
    for row, channel in zip(tones, ("left", "right")):
        identify(row, doc["origin"], seen)
        require(row.get("channel") == channel and row.get("confirmed_low") is True and
                row.get("distinct_marker_verified") is True and number(row.get("speaker_vrms")) and
                0 < row["speaker_vrms"] <= doc["limits"]["low_test_vrms"], f"invalid {channel} test")


def check(doc, root):
    seen = set()
    report = fit(doc, root, seen)
    ratio = doc.get("tested_ratio")
    require(number(ratio) and ratio > 0 and text(doc.get("ratio_review")), "untested or unreviewed ratio")
    limits = doc.get("limits")
    require(isinstance(limits, dict) and all(number(limits.get(k)) and limits[k] > 0 for k in LIMITS),
            "missing reviewed fixture limits")
    rows = doc.get("validation")
    require(doc.get("independent_run") is True, "need separate validation acquisitions")
    require(isinstance(rows, list) and len(rows) == len(list(matrix())), "missing validation cases")
    pts, errors, screen_errors, raw_errors = [], [], [], []
    for row, key in zip(rows, matrix()):
        battery, mid, pin = sample(row, doc["origin"], seen)
        require(tuple(row.get(k) for k in ("source", "display", "mode")) == key, "incorrect case order")
        check_load(row, limits)
        volts, telemetry, label = gauge_values(row["raw32"], ratio)
        reported, displayed = row.get("reported_v"), row.get("displayed_v")
        require(number(reported) and reported == telemetry,
                f"{key} gauge inconsistent with same-poll ADC and tested ratio")
        require(number(displayed) and displayed == label, f"{key} missing or inconsistent displayed voltage")
        errors.append(abs(reported - battery))
        screen_errors.append(abs(displayed - battery))
        raw_errors.append(abs(volts - battery))
        pts.append((battery, mid, pin))
    require(all(len({r[k] for r in rows}) > 1 for k in ("percent", "reported_v", "displayed_v")),
            "show voltage and percentage response across independent levels")
    require(max(max(errors), max(raw_errors)) <= TOLERANCE_V + 1e-12, "tested gauge exceeds 0.10 V error")
    require(max(screen_errors) <= TOLERANCE_V + 1e-12, "displayed voltage exceeds 0.10 V error")
    check_ux(doc, seen)
    candidate_error = worst(pts, report["candidate_ratio"])
    report.update(validation_checked=True, validation_count=len(pts), tested_ratio=ratio,
                  max_gauge_error_v=max(errors), max_display_error_v=max(screen_errors),
                  max_conversion_error_v=max(raw_errors), baseline_max_error_v=worst(pts, BASELINE),
                  candidate_max_error_v=candidate_error, candidate_within_0_10_v=candidate_error <= TOLERANCE_V + 1e-12,
                  **{"max_" + k: max(row[k] for row in rows)
                     for k in ("average_ma", "peak_ma", "sag_mv", "hotspot_c")})
    return report


def demo():
    """Fabricated values for software tests only, including all fixture limits."""
    doc = worksheet()
    doc.update(origin="synthetic", tested_ratio=BASELINE, ratio_review="Synthetic retained ratio",
               independent_run=True, setup=dict.fromkeys(SETUP, "Synthetic software example"),
               limits=dict(peak_ma=999, sag_mv=999, hotspot_c=99, low_test_vrms=0.1))
    for i, row in enumerate(doc["calibration"] + doc["validation"]):
        n = (1700, 1900, 2100)[i] if i < 3 else 1750 + i * 11
        pin = n / 4095 * 3.30
        row.update(origin="synthetic", record_id=f"synthetic-{i}", wifi_active=True, stable=True,
                   battery_dmm_v=pin * 2.47, midpoint_dmm_v=pin * 1.04,
                   raw32=[n + offset for offset in range(-2, 3) for _ in range(6)] + [n, n])
        if i >= 3:
            _, reported, displayed = gauge_values(row["raw32"], BASELINE)
            row.update(condition_verified=True, usb_present=row["source"] == "usb", inferred_supply=row["source"],
                       reported_v=reported, displayed_v=displayed, percent=i * 5, voltage_updates=20, percent_updates=20,
                       average_ma=100, peak_ma=180, sag_mv=20, hotspot_c=28, errors=dict.fromkeys(ERRORS, 0))
    doc["ux"].update(dict.fromkeys(UI, True), origin="synthetic", record_id="synthetic-ux",
                     battery_play_idle_s=660, battery_off_sleep_s=601, usb_off_idle_s=650)
    for row in doc["tones"]:
        row.update(origin="synthetic", record_id="synthetic-" + row["channel"], confirmed_low=True,
                   distinct_marker_verified=True, speaker_vrms=0.01)
    return doc


GUIDE = """# Private Phase 4 battery and speaker worksheet

Use Python 3.11+ from the checkout. This offline review does not operate
equipment, authorize bench work, change calibration or approve a panel.
Keep the blank worksheet and make a private copy per hardware configuration.
All numbers in synthetic.json, including limits, are invented for testing.

## Evidence and fit

Use measured only for actual measurements, synthetic throughout for models.
Fill the setup with dated run, instrument and revision references, including
the reviewed load, power, speaker ratings, isolation and measurement limits.
For measured data put one nonempty raw evidence bundle beside the worksheet.
Enter its simple local trace_file and lowercase SHA-256. Give each record its
own record_id locating a distinct acquisition within the bundle.

With Wi-Fi active, use at least three settled points spanning the intended
cell range. Record simultaneous battery and divider midpoint meter readings
in volts plus 32 raw GPIO17 counts from one actual poll at each point.
The existing single boot reading and five-second heartbeat alone cannot
provide this. A future instrumented build must preserve poll timing.

    python -B -m tools.audio_sync.panel_bench fit path/to/worksheet.json

The present multiplier 2.485 includes loading and ADC response. The fit
uses the middle 16 sorted readings times 3.30 / 4095 after averaging and
fits BAT+ versus that pin estimate through zero. The midpoint DMM reading
is a separate diagnostic. Review span, stability, probe loading, ADC bias
and residuals. A fit alone never warrants changing the multiplier.

## Independent validation

    python -B -m tools.audio_sync.panel_bench check path/to/worksheet.json

Declare the actual tested_ratio and ratio_review rationale. Leave the
baseline in place unless a separate decision and revalidation justify a
change. Set independent_run only for new observations excluded from the
fit. Keep all 16 prefilled combinations in order. Use active Wi-Fi traffic,
bright and dim displays, Off, clocked silence, intended playback load and
local mute. Verify each condition in the trace. Confirm physical USB presence
independently. Compare the firmware's usb or bat after a verified plug or
unplug event. A boot ? can be normal, but cannot verify the settled state.

For every row record the same poll's reported_v from three-decimal telemetry,
displayed_v from the actual two-decimal LVGL label, and the displayed
percentage. When dimmed, capture the label value directly in the UI trace.
Do not round telemetry to fill displayed_v. Both renderings use the original
binary32 conversion independently. Capture fresh gauge updates, including
unchanged values. The rate-limited percentage needs time to move. Span
different charge levels across the run. Record all error counts, including
missed nominal 1 Hz updates, over each complete interval. Inspect traces
for excursions between recorded points. The 0.10 V limit applies separately
to the tested raw conversion, reported_v and displayed_v against the meter.
The additional candidate comparison is hypothetical.

Enter measured average and peak panel supply draw in mA, maximum rail sag
in mV and hotspot temperature in Celsius. Supply reviewed numerical fixture
limits separately. For each low-level single-channel source verify its own
marker at the mono output, with a qualified differential measurement and
reviewed RMS voltage limit. Keep source and load records.

In ux record uninterrupted playback on confirmed battery through dimming
and beyond 600 idle seconds, consumed first wake touch, normal controls,
artwork and local mute. After Off, measure idle seconds to battery sleep,
BOOT wake and reconnect. Confirm USB stays awake beyond 600 idle seconds.
These elapsed times start at last user activity. Verify actual radio, gauge
and audio behavior throughout the traces.

Exit 2 blocks incomplete or failed checks. Exit 0 means a consistency
screen only. Synthetic data stays SYNTHETIC_ONLY. Measured data always
requires human review of raw traces, limits and setup. The checker cannot
establish provenance, electrical safety or physical acceptance.
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "fit", "check"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args(argv)
    path = args.path
    try:
        if args.action == "init":
            path.mkdir(mode=0o700)
            for name, value in (("README.md", GUIDE), ("worksheet.json", json.dumps(worksheet(), indent=2)),
                                ("synthetic.json", json.dumps(demo(), indent=2))):
                with (path / name).open("x", encoding="utf-8") as f:
                    f.write(value.rstrip() + "\n")
            report = dict(status="BLANK", physical_acceptance=False)
        else:
            doc = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
            report = fit(doc, path.parent, set()) if args.action == "fit" else check(doc, path.parent)
    except (ValueError, OSError, OverflowError) as exc:
        print(json.dumps(dict(status="BLOCKED", physical_acceptance=False, reason=str(exc))))
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
