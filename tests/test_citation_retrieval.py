import unittest
from unittest.mock import patch

from note_writer import public_urls as urls


class CitationRetrievalTests(unittest.TestCase):
    url = "https://example.org/news"

    def passages(self, html, query):
        parser = urls._PageText()
        parser.feed(html)
        parser.close()
        page = (self.url, "".join(parser.parts))
        with patch.object(urls, "_resolve_page", return_value=page):
            passages = urls.citation_passages(self.url, query)
            for passage in passages:
                self.assertEqual(urls.verify_quotation(self.url, passage), self.url)
            return passages

    def test_only_transient_reads_are_retried_once(self):
        text = "The official registration deadline is July 5."
        with patch.object(urls, "_get", side_effect=[TimeoutError(), (200, None, text)]) as read:
            self.assertEqual(urls.verify_quotation(self.url, text), self.url)
            self.assertEqual(read.call_count, 2)
        for status in (403, 404, 429):
            rejected = {}
            with patch.object(urls, "_get", return_value=(status, None, "")) as read:
                self.assertIsNone(urls.verify_quotation(self.url, text, rejections=rejected))
                read.assert_called_once()
                self.assertEqual(rejected[self.url], f"http_{status}")

    def test_implicit_head_end_and_inline_entities(self):
        html = """<head><title>Archive</title><body>
            <script>Library hours are available on weekends.</script>
            <p>The <b>library</b>&rsquo;s arts &amp; crafts room opens&nbsp;Monday.</p>"""
        self.assertEqual(self.passages(html, "library"),
                         ["The library’s arts & crafts room opens Monday."])

    def test_short_adjacent_cells_preserve_order(self):
        html = "<table><tr><th>Eastside library</th><td>Closed until May 5</td></tr></table>"
        self.assertEqual(self.passages(html, "Eastside"), ["Eastside library Closed until May 5"])

    def test_long_sentence_contains_complete_fact_across_window_boundary(self):
        fact = "Eastside library will reopen on Monday"
        html = "<p>" + "background " * 39 + fact + " details" * 85 + "</p>"
        passages = self.passages(html, fact)
        self.assertIn(fact, passages[0])

    def test_long_unspaced_sentence(self):
        fact = "図書館の開館日は来週の火曜日です"
        passages = self.passages("<p>" + "あ" * 445 + fact + "い" * 500 + "</p>", fact)
        self.assertIn(fact, passages[0])

    def test_punctuation_and_short_final_sentence_are_retained(self):
        fact = "The council confirmed the new date. “Monday!”"
        html = "<p>" + "This is unrelated background information. " * 15 + fact + "</p>"
        self.assertEqual(self.passages(html, "Monday"), [fact])

    def test_matching_does_not_rewrite_quotes_or_skip_intervening_text(self):
        text = "The library’s new wing will remain closed until Monday."
        with patch.object(urls, "_resolve_page", return_value=(self.url, text)):
            for altered in [text.replace("’", "'"), text.replace("new wing ", ""), "closed"]:
                self.assertIsNone(urls.verify_quotation(self.url, altered))

    def test_iri_target_preserves_existing_escapes_and_query_delimiters(self):
        with patch.object(urls, "_public_addresses", return_value=("192.0.2.1",)):
            target = urls._url_connection("https://example.org/市%2F?a=café&b=1#section")[-1]
        self.assertEqual(target, "/%E5%B8%82%2F?a=caf%C3%A9&b=1")
