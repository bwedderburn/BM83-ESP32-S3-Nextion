"""Deterministic host reference for one BM83 and one remote. No device or socket I/O.

The caller supplies an already trusted peer/session and a monotonic timebase.
All times are microseconds in the main domain after clock conversion. The audio
queue is indexed by source frame. Authorization is a separate short lease.
"""
from collections import Counter, deque
from dataclasses import dataclass
from math import ceil, floor
from struct import Struct

# Version, type, path, encoding, session, sequence, frame, deadline, rate, count.
HEADER = Struct("!BBBBQQQQIH")
PCM16_LE = 1
AUDIO = 1
LEASE_US = 40_000
BLOCK_US = 10_000
CLOCK_ALLOWANCE_US = 1_000


@dataclass(frozen=True)
class Stream:
    session: int
    rate: int
    delay_ms: int = 120
    start_us: int = 0

    def __post_init__(self):
        if (self.rate not in (44100, 48000) or self.delay_ms not in range(100, 161, 10)
                or not 0 < self.session < 2**64 or self.start_us < 0):
            raise ValueError("unsupported stream")

    @property
    def block(self):
        return self.rate // 100

    @property
    def delay_frames(self):
        return self.rate * self.delay_ms // 1000

    def due(self, seq):
        return self.start_us + self.delay_ms * 1000 + seq * BLOCK_US

    def encode(self, seq, mono):
        if len(mono) != 2 * self.block:
            raise ValueError("expected one complete mono block")
        return HEADER.pack(1, AUDIO, 1, PCM16_LE, self.session, seq, seq * self.block,
                           self.due(seq), self.rate, self.block) + mono


class Main:
    """One 10 ms capture tick. The DMA delay is included in the total delay."""

    def __init__(self, stream, pipeline_blocks=0, tx_depth=4):
        n = stream.delay_ms // 10
        if not 0 <= pipeline_blocks < n or tx_depth < 1:
            raise ValueError("invalid buffer geometry")
        self.stream = stream
        self._ring = deque([None] * (n - pipeline_blocks))
        self._dma = deque([None] * pipeline_blocks)
        self.tx = deque(maxlen=tx_depth)
        self.stats = Counter()
        self.seq = 0
        self.closed = False

    def capture(self, stereo, mono):
        """Account for a completed capture and the just-finished local output.

        Output was already scheduled by the pipeline. It is not an instruction
        to start output at callback time. None denotes a clocked drain.
        """
        if self.closed:
            raise RuntimeError("clock discontinuity requires a new session")
        s = self.stream
        if stereo is not None and (len(stereo) != s.block * 8 or len(mono) != 2 * s.block):
            raise ValueError("incomplete DSP block")
        self._ring.append(stereo)
        self._dma.append(self._ring.popleft())
        out = self._dma.popleft()
        if stereo is not None:
            if len(self.tx) < self.tx.maxlen:
                self.tx.append((self.seq, mono))
                self.stats["high_water"] = max(self.stats["high_water"], len(self.tx))
            else:
                self.stats["tx_full"] += 1
        if out is not None:
            self.stats["local_frames"] += s.block
        self.seq += 1
        return out

    def send(self, now_us):
        # Age is evaluated at the worker, never by waiting inside capture.
        while self.tx:
            seq, mono = self.tx.popleft()
            if self.stream.due(seq) <= now_us:
                self.stats["tx_expired"] += 1
            else:
                return self.stream.encode(seq, mono)
        return None

    def clock_loss(self):
        self.closed = True
        self.tx.clear()
        stranded = sum(x is not None for x in (*self._ring, *self._dma))
        self._ring.clear()
        self._dma.clear()
        self.stats["stranded_frames"] += stranded * self.stream.block
        return self.stats["stranded_frames"]


@dataclass(frozen=True)
class Render:
    first: float       # fractional position in source frames
    step: float        # source frames per physical panel sample
    count: int
    gain_start: float
    gain_end: float
    # Linear interpolation needs the next source sample for fractional positions.
    blocks: tuple
    base: int


class Panel:
    """Mute-first policy with a bounded reorder window and monotonic selector feedback."""

    def __init__(self, stream, peer, *, capacity=20, lead_us=5_000):
        if not peer or capacity < 6 or not 0 <= lead_us < LEASE_US:
            raise ValueError("invalid receiver configuration")
        self.peer, self.capacity, self.lead_us = peer, capacity, lead_us
        self.enabled = self.muted = False
        self.command_id = -1
        self.stats = Counter()
        self.start(stream)

    def start(self, stream):
        """Only trusted control can switch to a new epoch. Audio cannot select it."""
        if hasattr(self, "stream") and stream.session == self.stream.session:
            raise ValueError("new session required")
        self.stream = stream
        self.queue = {}
        self.until = self.feedback = self.consumed = -1
        self.phase = None
        self.gain = 0.0

    def _stop(self, reason, clear=False):
        if self.phase is not None:
            self.stats[reason] += 1
        self.phase = None
        self.gain = 0.0
        if clear:
            self.queue.clear()

    def command(self, session, command_id, enabled, muted):
        """Sequence is global to this control association. Commands specify desired state."""
        if session != self.stream.session or command_id <= self.command_id:
            self.stats["command_replay"] += 1
            return False
        self.command_id = command_id
        self.enabled, self.muted = enabled, muted
        if not enabled or muted:
            self._stop("user_stop", clear=True)
            self.until = -1
        return True

    def renew(self, peer, session, sent, now, delayed):
        if (peer != self.peer or session != self.stream.session or sent <= self.feedback
                or sent < self.stream.start_us or sent > now or now >= sent + LEASE_US):
            self.stats["invalid_feedback"] += 1
            return False
        # Never accept an expired message as a fresh lease at arrival time.
        if now >= self.until and self.until >= 0:
            self._stop("lease_expired", clear=True)
        self.feedback = sent
        self.until = sent + LEASE_US if delayed else -1
        if not delayed:
            self._stop("direct", clear=True)
        return True

    def receive(self, peer, packet, now):
        """Validate before admission. Keep storage bounded even for future timestamps."""
        s = self.stream
        if peer != self.peer or len(packet) != HEADER.size + s.block * 2:
            reason = "bad_envelope"
        elif not self.enabled or self.muted or now >= self.until:
            reason = "disabled"
        else:
            ver, kind, path, fmt, epoch, seq, first, due, rate, count = HEADER.unpack_from(packet)
            if (ver, kind, path, fmt, epoch, rate, count) != (
                    1, AUDIO, 1, PCM16_LE, s.session, s.rate, s.block):
                reason = "wrong_stream"
            elif first != seq * s.block or due != s.due(seq):
                reason = "bad_timeline"
            elif due <= now + self.lead_us or seq <= self.consumed:
                reason = "late"
            elif s.start_us + (seq + 1) * BLOCK_US > now + CLOCK_ALLOWANCE_US:
                reason = "future"
            elif seq in self.queue:
                reason = "duplicate"
            elif len(self.queue) >= self.capacity:
                reason = "full"
            else:
                if self.queue and seq < max(self.queue):
                    self.stats["reordered"] += 1
                self.queue[seq] = packet[HEADER.size:]
                self.stats["high_water"] = max(self.stats["high_water"], len(self.queue))
                return True
        self.stats[reason] += 1
        return False

    def render(self, now, locked, samples, ppm):
        """Schedule one output quantum from an estimated main time.

        The DMA lead and the entire quantum must fit inside sender authority.
        The phase loop drives a continuous resampler without jumping on each fit.
        """
        s = self.stream
        if not 0 < samples <= s.block:
            raise ValueError("bad render quantum")
        end = now + self.lead_us + ceil(samples * 1_000_000 / s.rate * 1.0006)
        if not self.enabled or self.muted or not locked or end > self.until:
            self._stop("unlocked" if not locked else "lease_expired", clear=True)
            return None
        target = (now + self.lead_us - s.due(0)) * s.rate / 1_000_000
        if target < 0:
            return None
        if self.phase is not None and abs(target - self.phase) > .00085 * s.rate:
            self._stop("phase_jump", clear=True)
            return None
        first = target if self.phase is None else self.phase
        seq = floor(first / s.block)
        for k in list(self.queue):
            if k < seq:
                del self.queue[k]
        self.consumed = max(self.consumed, seq - 1)
        if self.phase is None:
            # Require 50 ms of continuous future audio at the CURRENT position.
            if seq <= self.consumed or not all(
                k in self.queue for k in range(seq, ceil(first / s.block + 5))
            ):
                self.stats["refilling"] += 1
                return None
            self.stats["starts"] += 1
        # Close phase error over 0.5 s. Limit net rate correction to 500 ppm.
        slew = ppm + (target - first) * 2_000_000 / s.rate
        step = round((1 + max(-500, min(500, slew)) / 1_000_000) * 2**24) / 2**24
        last = ceil(first + step * (samples - 1)) // s.block
        if not all(k in self.queue for k in range(seq, last + 1)):
            self._stop("gap")
            return None
        blocks = tuple(self.queue[k] for k in range(seq, last + 1))
        old_gain = self.gain
        self.gain = min(1.0, self.gain + samples / (.2 * s.rate))
        self.phase = first + samples * step
        # Pre-fade before a known hole. Do not fade merely because the next
        # renewal has not arrived yet. An unexpected expiry is a hard mute.
        next_last = ceil(self.phase + (samples - 1) * step)
        if last + 1 not in self.queue and next_last >= (last + 1) * s.block:
            self.gain = 0.0
        return Render(first, step, samples, old_gain, self.gain, blocks, seq * s.block)
