import json
import unittest
from datetime import UTC, datetime
from unittest.mock import patch

import requests

from data_models import Post, PostWithContext
from note_writer.openai_responses import (
    ASTRA_MODEL,
    AstraRequestError,
    AstraResearch,
    _request,
)
from note_writer.verified_writer import revise_verified_note
from note_writer.write_note import research_post_and_write_note


def response(result: dict, *, searched: bool = False) -> dict:
    output = [{"type": "web_search_call"}] if searched else []
    output.append({"type": "message", "content": [{"type": "output_text", "text": json.dumps(result)}]})
    return {"status": "completed", "model": ASTRA_MODEL,
            "usage": {"input_tokens": 2000, "output_tokens": 250}, "output": output}


class AstraWriterTest(unittest.TestCase):
    def test_followup_uses_request_leads_only_for_search_and_checks_the_new_record(self):
        claim = "The registration deadline is June 5."
        post = PostWithContext(post=Post(post_id="100", author_id="1", text=claim,
                                         created_at=datetime.now(UTC), media=[]))
        hint = "Calendar bulletin ABC-907"
        suggested = "https://example.edu/bulletin"
        linked = "https://example.org/notice"
        linked_excerpt = "Consult the current university calendar to confirm the deadline."
        post.post.external_links = [linked]
        post.note_request_suggestions = [{"suggestion": hint}]
        post.suggested_source_links_with_counts = [{"url": suggested, "count": 3}]
        record = "https://example.edu/calendar"
        excerpt = "Registration closes on July 5 at 11:59 p.m. local time."
        first = {"decision": "NOT ENOUGH EVIDENCE", "claim": claim, "misleading_tag": "factual_error",
                 "sources": []}
        found = {"sources": [{"url": record, "excerpt": excerpt, "kind": "primary", "publisher": "Registrar",
                              "source_date": None, "basis": "Official registration deadline", "passage_number": None}]}
        draft = {"verdict": "MATERIAL CORRECTION", "note_text": "Registration closes July 5."}
        for searched, verified in ((True, True), (False, True), (True, False)):
            with (
                self.subTest(searched=searched, verified=verified),
                patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "openai-verified"}),
                patch("note_writer.write_note.citation_passages", side_effect=[[linked_excerpt], []]),
                patch.object(AstraResearch, "run", side_effect=[
                    (json.dumps(first), 100, True), (json.dumps(found), 200, searched),
                    (json.dumps(draft), 50, False), (json.dumps(draft), 50, False),
                ]) as api,
                patch("note_writer.verified_writer.verify_quotation", return_value=record if verified else None) as verify,
                patch("note_writer.verified_writer.returns_http_200", return_value=True),
            ):
                result = research_post_and_write_note(post, review_draft=True)
                initial, followup, *edits = api.call_args_list
                self.assertIn(suggested, initial.args[0])
                self.assertTrue(followup.kwargs["require_web_search"])
                for term in (hint, linked, linked_excerpt, suggested):
                    self.assertIn(term, followup.args[0])
                    for edit in edits:
                        self.assertNotIn(term, edit.args[0])
                if searched:
                    verify.assert_called_once_with(record, excerpt, rejections={})
                else:
                    verify.assert_not_called()
                if searched and verified:
                    self.assertEqual(len(edits), 2)
                    self.assertEqual(result.note.note_text, draft["note_text"] + "\n" + record)
                    self.assertEqual(result.draft_review, "kept")
                else:
                    self.assertEqual(edits, [])
                    self.assertIsNone(result.note)
                    self.assertEqual(result.model_cost_ticks, 300)

    def test_astra_uses_the_grant_organization_for_counting_and_generation(self):
        with (
            patch.dict("os.environ", {"OPENAI_API_KEY": "mock", "OPENAI_ORG_ID": "org-funded"}),
            patch("note_writer.openai_responses.requests.Session.post") as post,
        ):
            post.return_value.status_code = 200
            post.return_value.json.side_effect = [{"input_tokens": 200}, response({})]
            AstraResearch().run("Example", {}, search=False)
            self.assertEqual(post.call_count, 2)
            for call in post.call_args_list:
                self.assertEqual(call.kwargs["headers"]["OpenAI-Organization"], "org-funded")
                self.assertFalse(call.kwargs["allow_redirects"])

    def test_astra_never_uses_a_default_organization(self):
        with (
            patch.dict("os.environ", {"OPENAI_API_KEY": "mock", "OPENAI_ORG_ID": ""}),
            patch("note_writer.openai_responses.requests.Session.post") as post,
            self.assertRaisesRegex(ValueError, "OPENAI_ORG_ID"),
        ):
            AstraResearch().run("Example", {}, search=True)
        post.assert_not_called()

    def test_astra_research_checks_public_evidence_and_reviews_the_draft(self):
        claim = "The registration deadline is June 5."
        post = PostWithContext(post=Post(post_id="100", author_id="1", text=claim,
                                         created_at=datetime.now(UTC), media=[]))
        url = "https://example.org/register"
        excerpt = "Registration closes on July 5 at 11:59 p.m. local time."
        research = {"decision": "SUPPORTED CORRECTION", "claim": claim, "misleading_tag": "factual_error",
                    "sources": [{"url": url, "excerpt": excerpt, "kind": "primary", "publisher": "Registrar",
                                 "source_date": None, "basis": "Official registration deadline"}]}
        draft = {"verdict": "MATERIAL CORRECTION", "note_text": "The registrar's deadline is July 5."}
        count = {"input_tokens": 1000}
        with (
            patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "openai-verified"}),
            patch("note_writer.openai_responses._request",
                  side_effect=[count, response(research, searched=True), count, response(draft),
                               count, response(draft)]) as api,
            patch("note_writer.verified_writer.get_grok_verified_json") as grok,
            patch("note_writer.verified_writer.verify_quotation", return_value=url) as verify,
            patch("note_writer.verified_writer.returns_http_200", return_value=True),
        ):
            result = research_post_and_write_note(post, review_draft=True)
        grok.assert_not_called()
        verify.assert_called_once_with(url, excerpt, rejections={})
        self.assertEqual(result.note.note_text, f"{draft['note_text']}\n{url}")
        self.assertEqual(result.draft_review, "kept")
        self.assertIn(excerpt, result.revision_context)
        self.assertNotIn("revision_context", result.model_dump())
        self.assertGreater(result.model_cost_ticks, 0)
        for count_call, completion in zip(api.call_args_list[::2], api.call_args_list[1::2], strict=True):
            self.assertIs(count_call.kwargs["session"], completion.kwargs["session"])
        self.assertIsNot(api.call_args_list[0].kwargs["session"], api.call_args_list[2].kwargs["session"])
        research_call, draft_call, review_call = [call.args[1] for call in api.call_args_list[1::2]]
        self.assertEqual(research_call["tools"], [{"type": "web_search", "search_context_size": "low"}])
        self.assertEqual(research_call["max_tool_calls"], 2)
        for payload in (research_call, draft_call, review_call):
            self.assertEqual(payload["model"], ASTRA_MODEL)
            self.assertFalse(payload["store"])
            self.assertTrue(payload["text"]["format"]["strict"])
        self.assertNotIn("tools", draft_call)
        self.assertNotIn("tools", review_call)

    def test_revision_uses_only_verified_inputs_and_preserves_citations(self):
        original = "The deadline is July 5.\nhttps://example.org/register"
        alternate = {"verdict": "MATERIAL CORRECTION", "note_text": "Registration closes July 5, not June 5."}
        inputs = '{"verified_evidence": ["The deadline is July 5."]}'
        with (
            patch("note_writer.verified_writer.returns_http_200", return_value=True) as check,
            patch.object(AstraResearch, "run", autospec=True) as run,
        ):
            def edit(writer, prompt, schema, *, search):
                self.assertFalse(search)
                self.assertIn(inputs, prompt)
                writer.spent_ticks += 5
                return json.dumps(alternate), 5, False
            run.side_effect = edit
            note, cost = revise_verified_note(inputs, original, 20)
            self.assertEqual(note, alternate["note_text"] + "\nhttps://example.org/register")
            self.assertEqual(cost, 30)
            self.assertEqual(run.call_count, 2)
            check.assert_called_once_with("https://example.org/register")

    def test_revision_abstains_on_review_failure_or_unavailable_citation(self):
        original = "The deadline is July 5.\nhttps://example.org/register"
        draft = json.dumps({"verdict": "MATERIAL CORRECTION", "note_text": "Registration closes July 5."})
        rejected = json.dumps({"verdict": "NOT ENOUGH EVIDENCE", "note_text": ""})
        for review, accessible in ((rejected, True), (draft, False)):
            with (
                patch.object(AstraResearch, "run", side_effect=[(draft, 1, False), (review, 1, False)]),
                patch("note_writer.verified_writer.returns_http_200", return_value=accessible),
            ):
                events = []
                self.assertIsNone(revise_verified_note("{}", original, 0, report=events.append)[0])
                self.assertEqual(events, ["review_evidence_gap" if accessible else "citation_unavailable"])

    def test_revision_distinguishes_abstention_duplicate_and_interruption(self):
        original = "The deadline is July 5.\nhttps://example.org/register"
        for verdict, text, reason in (("NO NOTE NEEDED", "", "no_added_value"),
                                      ("NOT ENOUGH EVIDENCE", "", "evidence_gap"),
                                      ("MATERIAL CORRECTION", "The deadline is July 5.", "same_wording")):
            events = []
            draft = json.dumps({"verdict": verdict, "note_text": text})
            with patch.object(AstraResearch, "run", return_value=(draft, 1, False)):
                self.assertIsNone(revise_verified_note("{}", original, 0, report=events.append)[0])
            self.assertEqual(events, [reason])
        events = []
        with patch.object(AstraResearch, "run", side_effect=TimeoutError("private detail")):
            self.assertEqual(revise_verified_note("{}", original, 0, report=events.append), (None, None))
        self.assertEqual(events, ["unavailable"])

    @patch("note_writer.openai_responses.time.sleep")
    def test_count_backoff_excludes_rejected_reads_and_all_generation_requests(self, sleep):
        url = "https://api.openai.com/v1/responses"
        with (
            patch.dict("os.environ", {"OPENAI_API_KEY": "mock", "OPENAI_ORG_ID": "org-funded"}),
            patch("note_writer.openai_responses.requests.Session.post") as post,
            requests.Session() as session,
        ):
            for endpoint, status in ((url, 503), (url + "/input_tokens", 429), (url + "/input_tokens", 403)):
                post.reset_mock()
                post.return_value.status_code = status
                with self.assertRaises(AstraRequestError):
                    _request(endpoint, {}, session=session)
                post.assert_called_once()
                sleep.assert_not_called()
            post.reset_mock()
            response = requests.Response()
            response.status_code = 200
            response._content = b'{"input_tokens":100}'
            post.side_effect = [requests.exceptions.SSLError(), requests.Timeout(), response]
            self.assertEqual(_request(url + "/input_tokens", {}, session=session), {"input_tokens": 100})
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 8])
            self.assertEqual(post.call_count, 3)

    @patch("note_writer.openai_responses.time.sleep")
    def test_retry_count_but_never_repeat_a_generation_on_disconnect(self, _sleep):
        url = "https://api.openai.com/v1/responses"
        with (
            patch.dict("os.environ", {"OPENAI_API_KEY": "mock", "OPENAI_ORG_ID": "org-funded"}),
            patch("note_writer.openai_responses.requests.Session.post", side_effect=requests.Timeout("private text")) as post,
        ):
            for endpoint, expected in ((url + "/input_tokens", 3), (url, 1)):
                post.reset_mock()
                with self.assertRaises(AstraRequestError) as error, requests.Session() as session:
                    _request(endpoint, {}, session=session)
                self.assertNotIn("private", str(error.exception))
                self.assertEqual(post.call_count, expected)

    def test_astra_declines_generation_when_the_stage_exceeds_its_allowance(self):
        with (
            patch("note_writer.openai_responses._request", return_value={"input_tokens": 200_000}) as api,
            self.assertRaisesRegex(RuntimeError, "remaining Astra allowance"),
        ):
            AstraResearch().run("Check the relevant public record.", {}, search=True)
        api.assert_called_once()
        self.assertTrue(api.call_args.args[0].endswith("/input_tokens"))
