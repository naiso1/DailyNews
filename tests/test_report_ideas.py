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

    def test_candidates_cover_two_slots_each_plus_one_spare_and_history(self):
        groups = {c: [dict(self.article, newsId=c+str(k)) for k in range(5)]
                  for c in ("jp", "cn", "in", "us", "eu")}
        selected = reports.select_choices("2026-12-24", groups, [self.method])
        self.assertEqual(len(set(item["newsId"] for _, item, _ in selected)), 15)
        self.assertEqual({c for c, _, _ in selected[:5]}, set(groups))
        for c in groups:
            self.assertEqual(sum(k == c for k, _, _ in selected), 3)
        dates = '\n date: "2026-12-23",\n date: "2026-11-24",\n date: "2026-11-23",'
        self.assertEqual(len(reports.recent_issues(dates, "2026-12-24")), 2)

    def test_copilot_only_gets_generalised_method_and_local_review_still_required(self):
        article = dict(self.article, desc="内装パネルに表皮を接着した。")
        method = dict(self.method, finding="非公開の試験条件")
        candidate = {"title":"継ぎ目を隠す内装パネル", "sourceFact":article["desc"],
                     "proposal":"表皮の端を溝に収める案だ。", "benefit":"段差を減らすことを目指す。",
                     "verification":"溝の有無で表面の段差を比べる。", "sourceNewsIds":[article["newsId"]],
                     "sourceQuotes":[{"sourceId":article["newsId"],"quote":article["desc"]}]}
        draft = json.dumps({"ideas":[candidate]})
        review = json.dumps({"reviews":[{"index":0, **dict.fromkeys(reports.idea_quality.CHECKS, True)}]})
        for result, approved in [(("DONE", draft), True), (("WORKER_TIMEOUT", ""), True), (("DONE",draft), False)]:
            with self.subTest(code=result[0], approved=approved), patch.object(
                    reports.article_summaries, "_run_worker", return_value=result) as worker:
                def local(prompt):
                    if "ページで確認した知見" in prompt:
                        return json.dumps({"matched":approved})
                    return draft if "sourceQuotesは原文" in prompt else review
                ideas = reports.propose("2026-12-24", "jp", article, method, [], local, json.loads,
                                        lambda items, *a, **k: items, live=False)
                worker.assert_called_once()
                prompt = worker.call_args.args[0]
                self.assertIn(method["publicHint"], prompt)
                for field in ("finding", "document", "key"):
                    self.assertNotIn(method[field], prompt)
                self.assertEqual(len(ideas), int(approved))
                if approved:
                    self.assertTrue(reports.idea_quality.is_reviewed(ideas[0], [article]))
                    self.assertNotIn(candidate["verification"], ideas[0]["desc"])
                    self.assertEqual(ideas[0]["reportKey"],method["key"])
