"""Offline PCM marker generator and common-clock lag measurement. No audio device access."""
import argparse
from array import array
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
from random import Random
from statistics import mean, median
import sys
import wave

from .bypass_evidence import require, text, unique_keys

RATES = (44100, 48000)
DACS = ("dac1", "dac2")
ROLES = (*DACS, "panel", "reference")
MAX_COUNT = 3601
MIN_CORRELATION = .70  # adjacent stale-code challenge reached |0.613| before polarity checks
PEAK = 1024  # PCM16, about -30 dBFS


def finite(x):
    return type(x) in (int, float) and math.isfinite(x)


@lru_cache(maxsize=4)
def chips(rate):
    """Five-ms chirps, two sweep bands, two directions. Keep time in seconds."""
    # 10 ms = integral frames at all supported rates. Use two chips per cell.
    bank = []
    for kind in range(16):
        cell = array("h")
        for i in range(rate // 100):
            half = int(200*i/rate)
            mode = (kind >> (half*2)) & 3
            t = i / rate - half * .005
            lo, hi = ((1300, 8200) if mode < 2 else (3100, 9400))
            start, end = (hi, lo) if mode & 1 else (lo, hi)
            phase = math.tau * (start*t + (end-start)*t*t/.01)
            cell.append(round(PEAK * math.sin(math.pi*t/.005)**2 * math.sin(phase)))
        bank.append(cell)
    return bank


def marker(rate, index):
    """A separate deterministic signed code per second. Identical L and R."""
    rng = Random(index + 8321)
    samples = array("h")
    bank = chips(rate)
    for _ in range(8):
        code = rng.randrange(32)
        pulse = bank[code % 16]
        samples.extend(pulse if code < 16 else array("h", (-v for v in pulse)))
    return samples


def source(path, rate, count):
    require(rate in RATES and type(count) is int and 1 <= count <= MAX_COUNT, "invalid rate or marker count")
    lead = rate // 4
    with path.open("xb") as f, wave.open(f, "wb") as wav:
        wav.setparams((2, 2, rate, count * rate, "NONE", ""))
        for i in range(count):
            pulse = marker(rate, i)
            stereo = array("h", [0]) * (len(pulse)*2)
            stereo[::2] = stereo[1::2] = pulse
            if sys.byteorder != "little":
                stereo.byteswap()
            wav.writeframesraw(bytes(lead*4) + stereo.tobytes() + bytes((rate-lead-len(pulse))*4))
    return {"rate": rate, "markers": count, "first_s": .25, "peak_counts": PEAK,
            "sha256": digest(path), "origin": "generated", "physical_acceptance": False}


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def settings(names):
    """Blank configuration. No instrument properties are guessed."""
    return {"origin": None, "run_id": None, "route": None, "operating_hz": None,
            "common_clock_reference": None, "chain_calibration_reference": None,
            "first_s": .25, "radius_s": .22, "count": 1801,
            "channels": [{"name": name, "chain_delay_us": None, "uncertainty_us": None}
                         for name in names]}


def validate(cfg):
    require(isinstance(cfg, dict) and cfg.get("origin") in ("synthetic", "measured"), "missing origin")
    require(all(text(cfg.get(k)) for k in ("run_id", "common_clock_reference", "chain_calibration_reference")),
            "need run, common clock and independent calibration references")
    require(cfg.get("operating_hz") in RATES and cfg.get("route") in ("direct", "delayed", "calibration"),
            "check operating rate and selected path")
    count = cfg.get("count")
    require(type(count) is int and 1 <= count <= MAX_COUNT, "invalid marker count")
    first, radius = cfg.get("first_s"), cfg.get("radius_s")
    require(finite(first) and finite(radius) and .01 <= radius <= .42 and radius <= first <= 3600,
            "invalid first time or search radius")
    channels = cfg.get("channels")
    require(isinstance(channels, list) and 2 <= len(channels) <= 4, "need two to four channels")
    by_name = {}
    for ch in channels:
        require(isinstance(ch, dict) and ch.get("name") in ROLES and ch["name"] not in by_name,
                "invalid or repeated role")
        delay, bound = ch.get("chain_delay_us"), ch.get("uncertainty_us")
        require(finite(delay) and abs(delay) <= 1e6 and finite(bound) and 0 < bound <= 1e6,
                "supply instrument-only delay and positive uncertainty per channel")
        by_name[ch["name"]] = ch
    require(any(d in by_name for d in DACS) and ("panel" in by_name or "reference" in by_name),
            "need DAC and panel or digital reference")
    return by_name


def pcm(data, width, channels):
    import numpy as np

    if width == 3:
        raw = np.frombuffer(data, dtype="u1").reshape(-1, 3).astype("i4")
        words = ((raw[:, 0] | raw[:, 1] << 8 | raw[:, 2] << 16) ^ 0x800000) - 0x800000
    else:
        words = np.frombuffer(data, dtype="<i" + str(width))
    return words.reshape(-1, channels).T.astype("f8") / (1 << (8*width-1))


def locate(x, rate, index):
    """Zero-mean normalized linear correlation. Return sample positions, never file times."""
    import numpy as np

    ref = np.asarray(marker(rate, index), dtype=float)
    ref -= ref.mean()
    n = len(ref)
    # Pad for linear correlation. Only full-template offsets are eligible.
    size = 1 << (x.shape[1] + n - 2).bit_length()
    spectrum = np.fft.rfft(x, size) * np.fft.rfft(ref[::-1], size)
    corr = np.fft.irfft(spectrum, size)[:, n-1:x.shape[1]]

    def sliding(a):
        prefix = np.cumsum(np.pad(a, ((0, 0), (1, 0))), axis=1)
        return prefix[:, n:] - prefix[:, :-n]

    energy = np.maximum(sliding(x*x) - sliding(x)**2/n, 0)
    score = corr / np.sqrt(np.maximum(1.e-20, energy) * (ref @ ref))
    score[energy < n * .00015**2] = 0
    result = []
    guard = round(rate * .0004)
    for row, signal in zip(score, x):
        mag = np.abs(row)
        idx = int(np.argmax(mag))
        peak = float(row[idx])
        mag[max(0, idx-guard):idx+guard+1] = 0
        rival = float(np.max(mag))
        reason = None
        if np.max(np.abs(signal)) >= .9999:
            reason = "clip"
        elif abs(peak) < MIN_CORRELATION:
            reason = "missing_or_weak"
        elif peak < 0:
            reason = "polarity"
        elif rival >= .75 * peak:
            reason = "ambiguous"
        elif idx <= guard or idx >= len(row) - 1 - guard:
            reason = "edge"
        result.append(dict(sample=None if reason else idx, error=reason,
                           score=round(peak, 6), rival=round(rival, 6)))
    return result


def distribution(series, bound):
    """Signed median, absolute p95 by nearest rank, extremum and drift. Times in seconds."""
    if not series:
        return None
    ts, values = zip(*series)
    absolute = sorted(map(abs, values))
    x0, y0 = mean(ts), mean(values)
    denom = sum((x - x0)**2 for x in ts)
    slope = sum((x - x0)*(y - y0) for x, y in series) / denom if denom else None
    worst = absolute[-1]
    return {"count": len(values), "span_s": ts[-1]-ts[0], "median_us": median(values),
            "p95_abs_us": absolute[math.ceil(.95*len(values))-1], "worst_abs_us": worst,
            "min_us": min(values), "max_us": max(values), "uncertainty_us": bound,
            "worst_plus_bound_us": worst + bound, "slope_ppm": slope, "end_change_us": values[-1]-values[0]}


def summarize(rows, rate, roles, later, earlier):
    # Positive means the first named channel arrived later. Bound covers
    # half a capture frame per pick plus the two independent error budgets.
    bound = 1.e6/rate + sum(roles[r]["uncertainty_us"] for r in (later, earlier))
    correction = roles[later]["chain_delay_us"] - roles[earlier]["chain_delay_us"]
    picks = []
    missing = []
    for i, row in enumerate(rows):
        a, b = row[later]["sample"], row[earlier]["sample"]
        if a is None or b is None:
            missing.append(i)
        else:
            picks.append((i, (a-b)*1.e6/rate - correction))
    stats = distribution(picks, bound)
    return dict(instrument_difference_us=correction, missing_ids=missing, corrected=stats,
                missing_groups=sum(i == 0 or m != missing[i-1]+1 for i, m in enumerate(missing)),
                within_1ms=bool(later == "panel" and not missing and stats and
                                stats["worst_plus_bound_us"] <= 1000) if later == "panel" else None)


def analyze(path, cfg):
    roles = validate(cfg)
    nchan = len(roles)
    rows = []
    with path.open("rb") as src, wave.open(src, "rb") as wav:
        rate, width = wav.getframerate(), wav.getsampwidth()
        require(rate in (*RATES, 96000) and width in (2, 3, 4) and wav.getnchannels() == nchan
                and wav.getcomptype() == "NONE", "need matching 16/24/32-bit integer PCM WAV on one clock")
        radius = round(cfg["radius_s"]*rate)
        start = round(cfg["first_s"]*rate) - radius
        window = 2*radius + len(marker(rate, 0))
        for i in range(cfg["count"]):
            offset = start + i*rate
            if offset + window <= wav.getnframes():
                wav.setpos(offset)
                data = wav.readframes(window)
                require(len(data) == window * width * nchan, "truncated frame data")
                hits = locate(pcm(data, width, nchan), rate, i)
            else:
                hits = [dict(sample=None, error="short_recording") for _ in roles]
            for hit in hits:
                if hit["sample"] is not None:
                    hit["sample"] += offset
            rows.append(dict(zip(roles, hits)))

    pairs = {}
    for name in DACS:
        if name not in roles:
            continue
        if "panel" in roles:
            pairs["panel_minus_" + name] = summarize(rows, rate, roles, "panel", name)
        if "reference" in roles:
            pairs[name + "_minus_reference"] = summarize(rows, rate, roles, name, "reference")
    return {"physical_acceptance": False, "config": cfg, "sha256": digest(path), "capture_hz": rate,
            "pairs": pairs, "events": rows}


def read_pick(cap, role, index):
    hit = cap["events"][index][role]
    sample = hit["sample"]
    if sample is None:
        return None
    rate = cap["capture_hz"]
    first = cap["config"]["first_s"]
    radius = round(cap["config"]["radius_s"]*rate)
    require(type(sample) is int and abs(sample - round(first*rate) - index*rate) < radius
            and hit["error"] is None and finite(hit["score"]) and MIN_CORRELATION <= hit["score"] <= 1.000001
            and finite(hit["rival"]) and 0 <= hit["rival"] < .75*hit["score"],
            "invalid or ambiguous marker pick")
    return sample


def added(direct, delayed):
    """Pair direct and delayed captures by code ID and by the same digital reference."""
    a, b = direct["config"], delayed["config"]
    ra, rb = validate(a), validate(b)
    require(a["route"] == "direct" and b["route"] == "delayed" and a["origin"] == b["origin"]
            and a["run_id"] != b["run_id"] and direct["sha256"] != delayed["sha256"]
            and a["common_clock_reference"] == b["common_clock_reference"]
            and a["count"] == b["count"] and a["operating_hz"] == b["operating_hz"]
            and "reference" in ra and "reference" in rb and set(ra) & set(DACS) == set(rb) & set(DACS),
            "need distinct matched acquisitions, same origin, markers, DACs, clock and reference")
    result = {}
    for name in DACS:
        if name not in ra:
            continue
        for target in ([name, "panel"] if "panel" in rb else [name]):
            series, missing = [], []
            bound = 0
            captures = ((direct, ra, name), (delayed, rb, target))
            for cap, roles, role in captures:
                require(len(cap["events"]) == a["count"] and cap["capture_hz"] in (*RATES, 96000),
                        "invalid capture header")
                bound += 1.e6/cap["capture_hz"] + roles[role]["uncertainty_us"] + roles["reference"]["uncertainty_us"]
            for i in range(a["count"]):
                offsets = []
                for cap, roles, role in captures:
                    x, y = read_pick(cap, role, i), read_pick(cap, "reference", i)
                    if x is not None and y is not None:
                        offsets.append((x-y)*1.e6/cap["capture_hz"] - roles[role]["chain_delay_us"]
                                       + roles["reference"]["chain_delay_us"])
                if len(offsets) == 2:
                    series.append((i, offsets[1]-offsets[0]))
                else:
                    missing.append(i)
            stats = distribution(series, bound)
            label = name if name == target else "panel_vs_direct_" + name
            result[label] = dict(missing_ids=missing, corrected=stats, within_delay_band=bool(
                stats and not missing and stats["min_us"]-bound >= 100000 and stats["max_us"]+bound <= 160000))
    return {"origin": a["origin"], "direct_sha256": direct["sha256"], "delayed_sha256": delayed["sha256"],
            "physical_acceptance": False, "added": result}


def calibration(capture):
    """Instrument-only split signal. The first input defines the zero point."""
    cfg = capture["config"]
    channels = list(validate(cfg))
    rate = capture["capture_hz"]
    require(cfg["route"] == "calibration" and 3 <= cfg["count"] == len(capture["events"])
            and rate in (*RATES, 96000), "need at least three independent split markers")
    require(all(c["chain_delay_us"] == 0 for c in cfg["channels"]), "use uncorrected split captures")
    estimates = {}
    for ch in channels:
        series = []
        for i in range(cfg["count"]):
            pick = read_pick(capture, ch, i)
            ref = read_pick(capture, channels[0], i)
            require(pick is not None and ref is not None, "incomplete calibration")
            series.append((pick-ref)*1.e6/rate)
        center = median(series)
        estimates[ch] = {"relative_us": center, "max_residual_us": max(abs(x-center) for x in series)}
    return {"origin": cfg["origin"], "calibration_sha256": capture["sha256"], "capture_hz": rate,
            "zero": channels[0], "estimates": estimates, "physical_acceptance": False}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    make = sub.add_parser("source")
    make.add_argument("out", type=Path)
    make.add_argument("--rate", type=int, choices=RATES, required=True)
    make.add_argument("--count", type=int, default=1801)
    blank = sub.add_parser("config")
    blank.add_argument("out", type=Path)
    blank.add_argument("roles", nargs="+", choices=ROLES)
    scan = sub.add_parser("analyze")
    scan.add_argument("wav", type=Path)
    scan.add_argument("config", type=Path)
    scan.add_argument("out", type=Path)
    cal = sub.add_parser("calibration")
    cal.add_argument("split", type=Path)
    cal.add_argument("out", type=Path)
    compare = sub.add_parser("added")
    compare.add_argument("direct", type=Path)
    compare.add_argument("delayed", type=Path)
    compare.add_argument("out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "source":
            print(json.dumps(source(args.out, args.rate, args.count)))
            return 0
        if args.action == "config":
            result = settings(args.roles)
        elif args.action == "analyze":
            result = analyze(args.wav, read(args.config))
        elif args.action == "calibration":
            result = calibration(read(args.split))
        else:
            result = added(read(args.direct), read(args.delayed))
        with args.out.open("x", encoding="utf-8") as dst:
            json.dump(result, dst, allow_nan=False, indent=2)
            dst.write("\n")
    except (OSError, ValueError, OverflowError, TypeError, ImportError, KeyError, IndexError, wave.Error, EOFError) as exc:
        print("BLOCKED", exc, file=sys.stderr)
        return 2
    print("Wrote offline results. Inspect missing markers, limits and evidence separately.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
