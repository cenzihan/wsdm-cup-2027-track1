import json
import sqlite3
import subprocess
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import live_writer
from cnapi.get_api_eligible_posts import (
    _fetch_posts_eligible_for_notes,
    _parse_posts_eligible_response,
    get_posts_eligible_for_notes,
)
from cnapi.xurl_util import run_xurl
from data_models import Media, NoteResult, Post, PostWithContext, ProposedMisleadingNote
from scoring import DAY_SECONDS, ScoringRun


def candidate(post_id="100", impressions=0):
    return PostWithContext(post=Post(post_id=post_id, author_id="1", text="The deadline is June 5.",
                                     created_at=datetime.now(UTC), impressions=impressions, media=[]))


class LiveWriterTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute(
            "CREATE TABLE posts (post_id TEXT PRIMARY KEY, phase TEXT NOT NULL, "
            "research_started REAL, note_id TEXT, rating_status TEXT, rating_details TEXT)"
        )
        live_writer._initialize(self.db)

    def test_astra_separates_research_but_shares_the_publication_cap_and_deduplication(self):
        scoring = ScoringRun(0, Path("unused.json"), model_backend="openai-verified")
        with self.db:
            self.db.execute("""
                INSERT INTO posts (post_id, phase, research_started, submit_started)
                VALUES ('legacy', 'submitted', 101, 102)
            """)
            self.db.execute("""
                INSERT INTO posts (post_id, phase, research_started, model_backend,
                                   previous_research_started, previous_model_backend)
                VALUES ('retry', 'skipped', 130, 'openai-verified', 100, 'xai-verified')
            """)
        with patch.object(ScoringRun, "grant_hold", return_value=None), patch("live_writer.time.time", return_value=200):
            def reserve(key, cap):
                return live_writer._reserve(self.db, key, 2, None, rolling=True, scoring=scoring, submissions_per_day=cap)
            self.assertFalse(reserve("legacy", 2))
            self.assertFalse(reserve("new", 1))
            self.assertTrue(reserve("new", 2))
            self.assertFalse(reserve("extra", 2))
            self.assertEqual(live_writer._usage(self.db, window_start=0, research_since=0, scoring=scoring), (2, 2, 4))

    def test_requested_backlog_requires_a_lead_after_24_hours_and_keeps_gates(self):
        scoring = ScoringRun(datetime(2026, 12, 12, tzinfo=UTC).timestamp(), Path("unused.json"),
                             model_backend="openai-verified")
        recent, linked, quiet, stale, sensitive, seen = [candidate(str(i)) for i in range(6)]
        for item, hours in zip([recent, linked, quiet, stale, sensitive, seen], [19, 29, 30, 40, 10, 16], strict=True):
            item.post.created_at -= timedelta(hours=hours)
            item.note_request_suggestions = [{"suggestion": "Check the announcement."}]
        for item in (linked, stale):
            item.suggested_source_links_with_counts = [{"url": "https://example.org", "count": "1"}]
        sensitive.post.possibly_sensitive = True
        with self.db:
            self.db.execute("INSERT INTO run VALUES (1)")
            self.db.execute("INSERT INTO posts(post_id,phase) VALUES ('5','submitting')")
        with (
            patch.object(ScoringRun, "grant_hold", return_value=None),
            patch("live_writer.time.time", return_value=scoring.starts_at + DAY_SECONDS),
            patch("live_writer._remaining_write_quota", return_value=10),
            patch("live_writer.get_posts_eligible_for_notes", return_value=[recent, linked, quiet, stale, sensitive, seen]),
            patch("live_writer._process", return_value=False) as process,
        ):
            live_writer._poll(self.db, 100, 10, None, rolling=True, scoring=scoring, report_status=False)
            self.assertEqual({call.args[1].post.post_id for call in process.call_args_list}, {"0", "1"})
            self.assertTrue(all(call.kwargs["evaluate"] for call in process.call_args_list))
            process.reset_mock()
            live_writer._poll(self.db, 100, 10, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_not_called()

    def test_astra_can_research_a_recent_unresolved_legacy_claim_with_leads_once(self):
        scoring = ScoringRun(datetime(2026, 12, 12, tzinfo=UTC).timestamp(), Path("unused.json"),
                             model_backend="openai-verified")
        now = scoring.starts_at + DAY_SECONDS
        items = [candidate(str(i)) for i in range(6)]
        for item in items[:-1]:
            item.note_request_suggestions = [{"suggestion": "Use the primary record"}]
        with self.db:
            self.db.execute("INSERT INTO run VALUES (1)")
            self.db.executemany("""
                INSERT INTO posts (post_id, phase, outcome, research_started, model_backend,
                                   claim_opinion_score, submit_started, model_cost_ticks)
                VALUES (?, 'skipped', ?, ?, ?, ?, ?, 25)
            """, [(str(i), reason, now - 1800, backend, score, submitted)
                  for i, (reason, backend, score, submitted) in enumerate([
                      ("no_verified_source", None, None, None),
                      ("research_inconclusive", "openai-verified", None, None),
                      ("no_verified_source", None, -0.1, None),
                      ("no_verified_source", None, None, now - 100),
                      ("no_material_correction", None, None, None),
                      ("no_independent_corroboration", "xai-verified", None, None),
                  ])])
        with (
            patch.object(ScoringRun, "grant_hold", return_value=None),
            patch("live_writer.time.time", return_value=now),
            patch("live_writer._remaining_write_quota", return_value=10),
            patch("live_writer.get_posts_eligible_for_notes", return_value=items),
            patch("live_writer._process", return_value=False) as process,
        ):
            live_writer._poll(self.db, 100, 10, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_called_once_with(self.db, items[0], max_age_seconds=8 * 3600, cutoff=None, evaluate=True)
            row = self.db.execute("""
                SELECT model_backend, previous_model_cost_ticks, previous_research_started FROM posts WHERE post_id='0'
            """).fetchone()
            self.assertEqual(row, ("openai-verified", 25, now - 1800))
            self.db.execute("UPDATE posts SET phase='skipped' WHERE post_id='0'")
            self.db.commit()
            self.assertFalse(live_writer._reserve(self.db, "0", 10, None, scoring=scoring, retry_with_astra=True))

    def test_rolling_research_reopens_without_erasing_old_attempts(self):
        with self.db:
            self.db.execute("INSERT INTO posts (post_id, phase, research_started) VALUES ('old', 'skipped', 100)")
        with patch("live_writer.time.time", return_value=86_501):
            self.assertFalse(live_writer._reserve(self.db, "legacy", 1, 3))
            self.assertTrue(live_writer._reserve(self.db, "young", 1, 3, rolling=True))
            self.assertFalse(live_writer._reserve(self.db, "another", 1, 3, rolling=True))
            self.assertEqual(self.db.execute("SELECT COUNT(research_started) FROM posts").fetchone(), (2,))

    def test_ambiguous_submission_is_never_retried(self):
        self.assertTrue(live_writer._reserve(self.db, "100", 8, 3))
        result = NoteResult(note=ProposedMisleadingNote(post_id="100", note_text="Note", misleading_tags=[]))
        with (
            patch("live_writer.research_post_and_write_note", return_value=result),
            patch("live_writer.submit_note", side_effect=OSError) as submit,
        ):
            live_writer._process(self.db, candidate())
        submit.assert_called_once_with(result.note, test_mode=False)
        self.assertFalse(live_writer._reserve(self.db, "100", 8, 3))
        self.assertFalse(live_writer._reserve(self.db, "101", 8, 3, submissions_per_day=1))
        self.assertEqual(self.db.execute("SELECT phase, outcome FROM posts").fetchone(),
                         ("submitting", "submission_unconfirmed"))

    def test_rolling_publication_slots_and_lifetime_cap(self):
        with self.db:
            self.db.execute("INSERT INTO posts (post_id, phase, submit_started) VALUES ('old', 'submitted', 100)")
        with patch("live_writer.time.time", return_value=86_501):
            self.assertFalse(live_writer._reserve(self.db, "new", 8, 1, submissions_per_day=1))
            self.assertTrue(live_writer._reserve(self.db, "new", 8, 3, submissions_per_day=1))

    def test_poll_skips_feed_until_rolling_capacity_reopens(self):
        with self.db:
            self.db.execute("""
                INSERT INTO posts (post_id, phase, research_started, submit_started)
                VALUES ('old', 'submitted', 99, 100)
                """)
        with (
            patch("live_writer.get_posts_eligible_for_notes", return_value=[]) as feed,
            patch("live_writer.time.time", side_effect=[200, 201, DAY_SECONDS + 101, DAY_SECONDS + 101]),
        ):
            live_writer._poll(self.db, 100, 1, None, rolling=True, submissions_per_day=2)
            live_writer._poll(self.db, 100, 2, None, rolling=True, submissions_per_day=1)
            feed.assert_not_called()
            live_writer._poll(self.db, 100, 1, None, rolling=True, submissions_per_day=1)
            feed.assert_called_once_with(max_results=100, test_mode=False, pages=1)

    def test_feed_failure_does_not_repeat_a_successful_note_sync(self):
        with (
            TemporaryDirectory() as state_dir,
            patch.dict("os.environ", {"LOCALAPPDATA": state_dir}),
            patch("live_writer._sync_status") as sync,
            patch("live_writer.get_posts_eligible_for_notes", side_effect=[OSError, [], []]) as feed,
            patch("live_writer.time.monotonic", side_effect=[0, 1, 61, 601, 602]),
            patch("live_writer.time.sleep", side_effect=[None, None, KeyboardInterrupt]),
            self.assertRaises(KeyboardInterrupt),
        ):
            live_writer.run_live(size=100, interval=60, research_limit=5, submission_limit=None)
        self.assertEqual(sync.call_count, 2)
        self.assertEqual(feed.call_count, 3)

    def test_scoring_does_not_research_without_x_write_quota(self):
        scoring = ScoringRun(datetime(2026, 12, 12, tzinfo=UTC).timestamp(), Path("unused.json"))
        with self.db:
            self.db.execute("INSERT INTO run VALUES (1)")
        with (
            patch.object(ScoringRun, "grant_hold", return_value=None),
            patch("live_writer.time.time", return_value=scoring.starts_at + 1),
            patch("live_writer._remaining_write_quota", return_value=0) as quota,
            patch("live_writer.get_posts_eligible_for_notes", return_value=[candidate()]),
            patch("live_writer._process") as process,
        ):
            live_writer._poll(self.db, 100, 5, None, rolling=True, scoring=scoring)
        quota.assert_called_once()
        process.assert_not_called()

    def test_empty_scoring_feed_does_not_query_write_quota(self):
        scoring = ScoringRun(datetime(2026, 12, 12, tzinfo=UTC).timestamp(), Path("unused.json"))
        with self.db:
            self.db.execute("INSERT INTO run VALUES (1)")
        with (
            patch.object(ScoringRun, "grant_hold", return_value=None),
            patch("live_writer.time.time", return_value=scoring.starts_at + 1),
            patch("live_writer.get_posts_eligible_for_notes", return_value=[]),
            patch("live_writer._remaining_write_quota") as quota,
        ):
            live_writer._poll(self.db, 100, 5, None, rolling=True, scoring=scoring, report_status=False)
        quota.assert_not_called()

    def test_weekly_pace_does_not_cap_an_active_day(self):
        scoring = ScoringRun(datetime(2026, 12, 12, tzinfo=UTC).timestamp(), Path("unused.json"))
        now = scoring.starts_at + DAY_SECONDS
        with self.db:
            self.db.execute("INSERT INTO run VALUES (1)")
            self.db.executemany("INSERT INTO posts (post_id, phase, submit_started) VALUES (?, 'submitted', ?)",
                                [(str(index), now - 60) for index in range(6)])
        item = candidate()
        with (
            patch.object(ScoringRun, "grant_hold", return_value=None),
            patch("live_writer.time.time", return_value=now),
            patch("live_writer._remaining_write_quota", return_value=4),
            patch("live_writer.get_posts_eligible_for_notes", return_value=[item]),
            patch("live_writer._process", return_value=True) as process,
        ):
            live_writer._poll(self.db, 100, 5, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_called_once_with(self.db, item, max_age_seconds=8 * 3600, cutoff=None, evaluate=True)

    def test_scoring_counts_an_uncertain_write_against_the_current_x_quota(self):
        scoring = ScoringRun(datetime(2026, 12, 12, tzinfo=UTC).timestamp(), Path("unused.json"))
        with self.db:
            self.db.execute("INSERT INTO run VALUES (1)")
        with (
            patch.object(ScoringRun, "grant_hold", return_value=None),
            patch("live_writer.time.time", return_value=scoring.starts_at + 1),
            patch("live_writer._remaining_write_quota", return_value=1),
            patch("live_writer.get_posts_eligible_for_notes", return_value=[candidate("100"), candidate("200")]),
            patch("live_writer._process", return_value=True) as process,
        ):
            live_writer._poll(self.db, 100, 5, None, rolling=True, scoring=scoring, report_status=False)
        process.assert_called_once()
        self.assertTrue(process.call_args.kwargs["evaluate"])

    def test_scoring_checks_active_older_posts_with_source_leads_only_after_new_posts(self):
        scoring = ScoringRun(datetime(2026, 12, 12, tzinfo=UTC).timestamp(), Path("unused.json"))
        fresh, active, slow, unsourced, stale = [candidate(str(post_id)) for post_id in range(5)]
        for item in (active, slow, unsourced, stale):
            item.post.created_at -= timedelta(hours=13 if item is stale else 10)
            if item is not unsourced:
                item.suggested_source_links_with_counts = [{"url": "https://example.org/record", "count": 1}]
        growth = {"1": 650, "2": 50, "3": 700, "4": 999}
        with self.db:
            self.db.execute("INSERT INTO run VALUES (1)")
        with (
            patch.object(ScoringRun, "grant_hold", return_value=None),
            patch("live_writer.time.time", return_value=scoring.starts_at + DAY_SECONDS),
            patch("live_writer._remaining_write_quota", return_value=10),
            patch("live_writer.get_posts_eligible_for_notes", return_value=[fresh, active, slow, unsourced, stale]),
            patch("live_writer._feed_growth", return_value=growth),
            patch("live_writer._process", return_value=False) as process,
        ):
            live_writer._poll(self.db, 100, 10, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_called_once_with(self.db, fresh, max_age_seconds=8 * 3600, cutoff=None, evaluate=True)
            process.reset_mock()
            live_writer._poll(self.db, 100, 10, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_called_once_with(self.db, active, max_age_seconds=12 * 3600, cutoff=None, evaluate=True)

    def test_requested_older_posts_need_recent_growth_and_still_require_evaluation(self):
        scoring = ScoringRun(datetime(2026, 12, 12, tzinfo=UTC).timestamp(), Path("unused.json"))
        requested, slow, unrequested, older, quiet, stale = [candidate(str(post_id)) for post_id in range(6)]
        for item, age in zip((requested, slow, unrequested, older, quiet, stale), (16, 16, 31, 25, 25, 37), strict=True):
            item.post.created_at -= timedelta(hours=age)
            if item is not unrequested:
                item.note_request_suggestions = [{"suggestion": "Check the governing record."}]
        growth = {"0": 300, "1": 299, "2": 7000, "3": 1000, "4": 999, "5": 15000}
        with self.db:
            self.db.execute("INSERT INTO run VALUES (1)")
        with (
            patch.object(ScoringRun, "grant_hold", return_value=None),
            patch("live_writer.time.time", return_value=scoring.starts_at + DAY_SECONDS),
            patch("live_writer._remaining_write_quota", return_value=10),
            patch("live_writer.get_posts_eligible_for_notes", return_value=[requested, slow, unrequested, older, quiet, stale]),
            patch("live_writer._feed_growth", return_value=growth),
            patch("live_writer._process", return_value=False) as process,
        ):
            live_writer._poll(self.db, 100, 10, None, rolling=True, scoring=scoring, report_status=False)
            self.assertEqual([call.args[1] for call in process.call_args_list], [requested, older])
            self.assertEqual([call.kwargs for call in process.call_args_list], [
                {"max_age_seconds": 18 * 3600, "cutoff": None, "evaluate": True},
                {"max_age_seconds": 36 * 3600, "cutoff": None, "evaluate": True},
            ])

    def test_active_older_posts_without_explicit_leads_can_be_researched_before_24_hours(self):
        scoring = ScoringRun(datetime(2026, 12, 12, tzinfo=UTC).timestamp(), Path("unused.json"))
        active, slow, stale = [candidate(str(post_id)) for post_id in range(3)]
        for item, age in zip((active, slow, stale), (23, 23, 25), strict=True):
            item.post.created_at -= timedelta(hours=age)
        with self.db:
            self.db.execute("INSERT INTO run VALUES (1)")
        with (
            patch.object(ScoringRun, "grant_hold", return_value=None),
            patch("live_writer.time.time", return_value=scoring.starts_at + DAY_SECONDS),
            patch("live_writer._remaining_write_quota", return_value=10),
            patch("live_writer.get_posts_eligible_for_notes", return_value=[active, slow, stale]),
            patch("live_writer._feed_growth", return_value={"0": 1000, "1": 999, "2": 10000}),
            patch("live_writer._process", return_value=False) as process,
        ):
            live_writer._poll(self.db, 100, 10, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_called_once_with(self.db, active, max_age_seconds=24 * 3600, cutoff=None, evaluate=True)

    def test_recent_video_evidence_failure_can_retry_once_with_a_preview(self):
        scoring = ScoringRun(datetime(2026, 12, 12, tzinfo=UTC).timestamp(), Path("unused.json"))
        now = scoring.starts_at + DAY_SECONDS
        retry, rejected, unresolved, fresh = [candidate(str(post_id)) for post_id in range(4)]
        for item in (retry, rejected, unresolved):
            item.post.media = [Media(media_type="video", media_key="video-key",
                                    preview_image_url="https://pbs.twimg.com/amplify_video_thumb/123/img/preview.jpg")]
        with self.db:
            self.db.execute("INSERT INTO run VALUES (1)")
            self.db.executemany("""
                INSERT INTO posts (post_id, phase, outcome, media_input, research_started, model_cost_ticks)
                VALUES (?, ?, ?, 'video_unavailable', ?, 10)
                """, [("0", "skipped", "no_verified_source", now - 30),
                      ("1", "skipped", "claim_opinion_nonpositive", now - 30),
                      ("2", "submission_unresolved", "no_verified_source", now - 30)])
        with (
            patch.object(ScoringRun, "grant_hold", return_value=None),
            patch("live_writer.time.time", return_value=now),
            patch("live_writer._remaining_write_quota", return_value=10),
            patch("live_writer.get_posts_eligible_for_notes", return_value=[retry, rejected, unresolved, fresh]),
            patch("live_writer._process", return_value=False) as process,
        ):
            live_writer._poll(self.db, 100, 5, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_called_once_with(self.db, fresh, max_age_seconds=8 * 3600, cutoff=None, evaluate=True)
            process.reset_mock()
            live_writer._poll(self.db, 100, 5, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_called_once_with(self.db, retry, max_age_seconds=8 * 3600, cutoff=None, evaluate=True)
            self.assertEqual(live_writer._usage(self.db, window_start=now - 60, research_since=now)[::2], (5, 2))
            self.assertEqual(self.db.execute("""
                SELECT research_started, model_cost_ticks, previous_research_started, previous_model_cost_ticks
                FROM posts WHERE post_id='0'
                """).fetchone(), (now, None, now - 30, 10))
            with self.db:
                self.db.execute("UPDATE posts SET phase='skipped' WHERE post_id='0'")
            process.reset_mock()
            live_writer._poll(self.db, 100, 6, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_not_called()

    def test_delayed_evidence_search_waits_and_keeps_capacity_for_fresh_posts(self):
        scoring = ScoringRun(datetime(2026, 12, 12, tzinfo=UTC).timestamp(), Path("unused.json"),
                             model_backend="openai-verified")
        now = scoring.starts_at + DAY_SECONDS
        items = [candidate(str(i)) for i in range(6)]
        for item in items:
            item.note_request_suggestions = [{"suggestion": "Check the published record."}]
        with self.db:
            self.db.execute("INSERT INTO run VALUES (1)")
            self.db.executemany("""
                INSERT INTO posts(post_id,phase,model_backend,research_started,outcome,research_leads,claim_opinion_score)
                VALUES (?, 'skipped','openai-verified',?,?,?,?)
                """, [(str(i), now - delay, outcome,
                       json.dumps(sorted(live_writer.research_lead_keys(items[i]))), score)
                      for i, (delay, outcome, score) in enumerate([
                          (7201, "no_verified_source", None), (7199, "no_verified_source", None),
                          (601, "token_count_interrupted", None), (599, "token_count_interrupted", None),
                          (7201, "research_error", None), (7201, "no_independent_corroboration", -0.1)])])
        with (
            patch.object(ScoringRun, "grant_hold", return_value=None),
            patch("live_writer.time.time", return_value=now),
            patch("live_writer._remaining_write_quota", return_value=10),
            patch("live_writer.get_posts_eligible_for_notes", return_value=items),
            patch("live_writer._process", return_value=False) as process,
        ):
            live_writer._poll(self.db, 100, 26, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_not_called()
            for _ in range(3):
                live_writer._poll(self.db, 100, 50, None, rolling=True, scoring=scoring, report_status=False)
            self.assertEqual(process.call_count, 2)
            self.assertEqual({c.args[1].post.post_id for c in process.call_args_list}, {"0", "2"})

    def test_new_research_lead_reopens_only_one_evidence_failure(self):
        scoring = ScoringRun(datetime(2026, 12, 12, tzinfo=UTC).timestamp(), Path("unused.json"))
        now = scoring.starts_at + DAY_SECONDS
        post, rejected, legacy = [candidate(str(post_id)) for post_id in range(3)]
        post.suggested_source_links_with_counts = [{"url": "https://example.org/first", "count": 1}]
        with self.db:
            self.db.execute("INSERT INTO run VALUES (1)")
            self.db.executemany("""
                INSERT INTO posts (post_id, phase, outcome, research_started, research_leads)
                VALUES (?, 'skipped', ?, ?, ?)
                """, [("1", "claim_opinion_nonpositive", now - 60, "[]"),
                      ("2", "no_verified_source", now - 60, None)])
        with (
            patch.object(ScoringRun, "grant_hold", return_value=None),
            patch("live_writer.time.time", return_value=now),
            patch("live_writer._remaining_write_quota", return_value=10),
            patch("live_writer.get_posts_eligible_for_notes", return_value=[post, rejected, legacy]),
            patch("live_writer._process", return_value=False) as process,
        ):
            live_writer._poll(self.db, 100, 8, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_called_once_with(self.db, post, max_age_seconds=8 * 3600, cutoff=None, evaluate=True)
            with self.db:
                self.db.execute("""
                    UPDATE posts SET phase='skipped', outcome='no_verified_source', model_cost_ticks=12
                    WHERE post_id='0'
                    """)
            process.reset_mock()
            post.suggested_source_links_with_counts[0]["count"] = 4
            rejected.note_request_suggestions = [{"suggestion": "Read the newly published public record."}]
            live_writer._poll(self.db, 100, 8, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_not_called()
            self.assertEqual(self.db.execute("SELECT research_leads FROM posts WHERE post_id='2'").fetchone(), ("[]",))

            post.suggested_source_links_with_counts.append({"url": "https://example.org/new-record", "count": 1})
            live_writer._poll(self.db, 100, 8, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_called_once_with(self.db, post, max_age_seconds=8 * 3600, cutoff=None, evaluate=True)
            self.assertEqual(self.db.execute("""
                SELECT previous_research_started, previous_model_cost_ticks, model_cost_ticks
                FROM posts WHERE post_id='0'
                """).fetchone(), (now, 12, None))

            with self.db:
                self.db.execute("UPDATE posts SET phase='skipped' WHERE post_id='0'")
            process.reset_mock()
            post.note_request_suggestions = [{"suggestion": "The original record was updated."}]
            live_writer._poll(self.db, 100, 8, None, rolling=True, scoring=scoring, report_status=False)
            process.assert_not_called()

    def test_scoring_stops_before_evaluation_when_review_or_evidence_is_missing(self):
        for i, (status, count) in enumerate(((None, 1), ("unavailable", 1), ("unusable_revision", 1), ("kept", 0))):
            key = str(100 + i)
            self.assertTrue(live_writer._reserve(self.db, key, 8, None))
            result = NoteResult(note=ProposedMisleadingNote(post_id=key, note_text="Draft", misleading_tags=[]),
                                draft_review=status, evidence_count=count)
            with (
                self.subTest(status=status),
                patch("live_writer.research_post_and_write_note", return_value=result),
                patch("live_writer._claim_opinion_score") as score,
                patch("live_writer.submit_note") as publish,
            ):
                self.assertFalse(live_writer._process(self.db, candidate(key), evaluate=True))
                score.assert_not_called()
                publish.assert_not_called()
                row = self.db.execute("SELECT phase, outcome FROM posts WHERE post_id=?", (key,)).fetchone()
                self.assertEqual(row, ("skipped", "draft_review_incomplete" if count else "missing_verified_evidence"))

    def test_scoring_records_a_nonpositive_evaluation_without_publishing(self):
        self.assertTrue(live_writer._reserve(self.db, "100", 8, None))
        post = candidate()
        result = NoteResult(note=ProposedMisleadingNote(post_id="100", note_text="Verified draft", misleading_tags=[]),
                            draft_review="kept", evidence_count=1)
        with (
            patch("live_writer.research_post_and_write_note", return_value=result) as writer,
            patch("live_writer.run_xurl", return_value={"data": {"claim_opinion_score": -0.1}}) as score,
            patch("live_writer.submit_note") as submit,
        ):
            self.assertFalse(live_writer._process(self.db, post, evaluate=True))
        writer.assert_called_once_with(post, review_draft=True)
        score.assert_called_once()
        self.assertEqual(score.call_args.args[0][:4], ["xurl", "-X", "POST", "/2/notes/evaluate"])
        submit.assert_not_called()
        self.assertEqual(self.db.execute("SELECT phase, outcome, claim_opinion_score FROM posts").fetchone(),
                         ("skipped", "claim_opinion_nonpositive", -0.1))

    def test_at_most_one_verified_revision_and_only_positive_evaluations_publish(self):
        for key, first, second, expected in (("10", -0.2, 0.3, True), ("11", 0, 0, False),
                                              ("12", -1, None, False), ("13", 0.4, None, True)):
            self.assertTrue(live_writer._reserve(self.db, key, 8, None))
            source = "https://example.org/register"
            result = NoteResult(
                note=ProposedMisleadingNote(post_id=key, note_text="Original\\n" + source, misleading_tags=[]),
                revision_context="{}", draft_review="kept", evidence_count=1, model_cost_ticks=100,
            )
            with (
                self.subTest(key=key),
                patch("live_writer.research_post_and_write_note", return_value=result),
                patch("live_writer._claim_opinion_score", side_effect=[first, second]) as score,
                patch("live_writer.revise_verified_note", return_value=("Revised\\n" + source, 150)) as edit,
                patch("live_writer.submit_note", return_value={"data": {"id": "123"}}) as publish,
            ):
                self.assertEqual(live_writer._process(self.db, candidate(key), evaluate=True), expected)
                self.assertEqual(score.call_count, 1 if first > 0 else 2)
                self.assertEqual(edit.call_count, int(first <= 0))
                self.assertEqual(publish.call_count, int(expected))
                if expected:
                    self.assertEqual(publish.call_args.args[0], score.call_args.args[0])
                    self.assertFalse(publish.call_args.kwargs["test_mode"])
                cost = self.db.execute("SELECT model_cost_ticks FROM posts WHERE post_id=?", (key,)).fetchone()[0]
                self.assertEqual(cost, 100 if first > 0 else 150)

    def test_scoring_requires_a_returned_evaluation_before_publishing(self):
        self.assertTrue(live_writer._reserve(self.db, "100", 8, None))
        result = NoteResult(note=ProposedMisleadingNote(post_id="100", note_text="Verified draft", misleading_tags=[]),
                            draft_review="kept", evidence_count=1)
        with (
            patch("live_writer.research_post_and_write_note", return_value=result),
            patch("live_writer.run_xurl", return_value={"data": {}}),
            patch("live_writer.submit_note") as submit,
        ):
            self.assertFalse(live_writer._process(self.db, candidate(), evaluate=True))
        submit.assert_not_called()
        self.assertEqual(self.db.execute("SELECT phase, outcome, claim_opinion_score FROM posts").fetchone(),
                         ("skipped", "claim_opinion_unavailable", None))

    def test_reconciliation_releases_only_for_other_posts(self):
        with self.db:
            self.db.execute("INSERT INTO posts (post_id, phase, submit_started) VALUES ('100', 'submitting', 50)")
        with patch("live_writer._read_written_notes", return_value=[]), patch("live_writer.time.time", return_value=949):
            live_writer._sync_status(self.db, resume_after_unconfirmed=True)
            self.assertFalse(live_writer._reserve(self.db, "200", 8, 1))
        with patch("live_writer._read_written_notes", return_value=[]), patch("live_writer.time.time", return_value=951):
            live_writer._sync_status(self.db, resume_after_unconfirmed=True)
            self.assertFalse(live_writer._reserve(self.db, "100", 8, 1))
            self.assertTrue(live_writer._reserve(self.db, "200", 8, 1))
        with patch("live_writer._read_written_notes", return_value=[{"id": "999", "info": {"post_id": "100"}}]):
            live_writer._sync_status(self.db, resume_after_unconfirmed=True)
        self.assertEqual(self.db.execute("SELECT phase, outcome FROM posts WHERE post_id='100'").fetchone(),
                         ("submitted", "submitted"))

    def test_submission_error_records_only_problem_metadata(self):
        error = subprocess.CalledProcessError(
            1, ["xurl"], output='{"type":"https://api.x.com/2/problems/invalid-request",'
            '"title":"Invalid Request","detail":"payload text","errors":[{"parameters":{"text":["payload text"]}}]}',
        )
        self.assertEqual(live_writer._submission_problem(error),
                         {"api_problem": "invalid-request", "api_title": "Invalid Request", "api_fields": ["text"]})

    def test_forbidden_diagnostics_never_log_response_detail(self):
        for detail, category in (("This post is not eligible", "post_eligibility"),
                                 ("Daily quota reached", "quota"), ("Already submitted", "duplicate"),
                                 ("Missing permission", "permission"), ("Unexpected failure", None)):
            error = subprocess.CalledProcessError(1, ["xurl"], output=json.dumps(
                {"status": 403, "title": "Forbidden", "detail": detail + " private payload"}))
            expected = {"http_status": 403, "api_title": "Forbidden"}
            if category:
                expected["forbidden_hint"] = category
            self.assertEqual(live_writer._submission_problem(error), expected)

    def test_scoring_guard_requires_fresh_gift_only_and_counts_reserved_work(self):
        start = datetime(2026, 12, 12, tzinfo=UTC).timestamp()
        with TemporaryDirectory() as folder:
            path = Path(folder, "grant.json")
            scoring = ScoringRun(start, path)
            self.assertEqual(scoring.grant_hold(self.db, start - 1), "before_scoring")
            self.assertEqual(scoring.grant_hold(self.db, start), "grant_verification_unavailable")
            lease = {"verified_at": datetime.fromtimestamp(start, UTC).isoformat(),
                     "scoring_grants_confirmed": True, "auto_top_up_off": True, "model_backend": "cursor",
                     "grok_gift_usd": 5.75, "x_gift_usd": 100, "grok_prepaid_usd": 1, "x_prepaid_usd": 0}
            path.write_text(json.dumps(lease), encoding="utf-8")
            self.assertEqual(scoring.grant_hold(self.db, start + 1), "grant_verification_insufficient")
            path.write_text(json.dumps({**lease, "grok_prepaid_usd": 0}), encoding="utf-8")
            self.assertEqual(ScoringRun(start, path, model_backend="xai-verified").grant_hold(self.db, start + 1),
                             "grant_verification_insufficient")
            with patch("live_writer.time.time", return_value=start + 1):
                self.assertTrue(live_writer._reserve(self.db, "100", 10, None, scoring=scoring))
                self.assertFalse(live_writer._reserve(self.db, "101", 10, None, scoring=scoring))
            self.assertEqual(scoring.grant_hold(self.db, start + DAY_SECONDS), "grant_verification_expired")
            self.assertEqual(scoring.grant_hold(self.db, scoring.ends_at), "scoring_ended")

    def test_scoring_counts_notes_by_confirmed_creation_time_and_reports_a_shortfall(self):
        start = datetime(2026, 12, 12, tzinfo=UTC).timestamp()
        scoring = ScoringRun(start, Path("unused.json"))
        notes = [(start - 1, "currently_rated_helpful"), (start, "currently_rated_helpful"),
                 (start + 1, "currently_rated_not_helpful"), (start + DAY_SECONDS * 7, "needs_more_ratings")]
        with self.db:
            self.db.executemany("INSERT INTO posts (post_id, phase, note_id, rating_status) VALUES (?, 'submitted', ?, ?)",
                                [(str(i), str((int(when * 1000) - 1288834974657) << 22), status)
                                 for i, (when, status) in enumerate(notes)])
        weeks = scoring.totals(self.db)
        self.assertEqual(weeks[0], {"submitted": 2, "crh": 1, "crnh": 1, "pending": 0})
        self.assertEqual(weeks[1], {"submitted": 1, "crh": 0, "crnh": 0, "pending": 1})
        self.assertEqual(scoring.needed_per_day(0, 0, start), 5)
        self.assertEqual(scoring.needed_per_day(0, 0, start + 1.7 * DAY_SECONDS), 7)
        self.assertEqual(scoring.needed_per_day(0, 18, start + 5 * DAY_SECONDS), 9)
        self.assertEqual(scoring.needed_per_day(0, 18, start + 6 * DAY_SECONDS), 17)
        self.assertEqual(scoring.needed_per_day(0, 35, start + 6 * DAY_SECONDS), 0)

    def test_direct_grok_scoring_requires_zero_postpaid_limit(self):
        start = datetime(2026, 12, 12, tzinfo=UTC).timestamp()
        with TemporaryDirectory() as folder:
            path = Path(folder, "grant.json")
            scoring = ScoringRun(start, path, model_backend="xai-verified")
            lease = {"verified_at": datetime.fromtimestamp(start, UTC).isoformat(),
                     "scoring_grants_confirmed": True, "auto_top_up_off": True, "model_backend": "xai-verified",
                     "grok_gift_usd": 133, "x_gift_usd": 100, "grok_prepaid_usd": 0, "x_prepaid_usd": 0}
            for limit in (None, 5, 0):
                path.write_text(json.dumps({**lease, "grok_postpaid_limit_usd": limit}), encoding="utf-8")
                expected = None if limit == 0 else "grant_verification_insufficient"
                self.assertEqual(scoring.grant_hold(self.db, start + 1), expected)

    def test_direct_grants_use_recorded_costs_and_stop_at_confirmed_expiry(self):
        start = datetime(2026, 12, 12, tzinfo=UTC).timestamp()
        expiry = start + DAY_SECONDS * 4
        with TemporaryDirectory() as folder:
            path = Path(folder, "grant.json")
            scoring = ScoringRun(start, path, model_backend="xai-verified")
            lease = {"verified_at": datetime.fromtimestamp(start, UTC).isoformat(),
                     "grants_expire_at": datetime.fromtimestamp(expiry, UTC).isoformat(),
                     "scoring_grants_confirmed": True, "auto_top_up_off": True, "model_backend": "xai-verified",
                     "grok_gift_usd": 6.2, "x_gift_usd": 100, "grok_prepaid_usd": 0, "x_prepaid_usd": 0,
                     "grok_postpaid_limit_usd": 0}
            path.write_text(json.dumps(lease), encoding="utf-8")
            with self.db:
                self.db.executemany("""
                    INSERT INTO posts (post_id, phase, research_started, model_cost_ticks)
                    VALUES (?, 'skipped', ?, ?)
                    """, [("before", start-1, 90_000_000_000), ("unknown", start+1, None), ("paid", start+2, 1_000_000_000)])
            self.assertIsNone(scoring.grant_hold(self.db, start + DAY_SECONDS * 2))
            self.assertEqual(scoring.grant_hold(self.db, expiry), "grant_verification_expired")
            with self.db:
                self.db.execute("""
                    UPDATE posts SET previous_model_cost_ticks=model_cost_ticks, previous_research_started=research_started,
                        model_cost_ticks=100_000_000 WHERE post_id='paid'
                    """)
            self.assertEqual(scoring.grant_hold(self.db, start + DAY_SECONDS * 2), "grant_batch_limit")

    @patch.dict("os.environ", {"OPENAI_ORG_ID": "org-funded"})
    def test_astra_grants_are_separate_from_grok_usage(self):
        start = datetime(2026, 12, 12, tzinfo=UTC).timestamp()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "astra-grants.json"
            lease = {"verified_at": datetime.fromtimestamp(start, UTC).isoformat(),
                     "scoring_grants_confirmed": True, "auto_top_up_off": True, "model_backend": "openai-verified",
                     "openai_gift_usd": 8, "x_gift_usd": 1000, "openai_prepaid_usd": 0, "x_prepaid_usd": 0,
                     "openai_postpaid_limit_usd": 0, "openai_organization": "org-funded"}
            path.write_text(json.dumps(lease), encoding="utf-8")
            scoring = ScoringRun(start, path, model_backend="openai-verified")
            with patch.dict("os.environ", {"OPENAI_ORG_ID": "org-other"}):
                self.assertEqual(scoring.grant_hold(self.db, start + 1), "grant_organization_mismatch")
            with self.db:
                self.db.execute("""
                    INSERT INTO posts (post_id, phase, research_started, model_cost_ticks, model_backend)
                    VALUES ('grok', 'skipped', ?, 1000000000000, 'xai-verified')
                    """, (start,))
            self.assertIsNone(scoring.grant_hold(self.db, start + 1))
            with self.db:
                self.db.execute("""
                    INSERT INTO posts (post_id, phase, research_started, model_cost_ticks, model_backend)
                    VALUES ('astra', 'skipped', ?, 12000000000, 'openai-verified')
                    """, (start,))
            self.assertEqual(scoring.grant_hold(self.db, start + 1), "grant_batch_limit")
            lease["openai_postpaid_limit_usd"] = 10
            path.write_text(json.dumps(lease), encoding="utf-8")
            self.assertEqual(scoring.grant_hold(self.db, start + 1), "grant_verification_insufficient")

    def test_pilot_attempt_cap_and_cutoff(self):
        with patch("live_writer.time.time", return_value=200):
            self.assertTrue(live_writer._reserve(self.db, "first", 8, 3, research_since=150, research_total=1))
            self.assertFalse(live_writer._reserve(self.db, "second", 8, 3, research_since=150, research_total=1))
            self.assertFalse(live_writer._reserve(self.db, "expired", 8, 3, cutoff=200))

    def test_growth_uses_elapsed_time(self):
        with patch("live_writer.time.time", side_effect=[100, 220]):
            self.assertEqual(live_writer._feed_growth(self.db, [candidate(impressions=50)]), {})
            self.assertEqual(live_writer._feed_growth(self.db, [candidate(impressions=250)]), {"100": 100.0})

    def test_notes_pagination(self):
        pages = [{"data": [{"id": "5"}], "meta": {"next_token": "a+b"}}, {"data": [{"id": "4"}]}]
        with patch("live_writer.run_xurl", side_effect=pages) as requests:
            self.assertEqual([note["id"] for note in live_writer._read_written_notes()], ["5", "4"])
        self.assertIn("pagination_token=a%2Bb", requests.call_args.args[0][-1])

    def test_feed_retries_one_tls_timeout_on_the_same_page(self):
        failure = subprocess.CalledProcessError(1, ["xurl"], stderr="net/http: TLS handshake timeout")
        response = {"data": [], "meta": {"result_count": 0}}
        success = subprocess.CompletedProcess(["xurl"], 0, stdout=json.dumps(response))
        with patch("cnapi.xurl_util.subprocess.run", side_effect=[failure, success]) as xurl:
            self.assertEqual(_fetch_posts_eligible_for_notes(100, False, "next"), response)
        self.assertEqual(xurl.call_count, 2)
        self.assertEqual(xurl.call_args_list[0], xurl.call_args_list[1])

    def test_feed_leaves_other_x_failures_to_the_poll_loop(self):
        failure = subprocess.CalledProcessError(1, ["xurl"], stderr="429 Too Many Requests")
        with (
            patch("cnapi.xurl_util.subprocess.run", side_effect=failure) as xurl,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            _fetch_posts_eligible_for_notes(100, False)
        xurl.assert_called_once()

    def test_live_feed_keeps_earlier_pages_after_a_later_connection_error(self):
        post = {"id": "100", "author_id": "1", "created_at": "2026-12-12T04:00:00Z", "text": "A claim"}
        first_page = {"data": [post], "meta": {"next_token": "next"}}
        failure = subprocess.CalledProcessError(1, ["xurl"], stderr="unexpected EOF")
        with (
            patch("cnapi.get_api_eligible_posts._fetch_posts_eligible_for_notes", side_effect=[first_page, failure]) as fetch,
            self.assertLogs("cnapi.get_api_eligible_posts", level="WARNING"),
        ):
            results = get_posts_eligible_for_notes(max_results=100, test_mode=False, pages=2, allow_partial=True)
        self.assertEqual([item.post.post_id for item in results], [post["id"]])
        self.assertEqual(fetch.call_args.args, (100, False, "next"))

    def test_write_quota_reads_retry_but_note_submissions_do_not(self):
        response = {"data": {"can_write_notes": True, "remaining_quota": 10}}
        success = subprocess.CompletedProcess(["xurl"], 0, stdout=json.dumps(response))
        for message in ("net/http: TLS handshake timeout", "unexpected EOF", "connection reset", "i/o timeout"):
            with self.subTest(message=message):
                failure = subprocess.CalledProcessError(1, ["xurl"], stderr=message)
                with patch("cnapi.xurl_util.subprocess.run", side_effect=[failure, success]) as xurl:
                    self.assertEqual(live_writer._remaining_write_quota(), 10)
                self.assertEqual(xurl.call_count, 2)
                with (
                    patch("cnapi.xurl_util.subprocess.run", side_effect=failure) as xurl,
                    self.assertRaises(subprocess.CalledProcessError),
                ):
                    run_xurl(["xurl", "-X", "POST", "/2/notes", "-d", "{}"])
                xurl.assert_called_once()

    def test_feed_exposes_expanded_links_without_changing_the_full_post_text(self):
        post = {"id": "100", "author_id": "1", "created_at": "2026-12-12T04:00:00Z", "text": "See https://t.co/abc",
                "entities": {"urls": [
                    {"url": "https://t.co/abc", "expanded_url": "https://short.example.org/abc",
                     "unwound_url": "https://example.org/record#section"},
                    {"expanded_url": "https://x.com/i/web/status/100"},
                    {"expanded_url": "http://127.0.0.1/test"},
                ]},
                "note_tweet": {"text": "Full claim https://t.co/abc", "entities": {"urls": [
                    {"expanded_url": "https://example.org/record"}, {"expanded_url": "https://example.net/report"},
                ]}}}
        parsed, = _parse_posts_eligible_response({"data": [post]})
        self.assertEqual(parsed.post.text, post["note_tweet"]["text"])
        self.assertEqual(parsed.post.external_links, ["https://example.org/record", "https://example.net/report"])

    def test_incomplete_posts_do_not_discard_other_posts_from_the_same_feed_page(self):
        complete = {"id": "100", "author_id": "1", "created_at": "2026-12-12T04:00:00Z", "text": "A claim"}
        incomplete = {"id": "101", "text": "Missing metadata"}
        incomplete_media = {**complete, "id": "102", "attachments": {"media_keys": ["media-key"]}}
        quote = {**complete, "id": "103", "referenced_tweets": [{"id": "9", "type": "quoted"}]}
        valid_reply = {**complete, "id": "104", "referenced_tweets": [{"id": "100", "type": "replied_to"}]}
        response = {"data": [incomplete, incomplete_media, quote, valid_reply],
                    "includes": {"media": [{"media_key": "media-key"}], "tweets": [{"id": "9"}, complete]}}
        with self.assertLogs("cnapi.get_api_eligible_posts", level="WARNING") as log:
            parsed, = _parse_posts_eligible_response(response)
        self.assertEqual(parsed.post.post_id, "104")
        self.assertEqual(parsed.in_reply_to_post.post_id, "100")
        self.assertEqual(len(log.output), 3)

    def test_scoring_feed_pagination_deduplicates_posts(self):
        first = {"id": "100", "author_id": "1", "created_at": "2026-12-12T04:00:00Z", "text": "A fact"}
        pages = [{"data": [first], "meta": {"next_token": "a+b"}},
                 {"data": [first, {**first, "id": "200"}]}]
        with patch("cnapi.get_api_eligible_posts.run_xurl", side_effect=pages) as requests:
            items = get_posts_eligible_for_notes(max_results=100, test_mode=False, pages=2)
        self.assertEqual([item.post.post_id for item in items], ["100", "200"])
        self.assertIn("test_mode=false", requests.call_args.args[0][-1])
        self.assertIn("pagination_token=a%2Bb", requests.call_args.args[0][-1])

    def test_worker_lock_released_on_exit(self):
        with TemporaryDirectory() as folder:
            path = Path(folder, "worker.lock")
            with live_writer._single_worker(path), self.assertRaises(RuntimeError), live_writer._single_worker(path):
                self.fail("A second worker got the lock.")
            with live_writer._single_worker(path):
                self.assertTrue(path.exists())
