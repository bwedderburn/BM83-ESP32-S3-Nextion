"""Offline two-microphone check for PC audio. No recording or playback.

Use the same two channels on one stereo sample clock throughout. First
co-locate the microphones at equal distance from one sound source. Then
put left close to the main speaker and right equally close to the panel.
Keep gain, polarity, signal processing and channel order fixed. The clock
label is an operator declaration. Reverberation, bleed, placement and
unobserved intervals between chirps require independent review.
"""
import argparse
import json
import math
from pathlib import Path
from statistics import median
import sys
import wave

from .. import markers
from ..bypass_evidence import require, text


def measure(path, origin, clock, count, first_s, radius_s):
    """Signed differences are right (panel microphone) minus left (main)."""
    import numpy as np

    require(origin in ("measured", "synthetic") and text(clock), "identify origin and common recording clock")
    require(type(count) is int and 3 <= count <= markers.MAX_COUNT, "need at least three expected chirps")
    require(markers.finite(first_s) and markers.finite(radius_s) and .01 <= radius_s <= .42
            and radius_s <= first_s <= 3600, "invalid first chirp window")
    differences = []
    with path.open("rb") as file, wave.open(file, "rb") as wav:
        rate, width = wav.getframerate(), wav.getsampwidth()
        require(rate in (*markers.RATES, 96000) and width in (2, 3, 4)
                and wav.getnchannels() == 2 and wav.getcomptype() == "NONE",
                "need one stereo 16/24/32-bit integer PCM WAV at 44.1, 48 or 96 kHz")
        radius = round(radius_s * rate)
        start = round(first_s * rate) - radius
        window = 2 * radius + len(markers.marker(rate, 0))
        require(start + (count - 1) * rate + window <= wav.getnframes(), "short recording")

        def read(n):
            data = wav.readframes(n)
            require(len(data) == 2 * width * n, "truncated recording")
            return markers.pcm(data, width, 2)

        # Check even the parts outside the search windows, in bounded memory.
        distinct = False
        while wav.tell() < wav.getnframes():
            block = read(min(rate, wav.getnframes() - wav.tell()))
            require(np.max(np.abs(block)) < .9999, "clipped recording")
            distinct |= not np.array_equal(block[0], block[1])
        require(distinct, "identical channels, verify independent microphone paths")
        for i in range(count):
            wav.setpos(start + i * rate)
            main_mic, panel_mic = markers.locate(read(window), rate, i)
            for role, hit in (("main mic", main_mic), ("panel mic", panel_mic)):
                require(hit["error"] is None, f"chirp {i} {role} {hit['error']}")
            differences.append(panel_mic["sample"] - main_mic["sample"])
    return dict(origin=origin, clock=clock, capture_sha256=markers.digest(path), rate_hz=rate,
                count=count, first_s=first_s, radius_s=radius_s, lag_samples=differences,
                physical_acceptance=False)


def calibration(capture, uncertainty_us):
    """Bound the chain difference using the simultaneous co-located trial."""
    require(markers.finite(uncertainty_us) and uncertainty_us > 0, "need positive combined uncertainty")
    rate, samples = capture["rate_hz"], capture["lag_samples"]
    require(type(rate) is int and rate in (*markers.RATES, 96000)
            and type(capture["count"]) is int and isinstance(samples, list)
            and 3 <= len(samples) == capture["count"] <= markers.MAX_COUNT
            and all(type(x) is int and abs(x) < rate for x in samples), "invalid calibration picks")
    offset = median(samples)
    # Charge one frame for two half-frame picks, plus observed variation.
    spread = max(abs(x - offset) for x in samples) * 1e6 / rate
    return dict(capture, kind="acoustic_calibration", supplied_uncertainty_us=uncertainty_us,
                panel_minus_main_chain_us=offset * 1e6 / rate, max_residual_us=spread,
                calibration_bound_us=uncertainty_us + spread + 1e6 / rate)


def suggestion(stats, delay_ms, trim_ms):
    require(type(delay_ms) is int and 40 <= delay_ms <= 250 and delay_ms % 10 == 0
            and type(trim_ms) is int and 0 <= trim_ms <= 9, "need 40..250 ms in tens, trim 0..9 ms")
    current = delay_ms + trim_ms
    desired = current - stats["median_us"] / 1000
    uncertain = abs(stats["median_us"]) <= stats["uncertainty_us"]
    nearest = current if uncertain else math.floor(desired + .5)
    total = min(259, max(40, nearest))
    shift = 1000 * (total - current)
    projected = max(abs(stats[k] + shift) for k in ("min_us", "max_us")) + stats["uncertainty_us"]
    return dict(current_total_ms=current, ideal_total_ms=desired, delay_ms=total // 10 * 10, trim_ms=total % 10,
                clamped=nearest != total, uncertainty_includes_zero=uncertain,
                projected_worst_plus_bound_us=projected, remeasure_required=True)


def analyze(capture, cal, delay_ms, trim_ms):
    require(isinstance(cal, dict) and cal.get("kind") == "acoustic_calibration"
            and cal.get("physical_acceptance") is False, "need an acoustic calibration report")
    require(all(cal.get(k) == capture[k] for k in ("origin", "clock", "rate_hz")),
            "origin, recording clock or sample rate changed")
    digest = cal.get("capture_sha256")
    require(isinstance(digest, str) and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest)
            and digest != capture["capture_sha256"], "need a separate calibration capture")
    require(calibration(cal, cal["supplied_uncertainty_us"]) == cal, "inconsistent calibration")
    scale = 1e6 / capture["rate_hz"]
    offset = cal["panel_minus_main_chain_us"]
    series = [(i, frames * scale - offset) for i, frames in enumerate(capture["lag_samples"])]
    stats = markers.distribution(series, cal["calibration_bound_us"] + scale)
    return dict(capture, kind="acoustic_lag", calibration_sha256=digest, panel_minus_main_chain_us=offset,
                positive_means="panel sound arrived later", panel_minus_main=stats,
                suggestion=suggestion(stats, delay_ms, trim_ms))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("source", "calibrate", "analyze"):
        cmd = sub.add_parser(action)
        cmd.add_argument("--count", type=int, default=31, help="Expected distinct one-second chirps, default 31")
        if action == "source":
            cmd.add_argument("out", type=Path)
            cmd.add_argument("--rate", type=int, choices=markers.RATES, default=48000)
            continue
        cmd.add_argument("wav", type=Path, help="One stereo WAV, left main mic, right panel mic")
        cmd.add_argument("out", type=Path)
        cmd.add_argument("--origin", choices=("measured", "synthetic"), required=True)
        cmd.add_argument("--clock", required=True, help="Shared recorder and input-pair identifier")
        cmd.add_argument("--first-s", type=float, default=.4, help="First search window center in seconds")
        cmd.add_argument("--radius-s", type=float, default=.38, help="Search half-width in seconds")
        if action == "calibrate":
            cmd.add_argument("--uncertainty-us", type=float, required=True,
                             help="Positive combined bound for both mic paths and placement, excluding quantization")
        else:
            cmd.add_argument("--calibration", type=Path, required=True)
            cmd.add_argument("--delay-ms", type=int, required=True, help="Current panel buffer in 10 ms steps")
            cmd.add_argument("--trim-ms", type=int, required=True, help="Current sender trim in 1 ms steps")
    args = parser.parse_args(argv)
    try:
        require(3 <= args.count <= markers.MAX_COUNT, "invalid chirp count")
        if args.action == "source":
            print(json.dumps(markers.source(args.out, args.rate, args.count)))
            return 0
        capture = measure(args.wav, args.origin, args.clock, args.count, args.first_s, args.radius_s)
        if args.action == "calibrate":
            report = calibration(capture, args.uncertainty_us)
        else:
            report = analyze(capture, markers.read(args.calibration), args.delay_ms, args.trim_ms)
        encoded = json.dumps(report, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf-8") as out:
            out.write(encoded + "\n")
        print(json.dumps({k: v for k, v in report.items() if k != "lag_samples"}))
    except (OSError, ValueError, OverflowError, TypeError, KeyError, ImportError, EOFError, wave.Error) as exc:
        print("BLOCKED", exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
