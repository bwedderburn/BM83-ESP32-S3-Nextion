"""Adversarial host-only checks for the proposed shared data selector."""
import itertools
from pathlib import Path
import shutil
import subprocess

import pytest

from tools.audio_sync.bypass.study import (
    CLOCK_LIMIT, MS, PERIOD, SECOND, ClockWatch, Evidence, Supervisor, arm, boundary_ns,
    challenge, splice, study, trial,
)
from tools.audio_sync.model import LEASE_US, Panel, Stream


def pulse(w, when):
    w.sample(when - 1, good=True, ready=True, heartbeat=False)
    return w.sample(when, good=True, ready=True, heartbeat=True)


def test_clear_release_cannot_substitute_for_new_progress():
    w = Supervisor(50 * MS)
    for i in range(100):
        assert not pulse(w, (i + 1) * PERIOD)
    arm(w, 2 * SECOND)
    w.sample(2 * SECOND + 1, good=False, ready=False, heartbeat=False)
    assert not w.permit
    # Low during reset does not count. Static high at release is also unsafe.
    for i in range(1, 15):
        assert not pulse(w, 2 * SECOND + i * PERIOD)
    w.sample(3 * SECOND, good=True, ready=False, heartbeat=True)
    assert not w.sample(3 * SECOND + 1, good=True, ready=True, heartbeat=True)
    assert not pulse(w, 3 * SECOND + PERIOD)
    assert pulse(w, 3 * SECOND + 2 * PERIOD)


@pytest.mark.parametrize("delta,expected", [(4_999_999, False), (5_000_000, True),
                                             (49_999_999, True), (50_000_000, False),
                                             (50_000_001, False)])
def test_window_and_simultaneous_edge(delta, expected):
    w = Supervisor(50 * MS)
    arm(w, SECOND)
    assert pulse(w, SECOND + delta) is expected
    if not expected:
        assert not pulse(w, SECOND + delta + PERIOD)


@pytest.mark.parametrize("timeout", [40, 50, 60])
@pytest.mark.parametrize("high", [False, True])
def test_no_controller_or_audio_clock_needed_for_expiry(timeout, high):
    w = Supervisor(timeout * MS)
    arm(w, SECOND)
    w.sample(SECOND + MS, good=True, ready=True, heartbeat=high)
    w.advance(SECOND + w.timeout - 1)
    assert w.permit
    w.advance(SECOND + w.timeout)
    assert w.inhibit == "timeout" and not w.permit
    with pytest.raises(ValueError):
        w.advance(0)


def test_only_full_clean_progress_can_feed_a_worker():
    outcomes = [Evidence(*values).healthy for values in itertools.product([False, True], repeat=4)]
    assert sum(outcomes) == 1
    assert Evidence(True, True, True).healthy
    assert not Evidence(True, True, True, underrun=True).healthy


@pytest.mark.parametrize("rate", [44100, 48000])
@pytest.mark.parametrize("delay", [100, 120, 160])
def test_oracle_rejects_wrong_bytes_and_accepts_real_silence(rate, delay):
    results = challenge(rate, delay)
    assert {key for key in results if results[key]} == {"clean", "valid_silence"}


@pytest.mark.parametrize("rate", [44100, 48000])
@pytest.mark.parametrize("bits", [32, 48, 64])
def test_orderly_bound_and_clock_loss_escape(rate, bits):
    for offset in range(0, 100000, 37):
        edge = boundary_ns(offset, rate, bits)
        assert (edge - offset) * rate * bits * 2 >= 5 * SECOND
        assert (edge - offset - 1) * rate * bits * 2 <= (2 * bits + 5) * SECOND
    trip, wait, _ = trial("lost_clocks", rate, bits, 50, 3)
    assert trip == CLOCK_LIMIT and wait is None


@pytest.mark.parametrize("bits", [16, 24, 32])
def test_async_cut_at_sign_can_create_full_scale_sample(bits):
    assert splice(-1, 0, bits, 0) == 0
    assert splice(-1, 0, bits, bits) == -1
    assert splice(-1, 0, bits, 1) == -(1 << (bits - 1))
    assert splice(0, -1, bits, 1) == (1 << (bits - 1)) - 1
    # WS changes before the next MSB in standard I2S. Switching a full
    # slot one bit early overwrites the previous right LSB.
    assert splice(-1, 0, bits, bits - 1) == -2


def test_lease_residual_requires_readback_and_bound_on_inflight_audio():
    s = Stream(1, 48000)
    p = Panel(s, "source")
    p.command(1, 1, True, False)
    p.renew("source", 1, 110000, 110000, True)
    for i in range(10):
        assert p.receive("source", s.encode(i, bytes(960)), 110000)
    assert p.render(115000, True, 240, 0)
    assert p.renew("source", 1, 116000, 118000, False)
    assert not p.renew("source", 1, 115999, 119000, True)
    assert not p.queue and p.render(120000, True, 240, 0) is None
    # No report on controller collapse leaves the previous lease outstanding.
    assert trial("loss_of_power", 48000, 64, 50, 3)[2] == LEASE_US * 1000


@pytest.mark.parametrize("rate,other", [(44100, 48000), (48000, 44100)])
@pytest.mark.parametrize("bad_slots", [(0, 0), (0, 64), (33, 31), (32, 31), (32, 32)])
def test_separate_clock_failures_and_reacquisition(rate, other, bad_slots):
    clock = ClockWatch(rate, 64)
    dt = round(SECOND / rate)
    for i in range(5):
        assert clock.boundary(i * dt, 32, 32) == (i == 4)
    wrong_rate = bad_slots == (32, 32)
    start = 4 * dt + (round(SECOND / other) if wrong_rate else dt)
    assert not clock.boundary(start, *bad_slots)
    assert clock.reason == ("rate" if wrong_rate else "geometry")
    for i in range(1, 5):
        assert clock.boundary(start + i * dt, 32, 32) == (i == 4)
    assert not clock.advance(start + 4 * dt + CLOCK_LIMIT)
    assert not clock.boundary(start + 5 * dt + CLOCK_LIMIT, 32, 32)


def test_full_study_is_explicitly_synthetic():
    result = study()
    assert "Synthetic" in result["scope"] and result["trials"] == 1800
    assert max(result["orderly_wait_bound_ns"].values()) < 25000
    faults = result["faults"]
    assert faults["heartbeat_high"]["max_trip_ns"] == 60 * MS
    assert faults["stale_pcm"]["max_trip_ns"] == PERIOD
    assert faults["reset"]["max_trip_ns"] == 0  # ideal detector, excludes hardware delays


def test_serial_logic_when_icarus_available(tmp_path):
    iv, vvp = shutil.which("iverilog"), shutil.which("vvp")
    if not (iv and vvp):
        pytest.skip("Icarus Verilog unavailable")
    src = Path(__file__).resolve().parents[1] / "tools/audio_sync/bypass"
    subprocess.run([iv, "-g2012", "-Wall", "-o", "simulation", str(src/"selector.sv"),
                    str(src/"tb.sv")], cwd=tmp_path, check=True)
    r = subprocess.run([vvp, "simulation"], cwd=tmp_path, check=True, text=True,
                       stdout=subprocess.PIPE)
    assert "planned=2880 async_positions=1440 mixed_frames=1410" in r.stdout
    assert "hybrid_words=1380 split_pairs=30" in r.stdout
