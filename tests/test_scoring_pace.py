import json
import sqlite3
import unittest
from pathlib import Path

from live_writer import _initialize
from scoring import DAY_SECONDS, ScoringRun


class ScoringPaceTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        _initialize(self.db)
        self.run_config = ScoringRun(1_800_000_000, Path("unused.json"), model_backend="openai-verified")
        self.start = self.run_config.starts_at

    def add_notes(self, week, count):
        when = self.start + week * 7 * DAY_SECONDS
        first_id = (int(when * 1000) - 1288834974657) << 22
        self.db.executemany("""
            INSERT INTO posts(post_id, phase, note_id, submit_started) VALUES (?, 'submitted', ?, ?)
            """, [(str(first_id + i), str(first_id + i), when) for i in range(count)])

    def test_weekly_shortfall_and_six_week_threshold(self):
        for week in range(5):
            self.add_notes(week, 35)
        self.add_notes(5, 18)
        now = self.start + 40 * DAY_SECONDS
        pace = self.run_config.pace(self.db, now)
        self.assertEqual(pace["week"], 6)
        self.assertEqual(pace["weeks_needed"], 1)
        self.assertEqual(pace["weekly_shortfall"], 17)
        self.assertEqual(pace["needed_per_day"], 9)
        self.assertEqual(pace["local_weekly_max"], 38)
        self.assertTrue(pace["weekly_target_reachable"])
        self.add_notes(6, 36)
        pace = self.run_config.pace(self.db, now + 7 * DAY_SECONDS)
        self.assertEqual(pace["weeks_needed"], 0)
        self.assertEqual(pace["weekly_shortfall"], 0)
        self.assertEqual(pace["needed_per_day"], 0)

    def test_rolling_releases_and_exclusive_deadline(self):
        now = self.start + 5.5 * DAY_SECONDS
        self.db.executemany("""
            INSERT INTO posts(post_id, phase, submit_started, model_backend) VALUES (?, ?, ?, 'xai-verified')
            """, [("missing", "submitted", None), ("early", "submitting", now - 0.75 * DAY_SECONDS),
                  ("exact", "submitted", now - 0.5 * DAY_SECONDS), ("unused", "skipped", now)])
        # Seven free slots and the early release can be used twice each.
        # The exact release allows only one use before the exclusive deadline.
        pace = self.run_config.pace(self.db, now)
        self.assertEqual(pace["local_weekly_max"], 17)
        self.assertFalse(pace["weekly_target_reachable"])
        lower_cap = ScoringRun(self.start, Path("unused.json"), publication_cap=2)
        self.assertEqual(lower_cap.pace(self.db, now)["local_weekly_max"], 1)

    def test_astra_cost_counts_retries_and_reserves_only_missing_reports(self):
        now = self.start + DAY_SECONDS
        self.db.executemany("""
            INSERT INTO posts(post_id, phase, research_started, model_backend, model_cost_ticks,
                              previous_research_started, previous_model_backend, previous_model_cost_ticks)
            VALUES (?, 'skipped', ?, ?, ?, ?, ?, ?)
            """, [("retry", now, "openai-verified", None, self.start, "openai-verified", 2_500_000_000),
                  ("mixed", now, "xai-verified", None, now - 1, "openai-verified", 0),
                  ("old", self.start - 1, "openai-verified", None, None, None, None)])
        pace = self.run_config.pace(self.db, now)
        self.assertEqual(pace["astra_attempts_24h"], 3)
        self.assertEqual(pace["astra_unreported_24h"], 1)
        self.assertEqual(pace["astra_estimated_usd_24h"], 2.25)
        self.assertEqual(pace["astra_skipped_posts_24h"], {"unknown": 1})
        self.db.execute("UPDATE posts SET outcome='no_verified_source' WHERE post_id='retry'")
        self.assertEqual(self.run_config.pace(self.db, now)["astra_skipped_posts_24h"], {"no_verified_source": 1})

    def test_no_current_week_outside_scoring(self):
        for now in (self.start - 1, self.run_config.ends_at):
            pace = self.run_config.pace(self.db, now)
            self.assertIsNone(pace["week"])
            self.assertIsNone(pace["weekly_shortfall"])
            self.assertIsNone(pace["local_weekly_max"])
            self.assertIsNone(pace["weekly_target_reachable"])
            self.assertEqual(pace["astra_estimated_usd_24h"], 0)
            json.dumps(pace, allow_nan=False)
