import json
import unittest
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import classify_papers, fetch_arxiv as fetch, update_papers


class FeedTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "papers.json"
        self.enterContext(patch.object(fetch, "sleep"))
        self.open = self.enterContext(patch.object(fetch.urllib.request, "urlopen"))

    def test_transient_failures_retry(self):
        for error in (TimeoutError(), IncompleteRead(b"x"), HTTPError("url", 503, "", {}, None)):
            with self.subTest(error=error):
                self.open.side_effect = [error, BytesIO(b"ok")]
                self.assertEqual(fetch.fetch_feed(fetch.API_URL), b"ok")

    def test_read_timeout_then_oai(self):
        response = self.open.return_value.__enter__.return_value
        response.read.side_effect = TimeoutError()
        xml = f"""<OAI-PMH xmlns="{fetch.OAI_NS}"><ListRecords><record><metadata>
            <arXiv xmlns="{fetch.OAI_ARXIV_NS}"><id>fixture</id>
            <title>Quantum computing test</title><created>2026-01-01</created>
            </arXiv></metadata></record></ListRecords></OAI-PMH>"""
        with patch.object(fetch, "MAX_RESULTS", 1):
            self.open.side_effect = [self.open.return_value, self.open.return_value, BytesIO(xml.encode())]
            self.assertTrue(fetch.update_feed(self.path))
        self.assertEqual(json.loads(self.path.read_text())[0]["id"], "fixture")
        self.assertTrue(self.open.call_args.args[0].full_url.startswith(fetch.OAI_URL))

    def test_no_retry_for_406(self):
        self.open.side_effect = HTTPError("url", 406, "", {}, None)
        self.assertIsNone(fetch.fetch_feed(fetch.API_URL))
        self.assertEqual(self.open.call_count, 1)

    def test_unavailable_sources_preserve_snapshot_and_skip_processing(self):
        self.path = self.path.parent / "data" / "papers.json"
        self.path.parent.mkdir()
        original = b'[{"id":"fixture","title":"Test","extra":true}]'
        self.path.write_bytes(original)
        self.open.return_value.__enter__.return_value.read.return_value = b"<broken"
        with patch.object(update_papers, "PROJECT_ROOT", self.path.parent.parent), \
                patch.object(fetch, "OAI_LOOKBACK_DAYS", 1), \
                patch.object(update_papers, "run_step") as step:
            self.assertEqual(update_papers.main(), 0)
            step.assert_not_called()
        self.assertEqual(self.path.read_bytes(), original)

    def test_partial_feed_without_valid_snapshot_fails(self):
        self.path.write_text("[{}]")
        self.open.return_value.__enter__.return_value.read.return_value = (
            f'<feed xmlns="{fetch.ATOM_NS}"><entry><id>https://arxiv.org/abs/fixture</id>'
            '<title>Test</title></entry></feed>'
        ).encode()
        with patch.object(fetch, "fetch_oai_entries", return_value=[]) as fallback:
            with self.assertRaises(RuntimeError):
                fetch.update_feed(self.path)
            fallback.assert_called_once()
        self.assertEqual(self.path.read_text(), "[{}]")


class ClassificationTests(unittest.TestCase):
    def test_ions_word_boundary(self):
        for text, expected in [("simulations and correlations", False), ("cold ions.", True),
                               ("trapped-ion device", True), ("ion-trap hardware", True)]:
            tags = classify_papers.find_tags(text, classify_papers.PLATFORM_RULES)
            self.assertEqual("Trapped Ions" in tags, expected, text)
