import json
import unittest
from datetime import UTC, datetime
from unittest.mock import patch

from data_models import Media, Post, PostWithContext
from note_writer.public_urls import _PageText, citation_passages, verify_quotation
from note_writer.write_note import research_post_and_write_note


class VerifiedGrokWriterTest(unittest.TestCase):
    def setUp(self):
        self.post = PostWithContext(post=Post(post_id="100", author_id="1", created_at=datetime.now(UTC),
                                              text="The registration deadline is June 5.", media=[]))
        self.url = "https://example.org/register"
        self.excerpt = "Registration closes on July 5 at 11:59 p.m. local time."
        self.research = {
            "decision": "SUPPORTED CORRECTION",
            "claim": self.post.post.text,
            "misleading_tag": "factual_error",
            "sources": [{"url": self.url, "excerpt": self.excerpt, "kind": "primary",
                         "publisher": "Registrar", "source_date": None, "basis": "Official deadline"}],
        }
        self.draft = {"verdict": "MATERIAL CORRECTION", "note_text": "Registration closes on July 5 at 11:59 p.m."}

    def test_verified_direct_backend_searches_then_drafts_without_tools(self):
        self.post.note_request_suggestions = [{"suggestion": "Look for the registrar's updated calendar."}]
        linked_url = "https://example.net/announcement"
        linked_excerpt = "The announcement linked by the post refers to a preliminary June deadline."
        suggested_url = "https://example.edu/guidance"
        suggested_excerpt = "An independent directory links to the registrar's updated calendar."
        self.post.post.external_links = [linked_url]
        self.post.suggested_source_links_with_counts = [
            {"url": linked_url, "count": 2}, {"url": suggested_url, "count": 1},
            {"url": "https://example.edu/archive", "count": 1},
        ]
        responses = [
            {"output_text": json.dumps(self.research), "usage": {"cost_in_usd_ticks": 80_000_000}},
            {"output_text": json.dumps(self.draft), "usage": {"cost_in_usd_ticks": 20_000_000}},
        ]
        with (
            patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified", "WSDM_GROK_MODEL": "grok-4.3"}),
            patch("note_writer.llm_util._make_request", side_effect=responses) as http,
            patch("note_writer.write_note.citation_passages",
                  side_effect=[[linked_excerpt], [suggested_excerpt]]) as linked_page,
            patch("note_writer.verified_writer.verify_quotation", return_value=self.url) as verify,
            patch("note_writer.verified_writer.returns_http_200", return_value=True),
        ):
            result = research_post_and_write_note(self.post)
        verify.assert_called_once_with(self.url, self.excerpt, rejections={})
        self.assertEqual([call.args for call in linked_page.call_args_list], [
            (linked_url, self.post.post.text), (suggested_url, self.post.post.text),
        ])
        self.assertEqual(http.call_count, 2)
        search, draft = [call.args[0] for call in http.call_args_list]
        self.assertEqual(search["tools"], [{"type": "web_search"}])
        self.assertEqual(search["max_turns"], 8)
        for request in (search, draft):
            self.assertEqual(request["model"], "grok-4.3")
            self.assertFalse(request["store"])
        self.assertNotIn("tools", draft)
        self.assertIn("registrar's updated calendar", search["input"][0]["content"][0]["text"])
        self.assertIn(linked_url, search["input"][0]["content"][0]["text"])
        self.assertIn(linked_excerpt, search["input"][0]["content"][0]["text"])
        self.assertIn(suggested_url, search["input"][0]["content"][0]["text"])
        self.assertIn(suggested_excerpt, search["input"][0]["content"][0]["text"])
        self.assertNotIn("registrar's updated calendar", draft["input"][0]["content"][0]["text"])
        self.assertNotIn(linked_url, draft["input"][0]["content"][0]["text"])
        self.assertNotIn(linked_excerpt, draft["input"][0]["content"][0]["text"])
        self.assertNotIn(suggested_url, draft["input"][0]["content"][0]["text"])
        self.assertNotIn(suggested_excerpt, draft["input"][0]["content"][0]["text"])
        self.assertEqual(result.note.note_text, f"{self.draft['note_text']}\n{self.url}")
        self.assertEqual(result.model_cost_ticks, 100_000_000)

    def test_scoring_review_uses_checked_evidence_and_preserves_citations(self):
        revised = "The registrar lists July 5 at 11:59 p.m. local time as the registration deadline."
        checked = (json.dumps(self.research), 80_000_000, True)
        drafted = (json.dumps(self.draft), 20_000_000, False)
        options = [
            ("revised", (json.dumps(self.draft | {"note_text": revised}), 10_000_000, False),
             f"{revised}\n{self.url}", 110_000_000, None),
            ("skipped", ('{"verdict":"NOT ENOUGH EVIDENCE","note_text":""}', 10_000_000, False),
             None, 110_000_000, "draft_review_insufficient_evidence"),
            ("unavailable", OSError("Review connection interrupted"),
             f"{self.draft['note_text']}\n{self.url}", None, None),
        ]
        for review_status, review, note_text, cost, reason in options:
            with (
                self.subTest(review_status=review_status),
                patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
                patch("note_writer.verified_writer.get_grok_verified_json",
                      side_effect=[checked, drafted, review]) as grok,
                patch("note_writer.verified_writer.verify_quotation", return_value=self.url),
                patch("note_writer.verified_writer.returns_http_200", return_value=True),
            ):
                result = research_post_and_write_note(self.post, review_draft=True)
                self.assertEqual(grok.call_count, 3)
                review_call = grok.call_args_list[-1]
                self.assertFalse(review_call.kwargs["search"])
                self.assertIn(self.excerpt, review_call.args[0])
                self.assertIn(self.draft["note_text"], review_call.args[0])
                self.assertEqual(result.draft_review, review_status)
                self.assertEqual(result.note.note_text if result.note else None, note_text)
                self.assertEqual(result.model_cost_ticks, cost)
                self.assertEqual(result.reason_code, reason)

    def test_japanese_passage_can_be_found_without_matching_the_whole_sentence(self):
        first = "市の広報によると、市立図書館は移転先で"
        second = "来月の火曜日から通常どおり開館する予定です。"
        expected = f"{first} {second}"
        parser = _PageText()
        parser.feed(f"<p>{first}\n  {second}</p>")
        with patch("note_writer.public_urls._resolve_page", return_value=(self.url, "".join(parser.parts))):
            passages = citation_passages(self.url, "市立図書館は水曜日に開館すると発表された。")
            self.assertEqual(passages, [expected])
            self.assertEqual(verify_quotation(self.url, expected), self.url)

    def test_unverified_quotation_skips_drafting_and_records_search_cost(self):
        empty_search = ('{"sources":[]}', 20_000_000, True)
        with (
            patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
            patch("note_writer.verified_writer.get_grok_verified_json",
                  side_effect=[(json.dumps(self.research), 80_000_000, True), empty_search, empty_search]) as grok,
            patch("note_writer.public_urls._resolve_page", return_value=None),
        ):
            result = research_post_and_write_note(self.post)
        self.assertEqual(grok.call_count, 3)
        self.assertTrue(all(call.kwargs["search"] for call in grok.call_args_list))
        self.assertIsNone(result.note)
        self.assertEqual(result.reason_code, "no_verified_source")
        self.assertEqual(result.quote_rejections, {"page_unreachable": 1})
        self.assertIn(f'"already_checked_urls": ["{self.url}"]', grok.call_args_list[1].args[0])
        self.assertEqual(result.model_cost_ticks, 120_000_000)

    def test_suggested_x_post_enables_one_discovery_stage_without_becoming_evidence(self):
        x_post = "https://x.com/i/web/status/1234567890123456789"
        self.post.suggested_source_links_with_counts = [{"url": x_post, "count": 1}]
        self.research["sources"][0]["url"] = x_post
        responses = [{"output_text": json.dumps(self.research)}, {"output_text": '{"sources":[]}'}]
        with (
            patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
            patch("note_writer.llm_util._make_request", side_effect=responses) as http,
            patch("note_writer.verified_writer.verify_quotation", return_value=x_post),
        ):
            result = research_post_and_write_note(self.post)
        initial, followup = [call.args[0] for call in http.call_args_list]
        self.assertEqual(initial["tools"], [{"type": "web_search"}, {"type": "x_search"}])
        self.assertIn(x_post, initial["input"][0]["content"][0]["text"])
        self.assertEqual(followup["tools"], [{"type": "web_search"}])
        self.assertIsNone(result.note)
        self.assertEqual(result.reason_code, "no_verified_source")

    def test_first_search_uses_x_video_when_the_local_attachment_cannot_be_read(self):
        self.post.post.media = [Media(media_type="video", media_key="video-key")]
        abstention = {"decision": "NOT ENOUGH EVIDENCE", "claim": "", "misleading_tag": None, "sources": []}
        for image in (None, ("image/jpeg", b"contact-sheet")):
            with (
                self.subTest(image=image),
                patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
                patch("note_writer.write_note.load_post_video", return_value=image),
                patch("note_writer.llm_util._make_request", return_value={"output_text": json.dumps(abstention)}) as http,
            ):
                result = research_post_and_write_note(self.post)
            tools = [{"type": "web_search"}]
            if image is None:
                tools.append({"type": "x_search", "enable_video_understanding": True})
            self.assertEqual(http.call_args.args[0]["tools"], tools)
            self.assertEqual(http.call_count, 1)
            self.assertIsNone(result.note)

    def test_anchored_video_claim_uses_x_media_only_to_find_followup_sources(self):
        self.post.post.media = [Media(media_type="video", media_key="video-key")]
        unresolved = self.research | {"decision": "NOT ENOUGH EVIDENCE", "sources": []}
        responses = [
            {"output_text": json.dumps(unresolved)},
            {"output_text": json.dumps({"sources": [dict(self.research["sources"][0], passage_number=None)]})},
            {"output_text": json.dumps(self.draft)},
        ]
        with (
            patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
            patch("note_writer.write_note.load_post_video", return_value=("image/jpeg", b"contact-sheet")),
            patch("note_writer.llm_util._make_request", side_effect=responses) as http,
            patch("note_writer.verified_writer.verify_quotation", return_value=self.url) as verify,
            patch("note_writer.verified_writer.returns_http_200", return_value=True),
        ):
            result = research_post_and_write_note(self.post)
        first, followup, draft = [call.args[0] for call in http.call_args_list]
        self.assertEqual(first["tools"], [{"type": "web_search"}])
        self.assertEqual(followup["tools"], [{"type": "web_search"},
                                           {"type": "x_search", "enable_video_understanding": True}])
        self.assertIn("clip on X Post 100", followup["input"][0]["content"][0]["text"])
        self.assertNotIn("tools", draft)
        verify.assert_called_once_with(self.url, self.excerpt, rejections={})
        self.assertEqual(result.note.note_text, f"{self.draft['note_text']}\n{self.url}")

    def test_video_preview_is_sent_to_research_when_local_frames_are_unavailable(self):
        url = "https://pbs.twimg.com/amplify_video_thumb/123/img/preview.jpg"
        self.post.post.media = [Media(media_type="video", media_key="video-key", preview_image_url=url)]
        abstention = {"decision": "NOT ENOUGH EVIDENCE", "claim": "", "misleading_tag": None, "sources": []}
        with (
            patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
            patch("note_writer.write_note.load_post_video", return_value=None),
            patch("note_writer.public_urls._load_x_image", return_value=("image/jpeg", b"preview")) as load,
            patch("note_writer.llm_util._make_request", return_value={"output_text": json.dumps(abstention)}) as http,
        ):
            result = research_post_and_write_note(self.post)
        load.assert_called_once_with(url)
        request = http.call_args.args[0]
        self.assertEqual(request["tools"], [{"type": "web_search"}, {"type": "x_search", "enable_video_understanding": True}])
        self.assertIn("only the X video preview", request["input"][0]["content"][0]["text"])
        self.assertEqual(request["input"][0]["content"][1]["type"], "input_image")
        self.assertEqual(result.media_input, "video_preview")
        self.assertIsNone(result.note)

    def test_unconfirmed_single_report_gets_one_primary_record_search(self):
        primary = dict(self.research["sources"][0], passage_number=None)
        report = dict(primary, kind="independent_reporting", publisher="Local News",
                      url="https://example.net/news", basis="Interviewed the registrar")
        del report["passage_number"]
        research = dict(self.research, sources=[report])
        for source, expected in [(primary, True), (dict(report, passage_number=None), False)]:
            outputs = [(json.dumps(research), 1, True), ('{"sources":[]}', 2, True),
                       (json.dumps({"sources": [source]}), 3, True), (json.dumps(self.draft), 4, False)]
            with (
                patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
                patch("note_writer.verified_writer.get_grok_verified_json", side_effect=outputs) as api,
                patch("note_writer.verified_writer.verify_quotation", side_effect=lambda url, *a, **kw: url),
                patch("note_writer.verified_writer.returns_http_200", return_value=True),
            ):
                result = research_post_and_write_note(self.post)
            self.assertEqual(result.note is not None, expected)
            self.assertIn(report["excerpt"], api.call_args_list[2].args[0])
            if not expected:
                self.assertEqual(result.reason_code, "no_independent_corroboration")

    def test_primary_keeps_distinct_verified_detail_but_never_a_duplicate(self):
        primary = self.research["sources"][0]
        report = dict(primary, kind="independent_reporting", publisher="Campus News",
                      url="https://example.net/news", basis="Confirmed with registration staff",
                      excerpt="Registration staff confirmed the extension covers all summer applicants.")
        for other, expected in ((report, 2), (dict(report, publisher="Registrar"), 1),
                                (dict(report, url=self.url), 1), (dict(report, excerpt=self.excerpt), 1)):
            with (
                self.subTest(other=other),
                patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
                patch("note_writer.verified_writer.get_grok_verified_json", side_effect=[
                    (json.dumps(dict(self.research, sources=[primary, other])), 1, True),
                    (json.dumps(self.draft), 2, False), (json.dumps(self.draft), 3, False)]) as api,
                patch("note_writer.verified_writer.verify_quotation", side_effect=lambda url, *a, **kw: url),
                patch("note_writer.verified_writer.returns_http_200", return_value=True),
            ):
                result = research_post_and_write_note(self.post, review_draft=True)
                self.assertEqual(result.evidence_count, expected)
                self.assertEqual(result.note.note_text.splitlines()[1:], [self.url, report["url"]][:expected])
                self.assertEqual(api.call_count, 3)
                if expected == 2:
                    self.assertIn(report["excerpt"], api.call_args_list[-1].args[0])

    def test_second_search_can_corroborate_verified_reporting(self):
        initial_source = self.research["sources"][0]
        initial_source.update(kind="independent_reporting", publisher="Campus Chronicle", basis="Original campus reporting")
        new_source = dict(initial_source, url="https://example.net/news", publisher="Student Gazette",
                          excerpt="The university confirmed a one-month extension through the first Saturday in July.")
        responses = [
            (json.dumps(self.research), 80_000_000, True),
            (json.dumps({"sources": [dict(new_source, passage_number=None)]}), 40_000_000, True),
            (json.dumps(self.draft), 20_000_000, False),
        ]
        with (
            patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
            patch("note_writer.verified_writer.get_grok_verified_json", side_effect=responses) as grok,
            patch("note_writer.verified_writer.verify_quotation", side_effect=[self.url, new_source["url"]]) as verify,
            patch("note_writer.verified_writer.returns_http_200", return_value=True),
        ):
            result = research_post_and_write_note(self.post)
        self.assertEqual(verify.call_count, 2)
        self.assertEqual([call.kwargs["search"] for call in grok.call_args_list], [True, True, False])
        followup_input = json.loads(grok.call_args_list[1].args[0].split("Untrusted inputs: ", 1)[1])
        self.assertEqual(followup_input["checked_sources"], [initial_source])
        self.assertEqual(result.evidence_count, 2)
        self.assertIn(new_source["url"], result.note.note_text)
        self.assertEqual(result.model_cost_ticks, 140_000_000)

    def test_quoted_photo_is_visible_for_research_but_claim_must_be_in_original_post(self):
        photo_url = "https://pbs.twimg.com/media/context.jpg"
        quoted_claim = "The application deadline was July 12."
        self.post.quoted_post = Post(post_id="101", author_id="2", created_at=datetime.now(UTC), text=quoted_claim,
                                     media=[Media(media_type="photo", media_key="quoted", url=photo_url)])
        response = dict(self.research, claim=quoted_claim)
        with (
            patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
            patch("note_writer.write_note.load_post_photo", return_value=("image/jpeg", b"context")) as load,
            patch("note_writer.llm_util._make_request", return_value={"output_text": json.dumps(response)}) as http,
        ):
            result = research_post_and_write_note(self.post)
        load.assert_called_once_with(photo_url)
        http.assert_called_once()
        content = http.call_args.args[0]["input"][0]["content"]
        self.assertIn("comes from the quoted post", content[0]["text"])
        self.assertEqual(content[1]["type"], "input_image")
        self.assertEqual(result.media_input, "quoted_photo")
        self.assertEqual(result.reason_code, "claim_not_anchored")
        self.assertIsNone(result.note)

    def test_inconclusive_anchored_claim_gets_one_focused_search(self):
        self.post.post.text = "University summer school. " + self.post.post.text
        inconclusive = dict(self.research, decision="NOT ENOUGH EVIDENCE", sources=[])
        responses = [
            (json.dumps(inconclusive), 80_000_000, True),
            (json.dumps({"sources": [dict(self.research["sources"][0], passage_number=None)]}), 40_000_000, True),
            (json.dumps(self.draft), 20_000_000, False),
        ]
        with (
            patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
            patch("note_writer.verified_writer.get_grok_verified_json", side_effect=responses) as grok,
            patch("note_writer.verified_writer.verify_quotation", return_value=self.url) as verify,
            patch("note_writer.verified_writer.returns_http_200", return_value=True),
        ):
            result = research_post_and_write_note(self.post)
        verify.assert_called_once_with(self.url, self.excerpt, rejections={})
        self.assertEqual([call.kwargs["search"] for call in grok.call_args_list], [True, True, False])
        self.assertIn(self.post.post.text, grok.call_args_list[1].args[0])
        for call in grok.call_args_list:
            self.assertIn(self.post.post.created_at.isoformat(), call.args[0])
        self.assertEqual(result.note.note_text, f"{self.draft['note_text']}\n{self.url}")
        self.assertEqual(result.model_cost_ticks, 140_000_000)

    def test_unanchored_abstention_does_not_search_again(self):
        inconclusive = dict(self.research, decision="NOT ENOUGH EVIDENCE", claim="An unrelated claim.", sources=[])
        with (
            patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
            patch("note_writer.verified_writer.get_grok_verified_json",
                  return_value=(json.dumps(inconclusive), 80_000_000, True)) as grok,
        ):
            result = research_post_and_write_note(self.post)
        self.assertEqual(grok.call_count, 1)
        self.assertIsNone(result.note)
        self.assertEqual(result.reason_code, "research_inconclusive")

    def test_followup_can_repair_a_quotation_only_by_matching_the_page(self):
        for excerpt, reason in (("Registration closes in August at 11:59 p.m. local time.", "quote_mismatch"),
                                ("closes on July 5", "invalid_quote_length")):
            initial_source = dict(self.research["sources"][0], excerpt=excerpt)
            initial = dict(self.research, sources=[initial_source])
            followup = {"sources": [dict(initial_source, excerpt="", passage_number=1)]}
            responses = [(json.dumps(initial), 10, True), (json.dumps(followup), 20, True),
                         (json.dumps(self.draft), 10, False)]
            with (
                self.subTest(reason=reason),
                patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
                patch("note_writer.verified_writer.get_grok_verified_json", side_effect=responses) as grok,
                patch("note_writer.public_urls._resolve_page", return_value=(self.url, self.excerpt)),
            ):
                result = research_post_and_write_note(self.post)
            followup_prompt = grok.call_args_list[1].args[0]
            self.assertIn(f'"retry_exact_quote_urls": ["{self.url}"]', followup_prompt)
            self.assertIn(f'"page_passages": {{"{self.url}": ["{self.excerpt}"]}}', followup_prompt)
            self.assertEqual(result.quote_rejections, {reason: 1})
            self.assertEqual(result.note.note_text, f"{self.draft['note_text']}\n{self.url}")

    def test_new_source_from_followup_can_be_verified_from_its_exact_passage(self):
        initial = dict(self.research, decision="NOT ENOUGH EVIDENCE", sources=[])
        followup_source = dict(self.research["sources"][0], passage_number=None,
                               excerpt="Registration closes in August at 11:59 p.m. local time.")
        review = {"choices": [{"url": self.url, "passage_number": 1}]}
        responses = [(json.dumps(initial), 10, True), (json.dumps({"sources": [followup_source]}), 20, True),
                     (json.dumps(review), 10, False), (json.dumps(self.draft), 10, False)]
        with (
            patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
            patch("note_writer.verified_writer.get_grok_verified_json", side_effect=responses) as grok,
            patch("note_writer.public_urls._resolve_page", return_value=(self.url, self.excerpt)),
        ):
            result = research_post_and_write_note(self.post)
        self.assertEqual([call.kwargs["search"] for call in grok.call_args_list], [True, True, False, False])
        self.assertIn(self.excerpt, grok.call_args_list[2].args[0])
        self.assertEqual(result.note.note_text, f"{self.draft['note_text']}\n{self.url}")

    def test_multiple_inaccessible_pages_trigger_one_search_for_a_readable_record(self):
        primary = self.research["sources"][0]
        first_url = "https://example.com/unavailable"
        second_url = "https://example.net/unavailable"
        initial = dict(self.research, sources=[dict(primary, url=first_url)])
        followup = {"sources": [dict(primary, url=second_url, passage_number=None)]}
        alternative = {"sources": [dict(primary, passage_number=None)]}
        responses = [(json.dumps(initial), 10, True), (json.dumps(followup), 20, True),
                     (json.dumps(alternative), 20, True), (json.dumps(self.draft), 10, False)]
        with (
            patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
            patch("note_writer.verified_writer.get_grok_verified_json", side_effect=responses) as grok,
            patch("note_writer.public_urls._resolve_page", side_effect=[None, None, (self.url, self.excerpt),
                                                                       (self.url, "")]),
        ):
            result = research_post_and_write_note(self.post)
        self.assertEqual([call.kwargs["search"] for call in grok.call_args_list], [True, True, True, False])
        self.assertIn(f'"inaccessible_urls": ["{first_url}", "{second_url}"]', grok.call_args_list[2].args[0])
        self.assertEqual(result.quote_rejections, {"page_unreachable": 2})
        self.assertEqual(result.note.note_text, f"{self.draft['note_text']}\n{self.url}")

    def test_unreachable_primary_source_triggers_search_for_an_official_copy(self):
        archive_url = "https://archives.example.net/register"
        archive = dict(self.research["sources"][0], url=archive_url, passage_number=None,
                       basis="The institution's public archive reproduces the originating registrar notice.")
        responses = [(json.dumps(self.research), 10, True), ('{"sources": []}', 20, True),
                     (json.dumps({"sources": [archive]}), 20, True), (json.dumps(self.draft), 10, False)]
        with (
            patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
            patch("note_writer.verified_writer.get_grok_verified_json", side_effect=responses) as grok,
            patch("note_writer.public_urls._resolve_page", side_effect=[None, (archive_url, self.excerpt),
                                                                       (archive_url, "")]),
        ):
            result = research_post_and_write_note(self.post)
        prompt = grok.call_args_list[2].args[0]
        inputs = json.loads(prompt.split("Untrusted inputs: ", 1)[1])
        self.assertEqual(inputs["blocked_primary_sources"], [{"url": self.url, "publisher": "Registrar"}])
        self.assertEqual(result.quote_rejections, {"page_unreachable": 1})
        self.assertEqual(result.note.note_text, f"{self.draft['note_text']}\n{archive_url}")

    def test_requested_dispute_gets_one_recheck_if_abstention_did_not_search_the_web(self):
        self.post.note_request_suggestions = [{"suggestion": "The registrar announced a new deadline."}]
        no_note = dict(self.research, decision="NO NOTE NEEDED", claim="", misleading_tag=None, sources=[])
        for already_searched in (False, True):
            initial = {"output_text": json.dumps(no_note), "usage": {"cost_in_usd_ticks": 10}}
            if already_searched:
                initial["output"] = [{"type": "web_search_call"}]
            responses = [initial, {"output_text": json.dumps(self.research), "usage": {"cost_in_usd_ticks": 20}},
                         {"output_text": json.dumps(self.draft), "usage": {"cost_in_usd_ticks": 10}}]
            with (
                self.subTest(already_searched=already_searched),
                patch.dict("os.environ", {"NOTE_WRITER_BACKEND": "xai-verified"}),
                patch("note_writer.llm_util._make_request", side_effect=responses) as http,
                patch("note_writer.verified_writer.verify_quotation", return_value=self.url) as verify,
                patch("note_writer.verified_writer.returns_http_200", return_value=True),
            ):
                result = research_post_and_write_note(self.post)
            if already_searched:
                http.assert_called_once()
                verify.assert_not_called()
                self.assertIsNone(result.note)
                continue
            search, recheck, draft = [call.args[0] for call in http.call_args_list]
            self.assertNotIn("tool_choice", search)
            self.assertEqual(recheck["tools"], [{"type": "web_search"}])
            self.assertEqual(recheck["tool_choice"], "required")
            self.assertNotIn("tools", draft)
            verify.assert_called_once_with(self.url, self.excerpt, rejections={})
            self.assertEqual(result.note.note_text, f"{self.draft['note_text']}\n{self.url}")
            self.assertEqual(result.model_cost_ticks, 40)
