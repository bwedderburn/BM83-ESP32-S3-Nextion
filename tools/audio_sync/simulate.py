"""Run reproducible, virtual-time scenarios. No clocks or sockets are opened."""
import argparse
from dataclasses import asdict, dataclass
from heapq import heappop, heappush
import json
from math import ceil
from random import Random
from struct import pack, unpack_from

from .clock_sync import ClockSync
from .model import BLOCK_US, HEADER, LEASE_US, Main, Panel, Stream


@dataclass(frozen=True)
class Case:
    name: str
    rate: int = 48000
    ppm: int = 100
    delay_ms: int = 120
    seconds: int = 30
    # Positive shifts the forward clock-probe path only. Audio is independent.
    asymmetry_us: int = 0
    outage_ms: int = 0
    missing_ms: int = 0
    stall_ms: int = 0
    workload: bool = False
    prioritized_feedback: bool = False
    feedback_penalty_us: int = 25_000
    seed: int = 83


def percentile(xs, p):
    return round(sorted(xs)[ceil(p * len(xs)) - 1], 3) if xs else None


FAULT_US = 3_000_000


def observe(clock, probe, ratio, rng, case):
    if FAULT_US <= probe < FAULT_US + 1000 * case.outage_ms:
        return
    i = probe // 100_000
    fwd = rng.randint(500, 940) + case.asymmetry_us
    rev = rng.randint(500, 940)
    if i % 101 == 80:
        fwd += 18_000
    spike = 2500 if i % 137 == 56 else 0
    clock.observe(round(probe / ratio), probe + fwd + spike,
                  probe + fwd + 120 + spike, round((probe + fwd + 120 + rev) / ratio))


def transmit(unit, tick, events, rng, case):
    """The sender may stop consuming, or the link may lose data after dequeue."""
    if FAULT_US <= tick < FAULT_US + 1000 * case.stall_ms:
        return
    packet = unit.send(tick)
    if FAULT_US <= tick < FAULT_US + 1000 * case.outage_ms:
        return
    jitter = rng.randint(2_000, 8_000)
    # Synthetic radio contention, not a measured ESP execution trace.
    if case.workload and not case.prioritized_feedback and tick % 320_000 in (0, 10_000):
        jitter += case.feedback_penalty_us
    heappush(events, (tick + jitter, 0, tick, b""))
    if packet and not FAULT_US <= tick < FAULT_US + case.missing_ms * 1000:
        delay = rng.randint(2_000, 18_000)
        if case.workload and tick % 230_000 == 0:
            delay += 34_000
        heappush(events, (tick + delay, 1, tick, packet))
        if unit.seq % 47 == 0:
            heappush(events, (tick + delay + 1000, 1, tick, packet))


def capture(unit, tick, played):
    stream, seq = unit.stream, unit.seq
    left_right = pack("<II", seq, 0xffffffff - seq) * stream.block
    mono = pack("<H", seq & 65535) * stream.block
    out = unit.capture(left_right, mono)
    if seq < stream.delay_ms // 10:
        if out is not None:
            raise AssertionError("local output started early")
    else:
        expected = pack("<II", played, 0xffffffff - played) * stream.block
        if out != expected:
            raise AssertionError("delayed stereo changed")
        # tick is block COMPLETION, including modeled DMA time.
        observed_start = tick - BLOCK_US
        if observed_start != stream.due(played):
            raise AssertionError("wrong local presentation time")
        return observed_start
    return None


def deliver(events, truth, estimate, panel):
    while events and events[0][0] <= truth:
        _, kind, sent, data = heappop(events)
        if not kind:
            panel.renew("unit", 1, sent, estimate, True)
        else:
            panel.receive("unit", data, estimate)


def record_edges(errors, render, panel, truth, ratio, anchor):
    stream = panel.stream
    for offset, block in enumerate(render.blocks):
        if unpack_from("<H", block)[0] != (offset + render.base // stream.block) & 65535:
            raise AssertionError("wrong packet selected")
    if anchor is None:
        raise AssertionError("no local reference")
    # Compare both ends of each affine resampling quantum with truth.
    for edge in (0, render.count - 1):
        source_us = (render.first + edge * render.step) * 1_000_000 / stream.rate
        actual_us = truth + (panel.lead_us + edge * 1_000_000 / stream.rate) * ratio
        errors.append(abs(actual_us - (source_us + anchor)))
    return actual_us


def run(case):
    """Check frame identities against independent true time, including during recovery."""
    rng = Random(case.seed)
    stream = Stream(1, case.rate, case.delay_ms)
    unit = Main(stream, pipeline_blocks=2)
    panel = Panel(stream, "unit")
    panel.command(1, 1, True, False)
    clock = ClockSync()
    ratio = 1 + case.ppm * 1e-6  # True main us per panel us. Hidden from estimator.
    events = []
    recovery_at = FAULT_US + 1000 * max(case.outage_ms, case.stall_ms, case.missing_ms)
    played = next_probe = tick = local_frames = 0
    active = False
    errors, estimates = [], []
    n = case.rate // 200  # At most 5 ms submitted per render.
    coverage, max_overlap, last_exit, resumed = 0, 0, -1, None
    local_anchor = full_gain = None
    transitions = []
    end = case.seconds * 1_000_000

    # Separate capture time, packet availability, and actual DMA clocks. Each
    # render runs after only the events whose arrival precedes that callback.
    while True:
        local = round(local_frames * 1_000_000 / case.rate)
        truth = round(local * ratio)
        if truth >= end:
            break
        while next_probe + 40_000 <= truth:
            observe(clock, next_probe, ratio, rng, case)
            next_probe += 100_000
        while tick <= truth:
            if tick:
                observed = capture(unit, tick, played)
                if observed is not None:
                    if local_anchor is None:
                        local_anchor = observed
                    played += 1
            transmit(unit, tick, events, rng, case)
            tick += BLOCK_US
        estimate = clock.main_us(local)
        deliver(events, truth, estimate, panel)
        fitted = clock.locked(local)
        if fitted:
            estimates.append(abs(estimate - truth))
        render = panel.render(estimate, fitted, n, clock.rate_ppm)
        if render and not (render.gain_start or render.gain_end):
            render = None
        if (render is not None) != active:
            active = render is not None
            transitions.append((truth, "start" if active else "mute"))
            if active and truth >= recovery_at and last_exit >= 0 and resumed is None:
                resumed = truth - recovery_at
            if not active:
                last_exit = truth
        if render is not None:
            coverage += n
            if resumed is not None and render.gain_end == 1 and full_gain is None:
                full_gain = round(truth + (panel.lead_us + n * 1_000_000 / case.rate) * ratio
                                  - recovery_at)
            actual_us = record_edges(errors, render, panel, truth, ratio, local_anchor)
            # Include pre-submitted DMA output still playing when the fault begins.
            if (case.outage_ms or case.stall_ms) and truth < recovery_at:
                max_overlap = max(max_overlap, actual_us - FAULT_US)
        local_frames += n

    if played != max(0, unit.seq - case.delay_ms // 10):
        raise AssertionError("local progress stalled")
    return {
        "case": asdict(case), "local_frames": played * stream.block,
        "source_frames": unit.seq * stream.block, "panel_frames": coverage,
        "packet_bytes": HEADER.size + stream.block * 2,
        "main": dict(unit.stats), "panel": dict(panel.stats),
        "clock_accepted": clock.accepted, "clock_rejected": clock.rejected,
        "estimate_max_us": percentile(estimates, 1),
        "edges": len(errors), "skew_p50_us": percentile(errors, .50),
        "skew_p99_us": percentile(errors, .99), "skew_max_us": percentile(errors, 1),
        "transitions_us": transitions, "rejoin_schedule_us": resumed if recovery_at > FAULT_US else None,
        "rejoin_full_gain_us": full_gain if recovery_at > FAULT_US else None,
        "queued_after_loss_us": round(max_overlap, 3),
    }


def scenarios(seconds):
    for rate in (44100, 48000):
        for ppm in (-100, -50, 50, 100):
            yield Case("steady", rate, ppm, seconds=seconds)
        for ms in (100, 120, 160):
            yield Case("contention", rate, delay_ms=ms, workload=True)
            yield Case("priority", rate, delay_ms=ms, workload=True, prioritized_feedback=True)
    for ms in (60, 150, 5000):
        yield Case("outage", outage_ms=ms)
    yield Case("extended_outage", outage_ms=300_000, seconds=315)
    yield Case("audio_only_loss", missing_ms=150)
    yield Case("worker_stall", stall_ms=5000)
    yield Case("fixed_asymmetry", asymmetry_us=2400)


def sweep():
    """Apply a common additional delay to two successive renewals every 320 ms."""
    seeds = (7, 41, 83, 113, 181)
    for rate in (44100, 48000):
        for extra_ms in (0, 5, 10, 12, 14, 16, 18, 20, 22, 25, 30):
            rows = [run(Case("sweep", rate=rate, seed=seed, workload=True,
                             feedback_penalty_us=extra_ms * 1000)) for seed in seeds]
            yield {
                "rate": rate, "extra_ms": extra_ms, "seeds": seeds,
                "mutes": [sum(event == "mute" for _, event in r["transitions_us"]) for r in rows],
                "max_skew_us": max(r["skew_max_us"] for r in rows),
                "min_scheduled_frames": min(r["panel_frames"] for r in rows),
                "max_queue": max(r["panel"]["high_water"] for r in rows),
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=60, help="steady scenario duration")
    parser.add_argument("--sweep", action="store_true", help="also run 110 renewal-delay trials")
    args = parser.parse_args()
    if not 10 <= args.seconds <= 7200:
        parser.error("steady duration must be 10..7200 seconds")
    print(json.dumps({"scope": "Synthetic host data only", "lease_us": LEASE_US,
                      "results": [run(c) for c in scenarios(args.seconds)],
                      "sweep": list(sweep()) if args.sweep else []}, indent=2))


if __name__ == "__main__":
    main()
