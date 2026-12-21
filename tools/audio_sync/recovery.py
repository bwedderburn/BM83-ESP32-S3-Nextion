"""Offline recovery witnesses. No firmware, network, timers or device I/O.

Run from the repository root with python -B -m tools.audio_sync.recovery.
All associations, approvals, clock probes and GPIO levels are synthetic.
The main timeline never restarts when the panel changes audio session.
"""
import json
from bisect import bisect_right
from dataclasses import dataclass
from math import ceil
from statistics import median
from struct import pack

from .bypass.study import MS, SECOND, Supervisor, arm
from .clock_sync import ClockSync
from .model import BLOCK_US, HEADER, Main, Panel, Stream

# Mirrors the paused, committed profile case in network_recovery_policy.h and
# network_setup.cpp. Assume validated peer traffic continuously from the pause.
BACKOFF_MS = (5_000, 30_000, 60_000)
JOIN_TIMEOUT_MS = 20_000
GRACE_MS = 30_000  # tools/audio_sync/panel/panel_speaker.h
# Study proposal only. No radio work in capture, no retry command or reset.
EXTRA_WAIT_MS = 60_000
WINDOW_MS = 300_000
JOIN_OK_MS = 1_000  # assumed association + address time
PEER = "unit"


@dataclass(frozen=True)
class Case:
    name: str
    # Each interval is [loss, availability) in milliseconds from capture start.
    outages: tuple = ((2_000, 2_300),)
    mode: str = "radio"
    retry: str = ""  # "current" or "proposal" for the AP policy comparison
    prior: bool = True
    battery_idle: bool = False  # battery screen idle already exceeds 600 s
    extend_awake: bool = False
    choice: str = ""  # sticky, issued locally at the first interruption
    peer_fresh: bool = True
    missed_probes: tuple = ()


def ten_losses():
    intervals = []
    loss = 2_000
    for duration in (80, 140, 300, 500, 1200, 2200, 4300, 4800, 6500, 380):
        intervals.append((loss, loss + duration))
        loss += duration + 1500
    return tuple(intervals)


LONG = ((2_000, 192_000),)
BOOT = ((0, 190_000),)
CASES = (
    Case("ten_track_changes", ten_losses(), mode="track", missed_probes=(0, 1, 2, 0, 0, 1, 0, 2, 1, 0)),
    Case("brief_loss", ((2_000, 2_070),)),
    Case("audio_gap", mode="audio"),
    Case("sender_stall", ((2_000, 7_000),), mode="stall"),
    Case("track_change_offline", ((2_000, 12_000),), mode="track"),
    Case("recurrent_loss", ((2_000, 2_100), (3_500, 4_300), (5_800, 8_100))),
    Case("selector_veto", mode="veto"),
    Case("selector_timeout", mode="timeout"),
    Case("selector_veto_reported", mode="reported"),
    Case("stale_session_only", mode="stale"),
    Case("clock_fit_incomplete", mode="no_lock"),
    Case("noncontiguous_refill", mode="holes"),
    Case("mute_sticky", choice="mute"),
    Case("off_sticky", choice="off"),
    Case("ap_long_current", LONG, retry="current"),
    Case("ap_long_proposal", LONG, retry="proposal"),
    Case("ap_second_extra_attempt", ((2_000, 272_000),), retry="proposal"),
    Case("boot_ap_absent_current", BOOT, retry="current"),
    Case("boot_ap_absent_proposal", BOOT, retry="proposal"),
    Case("boot_no_prior_association", BOOT, retry="proposal", prior=False),
    Case("ap_no_peer", LONG, retry="proposal", peer_fresh=False),
    Case("ap_user_off", LONG, retry="proposal", choice="off"),
    Case("ap_user_muted", LONG, retry="proposal", choice="mute"),
    Case("battery_idle_grace", LONG, retry="proposal", battery_idle=True),
    Case("battery_extended_awake", LONG, retry="proposal", battery_idle=True, extend_awake=True),
    Case("ap_still_absent_at_cap", ((2_000, 312_000),), retry="proposal"),
)


def association(case, loss, available):
    """Local attempt schedule relative to an AP pause or an initial boot join.

    All failed joins consume the full timeout. AP availability before the end
    of an attempt is useful only if a full assumed successful join fits.
    USB and battery pauses start with the same committed local profile.
    """
    result = {"loss_ms": loss, "available_ms": available, "attempts": [],
              "transport_ms": None, "blocked_by": None}
    if not case.retry:
        result["transport_ms"] = available
        return result

    eligible = case.retry == "proposal" and case.prior and not case.choice and case.peer_fresh
    awake = WINDOW_MS if eligible and case.extend_awake else GRACE_MS
    if case.battery_idle:
        result["hold_ms"] = awake
        result["idle_at_loss_ms"] = 650_000
    if not case.peer_fresh:
        result["blocked_by"] = "no_validated_peer"
        return result

    # A failed boot join does not spend one of the three automatic attempts.
    end = loss
    attempt = 0 if loss else -1
    while True:
        if attempt >= len(BACKOFF_MS) and not eligible:
            result["blocked_by"] = "attempts_exhausted"
            break
        wait = 0 if attempt < 0 else (BACKOFF_MS[attempt] if attempt < len(BACKOFF_MS)
                                      else EXTRA_WAIT_MS)
        start = end + wait
        deadline = start + JOIN_TIMEOUT_MS
        if attempt >= len(BACKOFF_MS):
            deadline = min(deadline, loss + WINDOW_MS)
            if start >= deadline:
                result["blocked_by"] = "extension_budget_exhausted"
                break
        # A sleeping panel cannot make a scheduled attempt. No timer wake is
        # modeled. Both long battery witnesses lose the link while playing.
        if case.battery_idle and start >= loss + awake:
            result.update(blocked_by="sleep_requires_BOOT", sleep_ms=loss + awake)
            break
        success = max(start, available) + JOIN_OK_MS <= deadline
        end = max(start, available) + JOIN_OK_MS if success else deadline
        kind = "boot" if attempt < 0 else "local" if attempt < len(BACKOFF_MS) else "extra"
        result["attempts"].append({"kind": kind, "start_ms": start, "end_ms": end,
                                   "joined": success})
        if success:
            result["transport_ms"] = end
            break
        attempt += 1
    return result


def tag(seq, changes):
    """Distinct block identifiers survive the 16-bit mono and stereo paths."""
    n = seq + 1
    return -n if bisect_right(changes, seq) % 2 else n


def stereo(n, block):
    return pack("<ii", (n - 1) << 16, (n + 1) << 16) * block


def mono(n, block):
    return pack("<h", n) * block


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def new_epoch(panel, stream):
    """Only the trusted control model advances this monotonic high word.

    Panel.start alone rejects only the immediately current ID. This ordering
    convention is for these synthetic IDs, not arbitrary random session IDs.
    """
    if stream.session <= panel.stream.session:
        return False
    panel.start(stream)
    return True


class Timeline:
    """One continuing main delay line and one independently rejoining panel."""

    def __init__(self, case, rate):
        self.case = case
        self.events = [association(case, a, b) for a, b in case.outages]
        self.horizon = max(self.events[-1]["transport_ms"] or 0, self.events[-1]["available_ms"]) + 2_000
        if any(t % 10 or t < 0 for pair in case.outages for t in pair) or self.horizon > 327_660:
            raise ValueError("expected 10 ms boundaries inside the unique tag range")
        # Synthetic session IDs deliberately collide in their lower 32 bits.
        self.origin = Stream((1 << 32) + 83, rate)
        self.main = Main(self.origin, pipeline_blocks=2)
        self.panel = Panel(self.origin, PEER)
        self.panel.command(self.origin.session, 1, True, False)
        self.clock = ClockSync()
        self.watch = Supervisor(50 * MS)
        arm(self.watch, SECOND)
        self.changes = [sum(pair) // 20 for pair in case.outages] if case.mode == "track" else []
        self.starts = {e["loss_ms"]: e for e in self.events}
        self.runs = []
        self.outage = self.active = None
        self.pending = []
        self.joined = self.missed = 0
        self.verified = self.played = self.bypassed = self.replay_tests = 0
        self.worst = 0.0

    def transition(self, ms):
        panel = self.panel
        if ms in self.starts:
            self.outage = self.starts[ms]
            self.outage["old_session"] = panel.stream.session
            if self.case.choice:
                check(panel.command(panel.stream.session, 2, self.case.choice != "off", self.case.choice == "mute"),
                      "local stop refused")
        if ms // 10 in self.changes:
            check(self.outage is not None, "track transition must occur while isolated")
            offline = Stream(panel.stream.session + (1 << 32), self.origin.rate, start_us=ms * 1000)
            self.outage.update(track_change_ms=ms, retired_offline_session=offline.session)
            self.pending.append(offline)
        if self.outage and ms == self.outage["transport_ms"]:
            if self.case.mode == "stale":
                check(not new_epoch(panel, panel.stream), "old session restarted")
                self.outage["blocked_by"] = "same_session"
            else:
                self.join(ms * 1000)

    def join(self, t):
        # Only the trusted controller advances the epoch. An audio packet
        # cannot perform this transition. The live ring keeps running.
        self.missed = self.case.missed_probes[self.joined] if self.case.missed_probes else 0
        self.joined += 1
        panel, previous = self.panel, self.panel.stream
        stream = Stream(self.origin.session + (self.joined << 33), self.origin.rate, start_us=t)
        check(new_epoch(panel, stream), "new session refused")
        check(not new_epoch(panel, self.origin), "retired session restarted")
        self.clock.reset()
        check(not panel.queue and panel.phase is None and panel.until < 0, "dirty epoch")
        check(not panel.command(previous.session, 99, True, False), "stale control")
        check(not panel.renew(PEER, previous.session, t, t, True), "stale feedback")
        self.outage.update(session=stream.session, missed_probes=self.missed)
        self.pending.append(previous)
        self.outage = None

    def supervise(self, ms):
        # Independent veto or frozen heartbeat with a healthy capture worker.
        w, now = self.watch, SECOND + ms * MS
        if self.outage and self.case.mode == "timeout":
            w.advance(now)
        elif self.outage and self.case.mode in ("reported", "veto"):
            w.sample(now, good=False, ready=True, heartbeat=False)
        elif w.inhibit in ("fault", "timeout"):
            w.sample(now, good=True, ready=False, heartbeat=False)
        else:
            w.sample(now - MS, good=True, ready=True, heartbeat=False)
            w.sample(now, good=True, ready=True, heartbeat=True)
        if not w.permit:
            event = self.outage or self.events[self.joined - 1]
            event.setdefault("direct_ms", ms)
            self.bypassed += self.origin.block
        elif self.joined and "direct_ms" in self.events[self.joined - 1]:
            self.events[self.joined - 1].setdefault("delayed_again_ms", ms)

    def capture(self, t):
        # Verify each completed stereo block against the uninterrupted source
        # timeline, including during TX starvation and selector bypass.
        seq, s = self.main.seq, self.origin
        stamp = tag(seq, self.changes)
        out = self.main.capture(stereo(stamp, s.block), mono(stamp, s.block))
        due = seq - s.delay_ms // 10
        if due < 0:
            check(out is None, "premature output")
        else:
            check(out == stereo(tag(due, self.changes), s.block) and
                  t - BLOCK_US == s.due(due), "main delay or content changed")
            self.played += s.block
        if not (self.outage and self.case.mode == "stall"):
            return self.main.send(t)
        return None

    def replay(self, estimate):
        # Deliberately late in the old epoch. Session mismatch must be the
        # reason for rejection even after authorization of the new epoch.
        p = self.panel
        for retired in self.pending:
            check(not new_epoch(p, retired), "retired session accepted")
            before = p.stats["wrong_stream"]
            stale = retired.encode(0, mono(1, retired.block))
            check(not p.receive(PEER, stale, estimate) and p.stats["wrong_stream"] == before + 1,
                  "old packet admitted")
            self.replay_tests += 1
        self.pending.clear()

    def receive(self, t, local, packet):
        p, s = self.panel, self.panel.stream
        probe, rem = divmod(t - s.start_us, 100_000)
        if not rem and not 0 < probe <= self.missed:
            if self.case.mode != "no_lock" or not self.joined or not self.clock.accepted:
                self.clock.observe(t + 50_000, t + 1000, t + 1100, t + 52_100)
        estimate = self.clock.main_us(local)
        if self.watch.permit or self.case.mode == "reported":
            check(p.renew(PEER, s.session, t, estimate, self.watch.permit), "unexpected renewal failure")
        if not self.watch.permit or not p.enabled or p.muted:
            return
        self.replay(estimate)
        if packet and (not self.outage or self.case.mode == "timeout"):
            seq = HEADER.unpack_from(packet)[5] - s.start_us // BLOCK_US
            if seq >= 0 and not (self.joined and self.case.mode == "holes" and seq % 4 == 0):
                check(p.receive(PEER, s.encode(seq, packet[HEADER.size:]), estimate), "new packet rejected")

    def render(self, now, end):
        p, s = self.panel, self.panel.stream
        local = now + 50_000
        locked = self.clock.locked(local)
        n = s.block // 3
        r = p.render(self.clock.main_us(local), locked, n, self.clock.rate_ppm)
        if r is None:
            self.active = None
            return
        start, stop = now + p.lead_us, end + p.lead_us
        check(locked and p.enabled and not p.muted and stop <= p.until, "render without authority")
        first = r.base // s.block
        absolute = first + s.start_us // BLOCK_US
        for i, payload in enumerate(r.blocks):
            check(payload == mono(tag(absolute + i, self.changes), s.block), "stale or corrupt tag")
        err = max(abs(s.due(0) + (r.first + i * r.step) * 1_000_000 / s.rate
                      - start - i * 1_000_000 / s.rate) for i in (0, n - 1))
        check(err <= 1, "stale scheduled position")
        self.worst = max(self.worst, err)
        self.verified += n
        if self.active is None:
            needed = ceil(r.first / s.block + 5) - first
            check(all(k in p.queue for k in range(first, first + needed)), "short refill")
            self.active = {"session": s.session, "start_us": start, "full_gain_us": None,
                           "first_source_block": absolute, "first_tag": tag(absolute, self.changes),
                           "locked_probes": self.clock.accepted, "refill_blocks": needed}
            self.runs.append(self.active)
        check(self.active["session"] == s.session, "carried run across session")
        self.active["stop_us"] = stop
        if r.gain_end == 1 and self.active["full_gain_us"] is None:
            self.active["full_gain_us"] = stop

    def summarize(self, event):
        prior = next((x for x in self.runs if x["session"] == event["old_session"]), None)
        new = next((x for x in self.runs if x["session"] == event.get("session")), None)
        loss, restored = event["loss_ms"] * 1000, event["available_ms"] * 1000
        end = prior["stop_us"] if prior else loss
        if self.case.choice:
            event["blocked_by"] = "user_" + self.case.choice
        elif self.case.mode in ("holes", "no_lock"):
            event["blocked_by"] = self.case.mode
            event["accepted_probes"] = self.clock.accepted
            if self.case.mode == "holes":
                check(self.clock.locked((self.horizon - 1) * 1000 + 50_000) and
                      self.panel.stats["refilling"] > 0, "refill gate not exercised")
        check(loss == 0 or prior and prior["start_us"] < loss <= end, "incident before playback")
        check(bool(new) == (not event["blocked_by"]), "unexpected recovery outcome")
        if new:
            check(new["full_gain_us"] is not None and new["start_us"] >= restored and
                  new["first_source_block"] >= event["transport_ms"] // 10, "stale recovery")
        event.update(first_sync_us=new["start_us"] - restored if new else None,
                     from_join_us=new["start_us"] - event["transport_ms"] * 1000 if new else None,
                     full_gain_us=new["full_gain_us"] - restored if new else None,
                     mute_start_us=end, muted_us=(new["start_us"] if new else self.horizon * 1000) - end,
                     censored=new is None, tail_us=max(0, end - loss),
                     direct_overlap_us=max(0, end - 1000 * event["direct_ms"])
                     if "direct_ms" in event else 0)

    def report(self):
        check(self.played == (self.main.seq - self.origin.delay_ms // 10) * self.origin.block,
              "missing local frames")
        check(len({r["session"] for r in self.runs}) == len(self.runs), "unplanned restart within epoch")
        for event in self.events:
            self.summarize(event)
        exits = sum(r["stop_us"] < self.horizon * 1000 for r in self.runs)
        return {
            "case": self.case.name, "rate": self.origin.rate, "events": self.events, "runs": self.runs,
            "supply": "battery_idle" if self.case.battery_idle else "awake_USB",
            "horizon_ms": self.horizon,
            "rejoins": sum(e["first_sync_us"] is not None for e in self.events),
            "main_verified_frames": self.played, "source_frames": self.main.seq * self.origin.block,
            "direct_frames": self.bypassed, "panel_verified_frames": self.verified,
            "dropouts": 0 if self.case.choice else exits,
            "user_stops": exits if self.case.choice else 0,
            "muted_us": sum(e["muted_us"] for e in self.events),
            "replay_tests": self.replay_tests, "main": dict(self.main.stats), "panel": dict(self.panel.stats),
            "max_model_time_error_us": round(self.worst, 4),
        }


def run(case, rate):
    """Check the full main timeline including final submitted panel output."""
    sim = Timeline(case, rate)
    for ms in range(0, sim.horizon + 11, 10):
        t = ms * 1000
        sim.transition(ms)
        if ms and ms < sim.horizon:
            sim.supervise(ms)
        packet = sim.capture(t) if ms else None
        if ms >= sim.horizon:
            continue
        # Three quanta per block. Symmetric probe at +2.1 ms, feedback and
        # audio by +3 ms. Exact rate, synthetic +50 ms panel clock offset.
        for q in range(3):
            now = t + round(q * BLOCK_US / 3)
            if q == 1 and (not sim.outage or case.mode in ("audio", "reported", "timeout")):
                sim.receive(t, now + 50_000, packet)
            sim.render(now, t + round((q + 1) * BLOCK_US / 3))
    return sim.report()


def distribution(events):
    metrics = {}
    for key in ("first_sync_us", "full_gain_us", "muted_us"):
        times = sorted(e[key] for e in events)
        metrics[key] = {"min": times[0], "median": median(times),
                        "p95": times[ceil(.95 * len(times)) - 1], "max": times[-1]}
    return metrics


def study():
    rows = [run(case, rate) for rate in (44_100, 48_000) for case in CASES]
    return {
        "scope": "Synthetic scheduling with assumed peer and transport. No physical acceptance.",
        "policy": {"backoff_ms": BACKOFF_MS, "join_timeout_ms": JOIN_TIMEOUT_MS,
                   "assumed_success_ms": JOIN_OK_MS, "additional_wait_ms": EXTRA_WAIT_MS,
                   "proposal_window_ms": WINDOW_MS, "battery_grace_ms": GRACE_MS},
        "ten_losses": {str(row["rate"]): distribution(row["events"])
                       for row in rows if row["case"] == "ten_track_changes"},
        "rows": rows,
    }


if __name__ == "__main__":
    print(json.dumps(study(), sort_keys=True, indent=2))
