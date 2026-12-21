"""Deterministic offline scheduling checks. No third-party packages required."""

import csv
import tempfile
import unittest
from pathlib import Path

from tools.audio_sync import soak
from tools.audio_sync.simulate import Case, run


class TestSoak(unittest.TestCase):
    def test_timing_budget_is_separate_from_continuity(self):
        self.assertIsNone(soak.budget(None, 100))
        self.assertTrue(soak.budget(850, 150)["inside_target"])
        self.assertFalse(soak.budget(850.001, 150)["inside_target"])
        self.assertEqual(soak.distribution(range(1, 101)),
                         {"p50": 50, "p95": 95, "p99": 99, "worst": 100})
        for case in [Case("normal", 44100, -100, seconds=7), Case("normal", seconds=7)]:
            result, rows = soak.trace(soak.Trial(case))
            original = run(case)
            self.assertEqual(result["main_frames"], original["local_frames"])
            self.assertEqual(result["absolute_error_us"]["worst"], original["skew_max_us"])
            self.assertEqual(result["post_start_interruptions"], 0)
            self.assertEqual(rows[0][4], "startup")
            self.assertEqual(rows[0][-1], result["startup_us"])
            for second, stamp, error, muted, _, peak, duration in rows:
                self.assertEqual(stamp // 1_000_000, second)
                self.assertLessEqual(abs(error), peak)
                self.assertFalse(muted)
                if second:
                    self.assertEqual(duration, 0)
            self.assertEqual(soak.trace(soak.Trial(case)), (result, rows))

    def test_control_and_feedback_priority(self):
        def busy(priority, cycle=False):
            return soak.trace(soak.Trial(Case("busy", seconds=8, workload=True,
                                              prioritized_feedback=priority), control_cycle=cycle))[0]
        protected = busy(True)
        self.assertEqual(protected["post_start_interruptions"], 0)
        self.assertGreater(protected["controls"]["applied"], 0)
        self.assertEqual(protected["controls"]["applied"], protected["panel_stats"]["command_replay"])
        starved = busy(False)
        self.assertGreater(starved["post_start_interruptions"], 0)
        self.assertTrue(starved["budget"]["inside_target"])
        self.assertIsNone(starved["continuous_markers"])
        self.assertEqual(starved["main_frames"], protected["main_frames"])
        self.assertEqual(busy(True, True)["panel_stats"]["user_stop"], 2)

    def test_faults_keep_missing_observations_blank(self):
        for fault in (dict(outage_ms=5000), dict(stall_ms=5000)):
            trial = soak.Trial(Case("fault", seconds=11, **fault))
            with tempfile.TemporaryDirectory() as folder:
                result = soak._write((Path(folder), trial))
                with (Path(folder) / result["csv"]).open(encoding="ascii", newline="") as f:
                    rows = list(csv.DictReader(f))
            self.assertEqual(result["post_start_interruptions"], 1)
            self.assertEqual(result["panel_stats"]["starts"], 2)
            self.assertEqual(rows[4]["error_us"], "")
            self.assertEqual(rows[4]["peak_abs_us"], "")
            self.assertEqual(float(rows[4]["muted_us"]), 1_000_000)
            self.assertEqual(rows[-1]["muted"], "0")
            self.assertAlmostEqual(sum(float(r["muted_us"]) for r in rows) +
                                   result["audible_us"], 11_000_000, places=2)
            if "stall_ms" in fault:
                self.assertEqual(result["main_stats"]["tx_full"], 497)

    def test_clock_asymmetry_drift_and_calibration_sign(self):
        skew, rows = soak.trace(soak.Trial(Case("skew", asymmetry_us=2400, seconds=8)))
        self.assertFalse(skew["budget"]["inside_target"])
        self.assertLess(rows[-1][2], -1000)
        drift, _ = soak.trace(soak.Trial(Case("drift", ppm=850, seconds=12)))
        self.assertGreater(drift["post_start_interruptions"], 0)
        base = Case("reference", seconds=65)
        raw, _ = soak.trace(soak.Trial(base, path_us=1600))
        fixed, _ = soak.trace(soak.Trial(base, path_us=1600, correction_us=1500))
        self.assertFalse(raw["budget"]["inside_target"])
        self.assertTrue(fixed["budget"]["inside_target"])
        self.assertEqual(raw["continuous_markers"]["endpoint_drift_ppm"],
                         fixed["continuous_markers"]["endpoint_drift_ppm"])
        self.assertEqual(fixed["continuous_60s_windows"], 4)
        self.assertAlmostEqual(raw["signed_range_us"][0] - fixed["signed_range_us"][0], 1500)
