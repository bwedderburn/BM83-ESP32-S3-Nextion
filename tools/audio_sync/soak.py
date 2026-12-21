"""Virtual scheduling traces for the two-clock reference model.

Run python -B -m tools.audio_sync.soak --output <empty-private-directory>.
No radio, device, real-time deadline or analog measurement is involved.
"""
import argparse
import csv
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from heapq import heappop, heappush
from math import ceil
from pathlib import Path
from random import Random

from .clock_sync import ClockSync
from .model import BLOCK_US, Main, Panel, Stream
from .simulate import Case, FAULT_US, capture, deliver, observe, record_edges, transmit

SECOND = 1_000_000
TARGET_US = 1000
FIELDS = ("second", "time_us", "error_us", "muted", "fault", "peak_abs_us", "muted_us")


@dataclass(frozen=True)
class Trial:
    case: Case
    # Hypothetical independent path offset and correction, applied only to
    # the comparison. Neither is leaked into the clock fit or scheduling.
    path_us: int = 0
    correction_us: int = 0
    uncertainty_us: int = 150
    control_cycle: bool = False


def distribution(values):
    """Nearest-rank percentiles. No observations never means zero error."""
    ordered = sorted(values)
    return {label: round(ordered[ceil(len(ordered) * p) - 1], 3) if ordered else None
            for label, p in (("p50", .5), ("p95", .95), ("p99", .99), ("worst", 1))}


def budget(peak, uncertainty):
    if peak is None:
        return None
    return {"error_plus_uncertainty_us": round(peak + uncertainty, 3),
            "margin_before_uncertainty_us": round(TARGET_US - peak, 3),
            "remaining_us": round(TARGET_US - peak - uncertainty, 3),
            "inside_target": peak + uncertainty <= TARGET_US}


class Controls:
    """Two synthetic absolute-state messages per 320 ms busy window.

    Borrow the corresponding confirmation delivery times, without consuming
    new random numbers or claiming any additional RF capacity. This exercises
    command ordering, duplicates and coexistence, not a measured control RTT.
    """
    def __init__(self):
        self.pending = []
        self.latencies = []
        self.sent = self.applied = self.superseded = 0

    def schedule(self, tick, events):
        if tick % 320_000 not in (0, BLOCK_US):
            return
        self.sent += 1
        for arrival, kind, sent, _ in events:
            if not kind and sent == tick:
                heappush(self.pending, (arrival, tick, self.sent + 1))
                return

    def dispatch(self, panel, now, cycle):
        while self.pending and self.pending[0][0] <= now:
            _, sent, seq = heappop(self.pending)
            self.latencies.append(now - sent)
            enabled = not (cycle and 5_000_000 <= sent < 5_600_000)
            muted = cycle and 3_000_000 <= sent < 3_600_000
            if panel.command(panel.stream.session, seq, enabled, muted):
                self.applied += 1
            else:
                self.superseded += 1
            prior = (panel.enabled, panel.muted)
            if panel.command(panel.stream.session, seq, not enabled, not muted):
                raise AssertionError("duplicate command accepted")
            if prior != (panel.enabled, panel.muted):
                raise AssertionError("duplicate changed desired state")


class _Presentation:
    """Record scheduled audio edges separately from advancing the radio model."""

    def __init__(self, trial, ratio, quantum):
        self.trial = trial
        self.ratio = ratio
        self.quantum = quantum
        self.end = trial.case.seconds * SECOND
        self.offset = trial.path_us - trial.correction_us
        self.times = [None] * trial.case.seconds
        self.signed = [None] * trial.case.seconds
        self.peak = [None] * trial.case.seconds
        self.transitions, self.errors = [], []
        self.fit_errors, self.rate_errors = [], []
        self.active = self.first_gain = False
        self.fade_complete = []
        self.worst = self.minimum = self.maximum = None

    def sample(self, panel, sync, local, truth, estimate, anchor):
        c = self.trial.case
        ratio, quantum, end = self.ratio, self.quantum, self.end
        locked = sync.locked(local)
        if locked:
            self.fit_errors.append(abs(estimate - truth))
            self.rate_errors.append(abs(sync.rate_ppm - c.ppm))
        r = panel.render(estimate, locked, quantum, sync.rate_ppm)
        if r and not (r.gain_start or r.gain_end):
            r = None
        first = truth + panel.lead_us * ratio
        last = truth + (panel.lead_us + (quantum - 1) * SECOND / c.rate) * ratio
        if first < end and (r is not None) != self.active:
            self.active = r is not None
            self.transitions.append((first, self.active))
            self.first_gain = False
        if r is not None:
            # Reuse packet identity / local anchor checks, then recover sign.
            record_edges([], r, panel, truth, ratio, anchor)
            if not self.first_gain and r.gain_end == 1:
                full = truth + (panel.lead_us + quantum * SECOND / c.rate) * ratio
                if full < end:
                    self.fade_complete.append(round(full, 3))
                self.first_gain = True
        # Use both affine endpoints, restricted to the presentation horizon.
        # An absent render still supplies a scheduled time, never a zero skew.
        for i, when in ((0, first), (quantum - 1, last)):
            if when >= end:
                break
            self._edge(r, i, when, anchor)

    def _edge(self, r, i, when, anchor):
        sec = int(when // SECOND)
        self.times[sec] = when
        if r is None:
            self.signed[sec] = None
            return
        main_time = anchor + (r.first + i * r.step) * SECOND / self.trial.case.rate
        error = when - main_time + self.offset
        self.signed[sec] = error
        absolute = abs(error)
        self.errors.append(absolute)
        if self.minimum is None or error < self.minimum:
            self.minimum = error
        if self.maximum is None or error > self.maximum:
            self.maximum = error
        if self.peak[sec] is None or absolute > self.peak[sec]:
            self.peak[sec] = absolute
        if self.worst is None or absolute > abs(self.worst):
            self.worst = error

    def _silence(self):
        silent = [0.0] * self.trial.case.seconds
        end = self.end
        # Intersect real-time mute intervals with bins. Start muted, including
        # initial lead, even if a bin's last sampled edge is already playing.
        intervals = []
        muted_since = 0
        for when, playing in self.transitions:
            if playing:
                intervals.append((muted_since, when))
            else:
                muted_since = when
        if not self.active:
            intervals.append((muted_since, end))
        for begin, stop in intervals:
            for idx in range(int(begin // SECOND), ceil(stop / SECOND)):
                silent[idx] += min(stop, (idx + 1) * SECOND) - max(begin, idx * SECOND)
        gaps = [stop - begin for begin, stop in intervals if begin > 0]
        return silent, gaps

    def _bins(self, silent, startup):
        trial = self.trial
        c = trial.case
        drift = []
        rows = []
        fault_end = FAULT_US + max(c.outage_ms, c.stall_ms, c.missing_ms) * 1000
        for sec, (stamp, error) in enumerate(zip(self.times, self.signed)):
            if stamp is None:
                raise AssertionError("empty time bin")
            # A trailing minute of continuously audible samples, not a trend
            # across a restart, a mute, or clock warm-up.
            if sec >= 60 and not any(silent[sec - 60:sec + 1]):
                drift.append(abs((error - self.signed[sec - 60]) * SECOND / (stamp - self.times[sec - 60])))
            state = "none"
            if startup is None or sec * SECOND < startup:
                state = "startup"
            elif silent[sec]:
                state = "interruption" if trial.control_cycle else "dropout"
            if sec * SECOND < fault_end and (sec + 1) * SECOND > FAULT_US and fault_end > FAULT_US:
                state = c.name
            rows.append((sec, round(stamp, 3), "" if error is None else round(error, 3),
                         int(error is None), state, "" if self.peak[sec] is None else round(self.peak[sec], 3),
                         round(silent[sec], 3)))
        return drift, rows

    def results(self, main, panel, sync, controls, played):
        trial = self.trial
        c, end = trial.case, self.end
        if played != max(0, main.seq - c.delay_ms // 10):
            raise AssertionError("delayed stereo did not progress")
        silent, gaps = self._silence()
        startup = self.transitions[0][0] if self.transitions else None
        drift, rows = self._bins(silent, startup)
        # Match the marker fixture: exclude the complete startup bin. A break
        # invalidates a single endpoint trend even when both endpoints played.
        markers = None
        if startup is not None and c.seconds > 2 and not any(silent[1:]):
            elapsed = self.times[-1] - self.times[1]
            markers = {"first_second": 1, "last_second": c.seconds - 1,
                       "span_us": round(elapsed, 3),
                       "first_error_us": round(self.signed[1], 3), "last_error_us": round(self.signed[-1], 3),
                       "endpoint_drift_ppm": round((self.signed[-1] - self.signed[1]) * SECOND / elapsed, 6)}
        summary = {
            "trial": asdict(trial), "seconds": c.seconds, "edges": len(self.errors),
            "absolute_error_us": distribution(self.errors), "signed_worst_us": round(self.worst, 3) if self.errors else None,
            "signed_range_us": [round(self.minimum, 3), round(self.maximum, 3)] if self.errors else None,
            "continuous_markers": markers,
            "budget": budget(abs(self.worst) if self.errors else None, trial.uncertainty_us),
            "abs_clock_error_us": distribution(self.fit_errors), "abs_fit_rate_error_ppm": distribution(self.rate_errors),
            "abs_drift_over_60s_ppm": distribution(drift), "continuous_60s_windows": len(drift),
            "startup_us": round(startup, 3) if startup is not None else None,
            "post_start_interruptions": len(gaps), "interruption_duration_us": distribution(gaps),
            "post_start_muted_us": round(sum(gaps), 3),
            "audible_us": round(end - sum(silent), 3),
            "presentation_transitions_us": [(round(t, 3), "playing" if x else "muted") for t, x in self.transitions],
            "full_gain_us": self.fade_complete, "main_frames": played * main.stream.block,
            "main_stats": dict(main.stats), "panel_stats": dict(panel.stats),
            "clock_accepted": sync.accepted, "clock_rejected": sync.rejected,
            "controls": {"scheduled": controls.sent, "applied": controls.applied,
                         "superseded": controls.superseded, "missing_or_pending": controls.sent - len(controls.latencies),
                         "dispatch_age_us": distribution(controls.latencies)},
        }
        return summary, rows


def trace(trial):
    c = trial.case
    if c.seconds < 1 or trial.uncertainty_us < 0:
        raise ValueError("positive duration and nonnegative uncertainty required")
    rng = Random(c.seed)
    stream = Stream(1, c.rate, c.delay_ms)
    main = Main(stream, pipeline_blocks=2)
    panel = Panel(stream, "unit")
    panel.command(stream.session, 1, True, False)
    controls = Controls()
    sync = ClockSync()
    ratio = 1 + c.ppm / SECOND
    end = c.seconds * SECOND
    quantum = c.rate // 200
    presentation = _Presentation(trial, ratio, quantum)
    events = []
    next_probe = tick = played = local_frames = 0
    anchor = None

    while True:
        local = round(local_frames * SECOND / c.rate)
        truth = round(local * ratio)
        if truth >= end:
            break
        # Preserve the Phase 2 order and seed for exact cross-checks.
        while next_probe + 40_000 <= truth:
            observe(sync, next_probe, ratio, rng, c)
            next_probe += 100_000
        while tick <= truth:
            if tick:
                actual = capture(main, tick, played)
                if actual is not None:
                    if anchor is None:
                        anchor = actual
                    played += 1
            transmit(main, tick, events, rng, c)
            if c.workload:
                controls.schedule(tick, events)
            tick += BLOCK_US
        estimate = sync.main_us(local)
        deliver(events, truth, estimate, panel)
        controls.dispatch(panel, truth, trial.control_cycle)
        presentation.sample(panel, sync, local, truth, estimate, anchor)
        local_frames += quantum

    return presentation.results(main, panel, sync, controls, played)


def scenarios(seconds=1802):
    for rate, ppm in ((44100, -100), (48000, 100)):
        yield Trial(Case("normal", rate, ppm, seconds=seconds))
        yield Trial(Case("busy", rate, ppm, seconds=seconds, workload=True, prioritized_feedback=True))
    for rate, ppm in ((44100, -100), (48000, 100)):
        yield Trial(Case("unprioritized", rate, ppm, workload=True))
        yield Trial(Case("controls", rate, ppm, workload=True, prioritized_feedback=True), control_cycle=True)
        yield Trial(Case("asymmetry", rate, ppm, asymmetry_us=2400))
        yield Trial(Case("excess-drift", rate, 850))
        yield Trial(Case("worker-stall", rate, ppm, stall_ms=5000))
        yield Trial(Case("radio-loss", rate, ppm, outage_ms=5000))
        yield Trial(Case("audio-loss", rate, ppm, missing_ms=150))
        yield Trial(Case("uncorrected", rate, ppm), path_us=1600)
        yield Trial(Case("corrected", rate, ppm), path_us=1600, correction_us=1500)
        yield Trial(Case("wrong-sign", rate, ppm), path_us=1600, correction_us=-1500)


def _write(job):
    output, trial = job
    summary, rows = trace(trial)
    name = f"{trial.case.name}-{trial.case.rate}.csv"
    with (output / name).open("x", encoding="ascii", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(FIELDS)
        writer.writerows(rows)
    return dict(summary, csv=name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=1802, help="normal and busy seconds, other trials run for 30 s")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    if not 5 <= args.seconds <= 1802 or not 1 <= args.workers <= 4:
        parser.error("use 5..1802 seconds and 1..4 workers")
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        parser.error("use a new or empty output directory")
    jobs = [(root, trial) for trial in scenarios(args.seconds)]
    if args.workers == 1:
        results = list(map(_write, jobs))
    else:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            results = list(pool.map(_write, jobs))
    report = {"scope": "Virtual scheduler only. No hardware, network or physical-clock measurements.",
              "timing": "Signed panel minus main, latest sampled quantum edge each second. Empty error means muted.",
              "budget": "Maximum absolute scheduled error plus a hypothetical 150 us uncertainty allowance.",
              "controls": "Busy snapshots share modeled confirmation timing. No extra RF airtime or processor cost.",
              "target_us": TARGET_US, "results": results}
    with (root / "summary.json").open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2, allow_nan=False)
        f.write("\n")


if __name__ == "__main__":
    main()
