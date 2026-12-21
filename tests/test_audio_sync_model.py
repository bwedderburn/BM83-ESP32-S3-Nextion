"""Characterize the virtual audio and selector paths without opening a device."""
import pytest

from tools.audio_sync.model import BLOCK_US, HEADER, LEASE_US, Main, Panel, Stream
from tools.audio_sync.simulate import Case, run


def packet(s, seq):
    return s.encode(seq, seq.to_bytes(2, 'little') * s.block)


def ready(s, seqs=range(5), elapsed=100_000, **kwargs):
    p = Panel(s, "main", **kwargs)
    assert p.command(s.session, 1, True, False)
    now = s.start_us + elapsed
    assert p.renew("main", s.session, now, now, True)
    for i in seqs:
        assert p.receive("main", packet(s, i), now)
    return p


@pytest.mark.parametrize("rate", [44100, 48000])
@pytest.mark.parametrize("delay", [100, 120, 160])
@pytest.mark.parametrize("pipeline", [0, 2, 9])
def test_one_deadline_with_fifo_full_and_clocked_drain(rate, delay, pipeline):
    s = Stream(1, rate, delay, start_us=9_000_000_000)
    m = Main(s, pipeline)
    depth = delay // 10
    blocks = [bytes([i]) * (s.block * 8) for i in range(100)]
    for i, block in enumerate(blocks + [None] * depth):
        actual = m.capture(block, bytes(2 * s.block))
        if i < depth:
            assert actual is None
        else:
            assert actual == blocks[i - depth]
            assert s.start_us + i * BLOCK_US == s.due(i - depth)
    assert m.stats["local_frames"] == 100 * s.block
    assert m.stats["tx_full"] == 96
    assert m.stats["high_water"] == 4
    assert m.send(s.due(3)) is None
    assert m.stats["tx_expired"] == 4


def test_stranded_if_clock_stops_and_later_epoch_is_fresh():
    s = Stream(7, 44100)
    m = Main(s, 2)
    for i in range(22):
        m.capture(bytes(s.block * 8), bytes(s.block * 2))
    assert m.clock_loss() == s.delay_frames
    assert m.stats["local_frames"] == 10 * s.block
    assert m.send(230000) is None
    with pytest.raises(RuntimeError):
        m.capture(None, None)
    p = ready(s)
    assert p.render(115000, True, 220, 0)
    with pytest.raises(ValueError):
        p.start(Stream(7, 48000))
    new = Stream(8, 48000, start_us=9_000_000_000)
    p.start(new)
    now = new.start_us + 100000
    assert not p.queue and p.phase is None and p.gain == 0
    assert not p.renew("main", 7, now, now, True)
    assert not p.command(7, 2, False, False)
    assert not p.receive("main", packet(new, 0), now)
    assert p.renew("main", 8, now, now, True)
    assert not p.receive("main", packet(s, 0), now)
    for seq in range(5):
        assert p.receive("main", packet(new, seq), now)
    r = p.render(new.due(0) - p.lead_us, True, 240, 0)
    assert r.first == 0 and r.gain_start == 0 and r.gain_end > 0


def test_packet_window_reordering_bounds_and_consumer():
    s = Stream(3, 48000)
    p = ready(s, [1, 3, 0, 2, 4, 5], capacity=6)
    assert p.stats["reordered"] == 2 and p.stats["high_water"] == 6
    assert len(packet(s, 0)) == 1002
    assert not p.receive("main", packet(s, 2), 100000)
    assert not p.receive("main", packet(s, 6), 100000)
    assert not p.receive("main", packet(s, 10), 100000)
    assert not p.receive("main", packet(s, 0), 115000)
    assert all(p.stats[k] == 1 for k in ("duplicate", "future", "full", "late"))
    assert p.render(115000, True, 480, 0).blocks == (bytes(960),)
    assert p.render(125000, True, 240, 0).base == 480
    assert p.consumed == 0
    assert p.receive("main", packet(s, 6), 125000)


@pytest.mark.parametrize("field", range(10))
def test_wrong_header_is_rejected_before_copy(field):
    s = Stream(11, 44100)
    p = ready(s, [])
    raw = packet(s, 0)
    assert len(raw) == 924
    args = list(HEADER.unpack_from(raw))
    args[field] += 1
    for bad in (HEADER.pack(*args) + raw[HEADER.size:], raw[:-1], raw + b"x"):
        assert not p.receive("main", bad, 100000)
    assert not p.receive("other", raw, 100000)
    assert not p.queue


def test_no_incomplete_source_block_and_no_unbounded_lookahead():
    s = Stream(1, 48000)
    p = ready(s, [], elapsed=0)
    assert not p.receive("main", packet(s, 0), 0)
    assert not p.receive("main", packet(s, 10000), 10000)
    assert p.receive("main", packet(s, 0), 10000)
    assert p.render(15000, True, 240, 0) is None


def test_cannot_replay_or_extend_permission_from_arrival():
    s = Stream(1, 48000)
    p = ready(s)
    assert p.render(115000, True, 240, 0)
    assert not p.renew("other", 1, 115000, 116000, True)
    assert not p.renew("main", 1, 100000, 120000, True)
    assert not p.renew("main", 1, 130000, 120000, True)
    assert p.until == 100000 + LEASE_US
    assert p.render(120000, True, 240, 0)
    assert p.render(125000, True, 240, 0)
    # DMA plus the full next quantum (including drift) crosses expiry.
    assert p.render(130000, True, 240, 0) is None
    assert not p.queue and p.gain == 0 and p.stats["lease_expired"] == 1
    assert not p.renew("main", 1, 110000, 150000, True)
    assert p.renew("main", 1, 150000, 150100, True)
    assert p.render(151000, True, 240, 0) is None
    assert p.stats["lease_expired"] == 1


@pytest.mark.parametrize("enabled,muted", [(True, True), (False, False)])
def test_off_or_mute_wins_over_reconnect_and_duplicate_play(enabled, muted):
    s = Stream(1, 48000)
    p = ready(s)
    assert p.render(115000, True, 240, 0)
    assert not p.command(1, 1, False, True)
    assert p.phase == 240
    assert p.command(1, 2, enabled, muted)
    assert not p.command(1, 1, True, False)
    assert not p.command(1, 2, True, False)
    assert p.renew("main", 1, 120000, 121000, True)
    assert not p.receive("main", packet(s, 3), 122000)
    assert p.render(125000, True, 240, 0) is None
    assert not p.queue and p.stats["user_stop"] == 1


def test_direct_path_cancels_queued_audio_immediately():
    p = ready(Stream(1, 48000))
    assert p.render(115000, True, 240, 0)
    assert p.renew("main", 1, 115000, 119000, False)
    assert not p.queue and p.until == -1
    assert not p.renew("main", 1, 114000, 120000, True)
    assert p.render(120000, True, 240, 0) is None
    assert p.stats["direct"] == 1


def test_exact_boundary_fades_on_last_quantum_before_missing_audio():
    p = ready(Stream(1, 48000))
    for i in range(10):
        now = 115000 + i * 5000
        assert p.renew("main", 1, now, now, True)
        r = p.render(now, True, 240, 0)
        assert r.first == 240 * i
        assert (r.gain_end == 0) == (i == 9)
        assert r.gain_start or r.gain_end
    assert p.render(165000, True, 240, 0) is None
    assert p.stats["gap"] == 1


@pytest.mark.parametrize("locked,delta", [(False, 5000), (True, 6000)])
def test_loss_of_lock_and_phase_step_abort(locked, delta):
    p = ready(Stream(1, 48000))
    assert p.render(115000, True, 240, 0)
    assert p.render(115000 + delta, locked, 240, 0) is None
    assert p.stats["phase_jump" if locked else "unlocked"] == 1
    assert not p.queue and p.phase is None


@pytest.mark.parametrize("args", [(0, 48000, 120), (1, 32000, 120), (1, 44100, 180)])
def test_invalid_configuration(args):
    with pytest.raises(ValueError):
        Stream(*args)


@pytest.mark.parametrize("rate", [44100, 48000])
@pytest.mark.parametrize("ppm", [-100, -50, 50, 100])
def test_steady_jitter_with_duplicates_and_bad_probes(rate, ppm):
    row = run(Case("steady", rate=rate, ppm=ppm, seconds=12))
    assert row["skew_max_us"] < 1000
    assert row["panel_frames"] > 10 * rate
    assert row["panel"]["duplicate"] and row["panel"]["reordered"]
    assert row["clock_rejected"] >= 2
    assert len(row["transitions_us"]) == 1


@pytest.mark.parametrize("fault", [{"stall_ms": 5000}, {"outage_ms": 5000},
                                   {"missing_ms": 150}, {"outage_ms": 60}])
def test_interruption_local_progress_and_full_gain_recovery(fault):
    row = run(Case("fault", seconds=12, **fault))
    assert [state for _, state in row["transitions_us"]] == ["start", "mute", "start"]
    assert row["local_frames"] == row["source_frames"] - 5760
    assert row["queued_after_loss_us"] < LEASE_US
    assert 0 < row["rejoin_schedule_us"] < 1_000_000
    assert 200000 <= row["rejoin_full_gain_us"] - row["rejoin_schedule_us"] < 211000
    if "stall_ms" in fault:
        assert row["main"]["tx_expired"] == 4 and row["main"]["tx_full"] > 490


def test_contention_and_asymmetry_are_detectable_failures():
    bad = run(Case("busy", seconds=10, workload=True, delay_ms=160))
    good = run(Case("priority", seconds=10, workload=True, prioritized_feedback=True))
    biased = run(Case("asymmetry", seconds=10, asymmetry_us=2400))
    assert bad["panel"]["lease_expired"] > 10
    assert len(good["transitions_us"]) == 1
    assert biased["skew_max_us"] > 1000 and biased["panel_frames"] > 0
