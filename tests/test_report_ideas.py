import json
import unittest
import tempfile
from pathlib import Path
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
        self.assertEqual(reports.select_choices("2026-12-08", items, [self.method])[0][2], self.method)
        self.assertEqual(reports.select_choices("2026-12-08", items, [self.method], [self.method["key"]]), [])

    def test_candidates_span_regions_and_offline_uses_only_verified_pages(self):
        group = {"jp": [self.article], "cn": [{**self.article, "newsId": "cn2"}],
                 "eu": [{"newsId": "eu3", "title": "車内のタッチ操作パネル"}]}
        live = reports.select_choices("2026-12-09", group, [self.method])
        self.assertEqual({country for country, _, _ in live}, {"jp", "cn", "eu"})
        offline = reports.select_choices("2026-12-09", group, [self.method], live=False)
        self.assertEqual({country for country, _, _ in offline}, {"jp", "cn"})
        with patch.object(reports.subprocess, "run", side_effect=AssertionError):
            self.assertIs(reports.retrieve("2026-12-09", self.article, self.method, None, None, live=False), self.method)

    def test_unknown_passage_never_validates_another_page(self):
        reply = {"status":"done", "refs":[{"document":"A.pdf", "page":3}],
                 "evidence":[{"document":"B.pdf", "page":3, "passage":"車室内で輝度を比較した"}]}
        self.assertIsNone(self.lookup(reply, reports.directions()[0]))

    def test_matching_page_of_several_is_bound_to_generalized_method(self):
        refs = [{"document":"A.pdf","page":1},{"document":"B.pdf","page":7}]
        reply = {"status":"done", "refs":refs, "evidence":[{**refs[1],"passage":"画面中央と周辺の輝度を測定した。"}]}
        checked = {"supported":True,"finding":"光を測る位置を分けて差を確認している。",
                   "publicHint":"見え方の差を減らすよう表示面の配光を設計する。"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(reports.os.environ, LOCALAPPDATA=tmp), patch.object(
                reports.subprocess, "run", return_value=SimpleNamespace(stdout=json.dumps(reply))):
            (Path(tmp)/"DailyNewsRuntime"/"report-ideas").mkdir(parents=True)
            value = reports.retrieve("2026-12-09",self.article,reports.directions()[0],lambda _:json.dumps(checked),json.loads)
            self.assertEqual((value["document"],value["page"],value["publicHint"]),("B.pdf",7,checked["publicHint"]))

    def test_provenance(self):
        self.assertEqual(self.lookup({"status":"REPORT_AUTH_REQUIRED"}), self.method)
        self.assertIsNone(self.lookup({"status":"REPORT_AUTH_REQUIRED"}, reports.directions()[0]))
        self.assertIsNone(self.lookup({"status":"done","refs":[{"document":"Other.pdf","page":3}]}))
        self.assertIsNone(self.lookup({"status":"done","refs":[{"document":"Example Test.pdf","page":4}]}))
        self.assertEqual(self.lookup({"status":"done","refs":[{"document":"Example Test.pdf","page":3}]}), self.method)
