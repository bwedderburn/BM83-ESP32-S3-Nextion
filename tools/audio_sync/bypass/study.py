"""Offline fault and transfer study for a shared-clock stereo bypass.

Times are integer nanoseconds. Inputs represent conditioned signals and
known-good rail and clock monitors. This is a specification model, not a
simulation of any particular supervisor IC, radio, power supply or DAC.
"""
import json
from collections import deque
from dataclasses import dataclass
from itertools import product
from struct import pack

from ..model import LEASE_US, Main, Stream

MS = 1_000_000
SECOND = 1000 * MS
PERIOD = 10 * MS
CLOCK_LIMIT = 100_000  # illustrative independent loss timer in ns
MIN_GAP = 5 * MS
FAULTS = ("reset", "reload", "loss_of_power", "heartbeat_high", "heartbeat_low",
          "lost_clocks", "boot_loop", "underrun", "stale_pcm", "readback_error")


def ceil_div(n, d):
    return (n + d - 1) // d


def boundary_ns(t, rate, clocks):
    """First frame boundary after two BCLK samples plus falling-edge transfer.

    Sweep uses a uniformly clocked bus. Allow <2.5 BCLK periods to propagate
    the synchronized request. A request too close to an edge waits a frame.
    """
    if rate not in (44100, 48000) or clocks not in (32, 48, 64) or t < 0:
        raise ValueError("unsupported bus geometry")
    frame = ceil_div(2 * t * rate * clocks + 5 * SECOND, 2 * SECOND * clocks)
    return ceil_div(frame * SECOND, rate)


def splice(old, new, width, bits_sent):
    """Take a prefix from the old signed word and a suffix from the new one."""
    if width not in (16, 24, 32) or not 0 <= bits_sent <= width:
        raise ValueError("invalid splice")
    sign = 1 << (width - 1)
    if not all(-sign <= x < sign for x in (old, new)):
        raise ValueError("outside declared sample width")
    suffix = (1 << (width - bits_sent)) - 1
    raw = (old & ~suffix | new & suffix) & (2 * sign - 1)
    return raw - 2 * sign if raw & sign else raw


class ClockWatch:
    """Independent reference counter observing full left-to-left intervals.

    This tests ideal measurements. A physical monitor must bound reference
    accuracy and count both slots. No assumptions about audio bit values.
    """

    def __init__(self, rate, clocks):
        if rate not in (44100, 48000) or clocks not in (32, 48, 64):
            raise ValueError("unknown clock geometry")
        self.rate, self.clocks = rate, clocks
        self.now = self.streak = 0
        self.last = None
        self.reason = "startup"

    def advance(self, now):
        if now < self.now:
            raise ValueError("nonmonotonic reference")
        self.now = now
        if self.last is not None and now - self.last >= CLOCK_LIMIT:
            self.last = None
            self.streak = 0
            self.reason = "absent"
        return self.streak >= 4

    def boundary(self, now, left_clocks, right_clocks):
        self.advance(now)
        if self.last is not None:
            if (left_clocks, right_clocks) != (self.clocks // 2, self.clocks // 2):
                self.reason, self.streak = "geometry", 0
            elif abs((now - self.last) * self.rate - SECOND) > SECOND // 100:
                self.reason, self.streak = "rate", 0
            else:
                self.streak = min(self.streak + 1, 4)
                self.reason = "qualified" if self.streak == 4 else "qualifying"
        self.last = now
        return self.streak >= 4


class Supervisor:
    """Independent timeout semantics. No events from the controller are needed to expire."""

    def __init__(self, timeout_ns):
        if not 40 * MS <= timeout_ns <= 60 * MS:
            raise ValueError("timeout outside study")
        self.timeout = timeout_ns
        self.now = 0
        self.trip("power_up")

    def trip(self, reason):
        self.inhibit = reason
        self.permit = self.ready_low = self.beat_low = False
        self.last = None

    def advance(self, now):
        if now < self.now:
            raise ValueError("nonmonotonic trace")
        self.now = now
        if self.last is not None and now >= self.last + self.timeout:
            self.trip("timeout")

    def sample(self, now, *, good, ready, heartbeat):
        """Levels, not commands. Require a fresh low/high request and two new pulses."""
        self.advance(now)
        if not good:
            self.trip("fault")
        elif not ready:
            self.trip("direct")
            self.ready_low = True
        elif self.ready_low:
            self._heartbeat(now, heartbeat)
        return self.permit

    def _heartbeat(self, now, high):
        if not high:
            self.beat_low = True
        elif self.beat_low:
            self.beat_low = False
            if self.last is not None and now - self.last < MIN_GAP:
                self.trip("fast")
                return
            self.permit = self.last is not None
            self.last = now
            if self.permit:
                self.inhibit = None


@dataclass(frozen=True)
class Evidence:
    """Independent oracle signals. Real circuits cannot infer these from a pulse."""
    capture_advanced: bool
    output_advanced: bool
    matches_delayed: bool
    underrun: bool = False

    @property
    def healthy(self):
        return (self.capture_advanced and self.output_advanced and
                self.matches_delayed and not self.underrun)


class Compare:
    """Exact independent test oracle. Delay storage here is an explicit extra cost."""

    def __init__(self, stream):
        self.size = stream.block * 8
        self.blocks = deque([None] * (stream.delay_ms // 10))

    def observe(self, source, output):
        if len(source) != self.size:
            raise ValueError("truncated input")
        expected = self.blocks.popleft()
        self.blocks.append(bytes(source))
        return expected is not None and expected == output


def challenge(rate, delay):
    """Drive a real Phase 2 block path. A good pulse train can mask bad content."""
    stream = Stream(1, rate, delay)
    path = Main(stream, pipeline_blocks=2)
    cases = ("clean", "stale", "zeros", "swap", "bit_error", "truncated", "valid_silence")
    monitors = {key: Compare(stream) for key in cases}
    previous = None
    for i in range(delay // 10 + 2):
        raw = pack("<ii", (i + 1) << 16, (-100 - i) << 16) * stream.block
        out = path.capture(raw, bytes(2 * stream.block))
        if i < delay // 10 + 1:
            for key, monitor in monitors.items():
                monitor.observe(bytes(len(raw)) if key == "valid_silence" else raw, out)
            previous = out
    variants = (out, previous, bytes(len(out)), pack("<ii", -101 << 16, 2 << 16) * stream.block,
                out[:2] + bytes([out[2] ^ 1]) + out[3:], out[:-1], bytes(len(out)))
    result = {}
    watch = Supervisor(50 * MS)
    arm(watch, SECOND)
    watch.sample(SECOND + MS, good=True, ready=True, heartbeat=False)
    if not watch.sample(SECOND + PERIOD, good=True, ready=True, heartbeat=True):
        raise AssertionError("pulse train did not continue during the challenge")
    for key, data in zip(cases, variants):
        source = bytes(len(raw)) if key == "valid_silence" else raw
        exact = monitors[key].observe(source, data)
        result[key] = Evidence(True, True, exact).healthy
        if result[key] != (key in ("clean", "valid_silence")):
            raise AssertionError(key)
    return result


def arm(watch, t):
    """A fresh handshake ending with the second heartbeat at t."""
    for dt, ready, high in ((-12, False, True), (-11, True, False), (-10, True, True),
                            (-9, True, False), (0, True, True)):
        watch.sample(t + dt * MS, good=True, ready=ready, heartbeat=high)
    if not watch.permit:
        raise AssertionError("failed to arm")


def trial(fault, rate, clocks, timeout_ms, phase):
    """One synthetic fault after steady operation. Ten phases span one heartbeat."""
    if fault not in FAULTS or not 0 <= phase < 10:
        raise ValueError("unknown trial")
    watch = Supervisor(timeout_ms * MS)
    arm(watch, SECOND)
    # Offset the phases from exact frame boundaries. A 1 ms wide high pulse.
    t = SECOND + phase * (MS + 2_011) + 37_133
    if fault in ("heartbeat_high", "heartbeat_low", "reload"):
        # A stuck-high transition can itself be a final rising edge.
        high = fault == "heartbeat_high"
        if t > SECOND + MS:
            watch.sample(SECOND + MS, good=True, ready=True, heartbeat=False)
        watch.sample(t, good=True, ready=True, heartbeat=high)
        trip = watch.last + watch.timeout if watch.last is not None else t
        watch.advance(trip)
    else:
        # Lost clock timeout is independent of further WS/BCLK activity.
        # Stale PCM assumes an additional comparison of complete 10 ms blocks.
        trip = t + {"lost_clocks": CLOCK_LIMIT, "stale_pcm": PERIOD}.get(fault, 0)
        if fault == "lost_clocks":
            # Here t denotes the last observed boundary. Neither line
            # supplies any further edges for the independent timer.
            clock = ClockWatch(rate, clocks)
            for i in reversed(range(5)):
                clock.boundary(t - round(i * SECOND / rate), clocks // 2, clocks // 2)
            if not clock.advance(trip - 1) or clock.advance(trip):
                raise AssertionError("expiry depends on the missing clock")
        watch.sample(trip, good=False, ready=True, heartbeat=True)
    if watch.permit:
        raise AssertionError("controller retained authority")
    for i in range(10 if fault == "boot_loop" else 1):
        base = trip + 1 + i * PERIOD
        watch.sample(base, good=True, ready=True, heartbeat=False)
        watch.sample(base + MS, good=True, ready=True, heartbeat=True)
        if watch.permit:
            raise AssertionError("stale ready rearmed")
        if fault == "boot_loop":
            watch.sample(base + 2 * MS, good=False, ready=True, heartbeat=False)
    arm(watch, trip + 200 * MS)
    # This bound assumes further clock edges AND valid data hold-up. It is
    # an alternate orderly path, never an instruction to wait on a dead bus.
    orderly = None if fault == "lost_clocks" else boundary_ns(trip, rate, clocks) - trip
    # Worst residual against a last confirmation just before the incident.
    # Assumes no further confirmation, perfect clock mapping and no extra lead.
    return trip - t, orderly, max(0, LEASE_US * 1000 - (trip - t))


def study():
    results = {}
    for fault in FAULTS:
        rows = [trial(fault, *args) for args in product(
            (44100, 48000), (32, 48, 64), (40, 50, 60), range(10))]
        trips, waits, tails = zip(*rows)
        results[fault] = {
            "trials": len(rows), "min_trip_ns": min(trips), "max_trip_ns": max(trips),
            "max_boundary_wait_ns": max((w for w in waits if w is not None), default=None),
            "last_lease_remaining_ns_max": max(tails),
        }
    # Continuous analytical worst case is one stereo frame plus 2.5 BCLKs.
    bounds = {f"{rate}_{bits}": ceil_div((2 * bits + 5) * SECOND, 2 * bits * rate)
              for rate, bits in product((44100, 48000), (32, 48, 64))}
    return {
        "scope": "Synthetic monitor inputs. Excludes fault detection and component delays unless stated.",
        "trials": sum(row["trials"] for row in results.values()),
        "faults": results, "orderly_wait_bound_ns": bounds,
        "oracle": {f"{r}_{d}": challenge(r, d) for r, d in product((44100, 48000), (100, 120, 160))},
        "sign_bit_cut": {str(w): splice(-1, 0, w, 1) for w in (16, 24, 32)},
    }


if __name__ == "__main__":
    print(json.dumps(study(), indent=2))
