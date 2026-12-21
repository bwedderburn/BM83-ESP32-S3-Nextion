"""Regression checks for the synthetic interruption matrix, no board or sockets."""
import unittest
from pathlib import Path

from tools.audio_sync.clock_sync import ClockSync
from tools.audio_sync.model import LEASE_US, Panel, Stream
from tools.audio_sync.recovery import (
    BACKOFF_MS, GRACE_MS, JOIN_TIMEOUT_MS, WINDOW_MS, distribution, new_epoch, study,
)


class RecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows = study()["rows"]
        cls.rates = [{r["case"]: r for r in rows if r["rate"] == rate}
                     for rate in (44100, 48000)]

    def test_policy_inputs_match_checked_in_sources(self):
        root = Path(__file__).resolve().parents[1]
        firmware = root / "firmware/crowpanel-remote"
        policy = (firmware / "include/network_recovery_policy.h").read_text(encoding="utf-8")
        config = (firmware / "src/network_setup.cpp").read_text(encoding="utf-8")
        speaker = (root / "tools/audio_sync/panel/panel_speaker.h").read_text(encoding="utf-8")
        self.assertIn(f"MAX_ATTEMPTS = {len(BACKOFF_MS)};", policy)
        a, b, c = BACKOFF_MS
        self.assertIn(f"attempts_ == 0 ? {a} : attempts_ == 1 ? {b} : {c};", policy)
        self.assertIn("PEER_STABLE_MS = 3000;", policy)
        self.assertIn("REARM_STABLE_MS = 30000;", policy)
        self.assertIn(f"CONNECT_TIMEOUT_MS = {JOIN_TIMEOUT_MS};", config)
        self.assertIn(f"GraceMs = {GRACE_MS};", speaker)

    def test_entire_main_timeline_and_current_output(self):
        for rows in self.rates:
            self.assertGreaterEqual(sum(r["dropouts"] for r in rows.values()), 10)
            self.assertGreaterEqual(sum(r["rejoins"] for r in rows.values()), 10)
            for row in rows.values():
                with self.subTest(row["case"], rate=row["rate"]):
                    self.assertEqual(row["main_verified_frames"], row["main"]["local_frames"])
                    self.assertEqual(row["source_frames"] - row["main_verified_frames"],
                                     row["rate"] * 120 // 1000)
                    self.assertLessEqual(row["main"]["high_water"], 4)
                    self.assertLessEqual(row["panel"].get("high_water", 0), 20)
                    self.assertLessEqual(row["max_model_time_error_us"], 1)
                    for run in row["runs"]:
                        self.assertGreaterEqual(run["locked_probes"], ClockSync.MIN_SAMPLES)
                        self.assertGreaterEqual(run["refill_blocks"], 5)
                        self.assertEqual(run["first_source_block"], (run["start_us"] - 120000) // 10000)
                    for event in row["events"]:
                        self.assertGreater(event["muted_us"], 0)
                        if event["censored"]:
                            self.assertIsNone(event["first_sync_us"])
                            self.assertIsNone(event["full_gain_us"])
                        else:
                            self.assertGreater(event["session"], event["old_session"])
                            self.assertEqual(event["session"] % 2**32, event["old_session"] % 2**32)
                            self.assertEqual(event["from_join_us"], 811667 + 100000 * event["missed_probes"])
                            self.assertEqual(event["full_gain_us"] - event["first_sync_us"], 200000)

    def test_ten_consecutive_offline_epochs_per_rate(self):
        for rows in self.rates:
            r = rows["ten_track_changes"]
            self.assertEqual((len(r["events"]), r["dropouts"], r["rejoins"]), (10, 10, 10))
            self.assertEqual(len({x["session"] for x in r["runs"]}), 11)
            self.assertEqual(r["panel"]["wrong_stream"], 20)
            self.assertEqual(r["panel"]["invalid_feedback"], 10)
            self.assertEqual(r["panel"]["command_replay"], 10)
            times = distribution(r["events"])
            self.assertEqual(times["first_sync_us"], {"min": 811667, "median": 861667, "p95": 1011667, "max": 1011667})
            self.assertEqual(times["full_gain_us"]["median"], 1061667)
            self.assertEqual(times["full_gain_us"]["max"], 1211667)
            self.assertEqual(times["muted_us"]["median"], 1633334)
            self.assertEqual(r["muted_us"], 28933340)
            for old, e, new in zip(r["runs"], r["events"], r["runs"][1:]):
                self.assertLess(old["full_gain_us"], e["loss_ms"] * 1000)
                self.assertTrue(e["loss_ms"] < e["track_change_ms"] < e["available_ms"])
                self.assertTrue(old["session"] < e["retired_offline_session"] < new["session"])
                self.assertEqual((old["session"], new["session"]), (e["old_session"], e["session"]))
                self.assertLess(old["first_tag"] * new["first_tag"], 0)
                self.assertEqual(abs(new["first_tag"]), new["first_source_block"] + 1)
                self.assertGreaterEqual(new["first_source_block"], e["available_ms"] // 10)
                self.assertEqual(new["start_us"] - old["stop_us"], e["muted_us"])

    def test_same_and_older_epochs_rejected(self):
        a, b, c = [Stream((i << 32) + 7, 48000) for i in (1, 2, 3)]
        p = Panel(a, "unit")
        self.assertFalse(new_epoch(p, a))
        self.assertTrue(new_epoch(p, b))
        self.assertFalse(new_epoch(p, a))
        self.assertIs(p.stream, b)
        self.assertTrue(new_epoch(p, c))

    def test_multiple_restarts_and_offline_track_change(self):
        for rows in self.rates:
            recurring = rows["recurrent_loss"]
            self.assertEqual((recurring["dropouts"], recurring["rejoins"]), (3, 3))
            self.assertEqual(len({r["session"] for r in recurring["runs"]}), 4)
            self.assertEqual(recurring["panel"]["wrong_stream"], 3)
            self.assertEqual(recurring["panel"]["invalid_feedback"], 3)
            track = rows["track_change_offline"]
            e = track["events"][0]
            self.assertTrue(e["old_session"] < e["retired_offline_session"] < e["session"])
            self.assertGreater(track["runs"][-1]["first_source_block"], e["track_change_ms"] // 10)
            self.assertEqual(track["panel"]["wrong_stream"], 2)
            self.assertEqual(rows["sender_stall"]["main"]["tx_expired"], 4)
            self.assertEqual(rows["sender_stall"]["main"]["tx_full"], 497)
            self.assertGreater(rows["audio_gap"]["events"][0]["tail_us"], LEASE_US)

    def test_sticky_permission_and_independent_lock_and_refill_gates(self):
        for rows in self.rates:
            for name in ("mute_sticky", "off_sticky", "ap_user_off", "ap_user_muted"):
                row = rows[name]
                self.assertEqual((row["user_stops"], row["rejoins"], row["dropouts"]), (1, 0, 0))
                self.assertFalse(any(a["kind"] == "extra" for a in row["events"][0]["attempts"]))
            self.assertEqual(rows["stale_session_only"]["events"][0]["blocked_by"], "same_session")
            for name in ("clock_fit_incomplete", "noncontiguous_refill"):
                row = rows[name]
                self.assertEqual(row["rejoins"], 0)
                enough = row["events"][0]["accepted_probes"] >= ClockSync.MIN_SAMPLES
                self.assertEqual(enough, name == "noncontiguous_refill")

    def test_watchdog_and_already_queued_output(self):
        for rows in self.rates:
            for name, lag in (("selector_timeout", 40), ("selector_veto", 0),
                              ("selector_veto_reported", 0)):
                row = rows[name]
                e = row["events"][0]
                self.assertEqual(e["direct_ms"] - e["loss_ms"], lag)
                self.assertEqual(e["delayed_again_ms"] - e["transport_ms"], 20)
                self.assertEqual(row["direct_frames"],
                                 (e["delayed_again_ms"] - e["direct_ms"]) * row["rate"] // 1000)
                self.assertEqual(e["direct_overlap_us"], 8333 if name.endswith("reported") else 28333)
                self.assertLess(e["direct_overlap_us"], LEASE_US)

    def test_ap_exhaustion_and_bounded_extension(self):
        for rows in self.rates:
            for prefix, stop in (("ap_long", 155000), ("boot_ap_absent", 175000)):
                current = rows[prefix + "_current"]["events"][0]
                self.assertEqual(current["attempts"][-1]["end_ms"] - current["loss_ms"], stop)
                self.assertEqual(current["blocked_by"], "attempts_exhausted")
                proposed = rows[prefix + "_proposal"]["events"][0]
                self.assertEqual(proposed["attempts"][:-1], current["attempts"])
                self.assertTrue(proposed["attempts"][-1]["joined"])
                self.assertEqual(proposed["first_sync_us"], (stop + 61000 - 190000) * 1000 + 811667)
            extra = rows["ap_second_extra_attempt"]["events"][0]["attempts"]
            self.assertEqual([a["kind"] for a in extra[-2:]], ["extra", "extra"])
            self.assertFalse(extra[-2]["joined"])
            self.assertTrue(extra[-1]["joined"])
            cap = rows["ap_still_absent_at_cap"]["events"][0]
            self.assertEqual(cap["attempts"][-1]["end_ms"] - cap["loss_ms"], WINDOW_MS)
            self.assertEqual(cap["blocked_by"], "extension_budget_exhausted")
            self.assertEqual(rows["boot_no_prior_association"]["rejoins"], 0)
            self.assertEqual(rows["ap_no_peer"]["events"][0]["attempts"], [])

    def test_idle_battery_requires_awake_window_or_boot(self):
        for rows in self.rates:
            grace = rows["battery_idle_grace"]["events"][0]
            self.assertGreater(grace["idle_at_loss_ms"], 600000)
            self.assertEqual(grace["sleep_ms"] - grace["loss_ms"], GRACE_MS)
            self.assertEqual(grace["blocked_by"], "sleep_requires_BOOT")
            self.assertTrue(all(a["end_ms"] < grace["sleep_ms"] for a in grace["attempts"]))
            extended = rows["battery_extended_awake"]["events"][0]
            self.assertNotIn("sleep_ms", extended)
            self.assertLess(extended["transport_ms"] - extended["loss_ms"], extended["hold_ms"])
            self.assertEqual(extended["first_sync_us"],
                             rows["ap_long_proposal"]["events"][0]["first_sync_us"])


if __name__ == "__main__":
    unittest.main()
