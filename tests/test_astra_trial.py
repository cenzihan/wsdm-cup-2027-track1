import json
import os
import sqlite3
import time
import unittest
from datetime import UTC, datetime
from unittest.mock import patch

import astra_trial
import live_writer
from data_models import NoteResult, Post, PostWithContext, ProposedMisleadingNote
from scoring import DAY_SECONDS

URL = "https://example.org/calendar"
BODY = "The registrar lists July 5 for summer applications."
POST = "Applications close on June 5."
EVIDENCE = {"kind": "primary", "excerpt": "Summer applications are due by July 5.",
            "basis": "Publishes the calendar", "publisher": "Registrar"}
CONTEXT = {"original_post": POST, "target_claim": POST, "verified_evidence": [EVIDENCE]}
APPROVAL = {"direct_primary_record": True, "explicit_factual_correction": True,
            "all_assertions_supported": True, "opinion_free": True, "unchanged_text": BODY}


class TrialTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        live_writer._initialize(self.db)
        self.now = time.time()
        self.since = self.now - 3 * DAY_SECONDS
        self.enterContext(patch.dict(os.environ, {
            "NOTE_WRITER_BACKEND": "openai-verified",
            "WSDM_ASTRA_TRIAL_SINCE": datetime.fromtimestamp(self.since, UTC).isoformat()}))
        self.history = self.enterContext(patch("live_writer._read_written_notes", return_value=[]))
        self.quota = self.enterContext(patch("live_writer._remaining_write_quota", return_value=10))
        self.verify = self.enterContext(patch("astra_trial.verify_quotation", return_value=URL))
        self.revise = self.enterContext(patch("live_writer.revise_verified_note", return_value=(None, 120)))
        self.send = self.enterContext(patch("live_writer.submit_note", return_value={"data": {"id": "1000"}}))
        self.review = self.enterContext(patch.object(astra_trial.AstraResearch, "run", autospec=True))
        self.review.side_effect = self.approve

    def approve(self, writer, prompt, schema, *, search):
        self.assertFalse(search)
        self.assertEqual(writer.spent_ticks, 120)
        self.assertIn(EVIDENCE["excerpt"], prompt)
        self.assertNotIn("claim_opinion", prompt)
        writer.spent_ticks += 50
        return json.dumps(APPROVAL), 50, False

    def process(self, key, score, context=CONTEXT, when=None):
        with self.db:
            self.db.execute("""INSERT INTO posts(post_id, phase, model_backend, research_started)
                VALUES (?, 'researching', 'openai-verified', ?)""", (key, when or self.now))
        post = PostWithContext(post=Post(post_id=key, author_id="1", text=POST, media=[], created_at=datetime.now(UTC)))
        note = ProposedMisleadingNote(post_id=key, note_text=BODY + "\n" + URL, misleading_tags=[])
        result = NoteResult(note=note, revision_context=json.dumps(context), draft_review="kept",
                            evidence_count=1, model_cost_ticks=100)
        with patch("live_writer.research_post_and_write_note", return_value=result), \
                patch("live_writer._claim_opinion_score", return_value=score):
            return live_writer._process(self.db, post, evaluate=True)

    def test_lower_bound_and_zero_allowed_once_per_rolling_day(self):
        self.assertFalse(self.process("old", -0.1, when=self.since - 1))
        self.assertFalse(self.process("low", -0.3001))
        self.assertFalse(self.process("absent", None))
        self.review.assert_not_called()
        self.assertTrue(self.process("first", -0.30))
        self.assertEqual(self.send.call_args.args[0].note_text, BODY + "\n" + URL)
        self.assertFalse(self.send.call_args.kwargs["test_mode"])
        self.assertFalse(self.process("same_day", 0.0))
        self.review.assert_called_once()
        self.assertEqual(self.db.execute("SELECT model_cost_ticks FROM posts WHERE post_id='first'").fetchone(), (170,))
        with self.db:
            self.db.execute("UPDATE posts SET trial_started=? WHERE post_id='first'", (self.now - DAY_SECONDS - 1,))
        self.assertTrue(self.process("tomorrow", 0.0))
        self.assertTrue(self.process("regular", 0.01))
        self.assertEqual(self.review.call_count, 2)
        self.assertEqual(self.send.call_count, 3)

    def test_must_revalidate_primary_excerpt_and_get_unchanged_blind_approval(self):
        reports = CONTEXT | {"verified_evidence": [EVIDENCE | {"kind": "independent_reporting"}]}
        self.assertFalse(self.process("secondary", -0.05, reports))
        self.verify.assert_not_called()
        self.verify.return_value = None
        self.assertFalse(self.process("bad_quote", -0.05))
        self.review.assert_not_called()
        self.verify.return_value = URL
        for key in APPROVAL:
            changed = {key: "Changed." if key == "unchanged_text" else False}
            self.review.side_effect = [(json.dumps(APPROVAL | changed), 20, False)]
            self.assertFalse(self.process(key, -0.1))
        self.review.side_effect = TimeoutError()
        self.assertFalse(self.process("timeout", -0.1))
        self.assertIsNone(self.db.execute("SELECT model_cost_ticks FROM posts WHERE post_id='timeout'").fetchone()[0])
        self.send.assert_not_called()

    def test_crnh_synced_before_write_stops_only_trial_even_if_status_changes(self):
        with self.db:
            self.db.execute("""INSERT INTO posts(post_id,phase,note_id,submit_started)
                VALUES ('existing','submitted','150',?)""", (self.now - 90000,))
        note = {"id": "150", "info": {"post_id": "existing", "rating_status": "CURRENTLY_RATED_NOT_HELPFUL"}}
        self.history.return_value = [note]
        self.assertFalse(self.process("first", -0.15))
        note["info"]["rating_status"] = "NEEDS_MORE_RATINGS"
        live_writer._sync_status(self.db)
        live_writer._initialize(self.db)
        self.assertEqual(astra_trial.trial_hold(self.db, self.since, self.now), "trial_stopped_crnh")
        self.assertFalse(self.process("later", -0.11))
        self.review.assert_called_once()
        self.assertTrue(self.process("regular", 0.55))
        self.send.assert_called_once()

    def test_unknown_write_consumes_slot_and_missing_quota_or_status_blocks(self):
        self.quota.return_value = 0
        self.assertFalse(self.process("quota", -0.1))
        self.quota.return_value = 10
        self.history.side_effect = RuntimeError()
        self.assertFalse(self.process("unknown", -0.1))
        self.history.side_effect = None
        self.send.side_effect = TimeoutError()
        self.assertTrue(self.process("lost", -0.1))
        self.assertFalse(self.process("next", 0))
        self.send.assert_called_once()

    def test_disabled_default_and_other_models_do_not_enter_trial(self):
        for i, value in enumerate(("", "invalid", "2026-12-14")):
            with patch.dict(os.environ, {"WSDM_ASTRA_TRIAL_SINCE": value}):
                self.assertFalse(self.process(str(i), -0.05))
        with patch.dict(os.environ, {"NOTE_WRITER_BACKEND": "xai-verified"}):
            self.assertFalse(self.process("other", -0.05))
        self.review.assert_not_called()
        self.send.assert_not_called()
