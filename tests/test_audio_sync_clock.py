"""Synthetic timing probes only. No wall clock, networking or audio hardware."""

from random import Random

import pytest

from tools.audio_sync.clock_sync import ClockSync


EPOCH = 4_500_000_000_000
STEP = 100_000


def main_time(t, ppm=0):
    return t - 8_123_000 + round((t-EPOCH)*ppm/1_000_000)


def probe(i, ppm=0, forward=800, reverse=800, shift=0, dwell=130):
    t1 = EPOCH + i*STEP
    # Model real elapsed time in panel units, stamp each endpoint locally.
    t2 = main_time(t1+forward, ppm) + shift
    t3 = main_time(t1+forward+dwell, ppm) + shift
    return t1, t2, t3, t1+forward+dwell+reverse


def test_warmup_sign_and_explicit_reset():
    sync = ClockSync()
    assert not sync.locked(EPOCH)
    assert sync.main_us(EPOCH) == EPOCH
    for i in range(8):
        stamps = probe(i, ppm=100)
        assert sync.observe(*stamps)
        assert sync.locked(stamps[-1]) == (i == 7)
    assert sync.rate_ppm == pytest.approx(100, abs=.01)
    assert sync.main_us(stamps[-1]) == pytest.approx(main_time(stamps[-1], 100), abs=1)
    sync.reset()
    assert (sync.accepted, sync.rejected, sync.rate_ppm) == (0, 0, 0)
    assert not sync.locked(stamps[-1])
    assert sync.observe(*probe(0))


@pytest.mark.parametrize("times", [
    (1, 2, 1, 5), (9, 3, 4, 8), (1, 9, 14, 3), (1, 1, 1, 1),
    (True, 3, 4, 5), (1, 3, 4.0, 5), (1, None, 3, 4), (-1, 2, 2, 5),
    (1, 3, 4, 2**64), (1, 13, 12_013, 23_001),
])
def test_invalid_stamp_sets(times):
    sync = ClockSync()
    assert not sync.observe(*times)
    assert (sync.accepted, sync.rejected) == (0, 1)


def test_rejections_do_not_refresh_or_shift_the_estimate():
    sync = ClockSync()
    for i in range(16):
        assert sync.observe(*probe(i))
    now = probe(15)[-1]
    estimate = sync.main_us(now)
    for bad in (probe(15), probe(13), probe(16, shift=-200_000),
                probe(17, forward=30000), probe(18, forward=4000, reverse=4000),
                probe(19, shift=2000), probe(20, shift=-1300)):
        assert not sync.observe(*bad)
    assert (sync.accepted, sync.rejected) == (16, 7)
    assert sync.main_us(now) == estimate
    assert sync.locked(now+999_999)
    assert not sync.locked(now+1_000_000)
    assert not sync.locked(now-1)


def test_new_fit_after_stale_outage_and_different_offset():
    sync = ClockSync()
    for i in range(16):
        assert sync.observe(*probe(i, -50))
    for i in range(700, 708):
        stamps = probe(i, 100, shift=20_000)
        assert sync.observe(*stamps)
        assert sync.locked(stamps[-1]) == (i == 707)
    assert sync.accepted == 24
    assert sync.rate_ppm == pytest.approx(100, abs=.01)
    assert abs(sync.main_us(stamps[-1]) - main_time(stamps[-1], 100) - 20_000) < 1


def test_bootstrap_outlier_excluded_from_lock():
    sync = ClockSync()
    assert sync.observe(*probe(0, shift=5000))
    for i in range(1, 9):
        assert sync.observe(*probe(i))
        assert sync.locked(probe(i)[-1]) == (i == 8)
    assert sync.main_us(EPOCH+STEP*8) == main_time(EPOCH+STEP*8)


@pytest.mark.parametrize("forward,reverse", [(3000, 1000), (700, 3100)])
def test_fixed_path_asymmetry_is_indistinguishable_from_offset(forward, reverse):
    sync = ClockSync()
    for i in range(30):
        stamps = probe(i, forward=forward, reverse=reverse)
        assert sync.observe(*stamps)
    now = stamps[-1]
    assert sync.locked(now)
    assert sync.main_us(now) - main_time(now) == (forward-reverse)/2


@pytest.mark.parametrize("ppm", [-100, -50, 50, 100])
def test_two_hours_with_100ms_probes_and_occasional_outliers(ppm):
    rng = Random(9836)
    sync = ClockSync()
    worst = 0
    rejected = 0
    for i in range(2*3600*10):
        high_rtt = i % 101 == 80
        spike = i % 137 == 56
        stamps = probe(i, ppm,
                       forward=18000 if high_rtt else rng.randint(500, 940),
                       reverse=rng.randint(500, 940),
                       shift=2500 if spike else 0, dwell=rng.randint(30, 250))
        assert sync.observe(*stamps) == (not high_rtt and not spike)
        rejected += high_rtt or spike
        if i >= 7:
            when = stamps[0]+95_000
            assert sync.locked(when)
            worst = max(worst, abs(sync.main_us(when)-main_time(when, ppm)))
    assert sync.rejected == rejected
    assert sync.accepted + sync.rejected == 72_000
    assert len(sync._samples) == sync.WINDOW
    assert worst < 800
    assert abs(sync.rate_ppm - ppm) < 20
