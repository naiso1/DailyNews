import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from dailynews import report_ideas as reports


class ReportIdeasTest(unittest.TestCase):
    article = {"newsId":"jp123", "title":"表皮パネルの接着", "desc":"表面材を比較"}
    method = {"key":"1"*32, "verified":True, "document":"Example__Test.pdf", "page":3,
              "topics":[["表皮"],["パネル"]], "publicHint":"見本片での評価"}

    def lookup(self, response, entry=None):
        with patch.object(reports.subprocess, "run", return_value=SimpleNamespace(stdout=json.dumps(response))):
            return reports.retrieve("2026-12-08", self.article, entry or self.method, None, None)

    def test_first_issue_and_history(self):
        self.assertFalse(reports.eligible("2026-12-07"))
        self.assertFalse(reports.eligible("2026-12-07〜2026-12-08"))
        self.assertTrue(reports.eligible("2026-12-08"))
        items = {"jp":[self.article]}
        self.assertEqual(reports.select("2026-12-08", items, [self.method])[2], self.method)
        self.assertIsNone(reports.select("2026-12-08", items, [self.method], [self.method["key"]]))

    def test_provenance(self):
        self.assertEqual(self.lookup({"status":"REPORT_AUTH_REQUIRED"}), self.method)
        self.assertIsNone(self.lookup({"status":"REPORT_AUTH_REQUIRED"}, reports.directions()[0]))
        self.assertIsNone(self.lookup({"status":"done","refs":[{"document":"Other.pdf","page":3}]}))
        self.assertIsNone(self.lookup({"status":"done","refs":[{"document":"Example Test.pdf","page":4}]}))
        self.assertEqual(self.lookup({"status":"done","refs":[{"document":"Example Test.pdf","page":3}]}), self.method)
