import json
import unittest
from dailynews import idea_novelty


class NoveltyTest(unittest.TestCase):
    old = {"title":"画面枠の反射低減用微細テクスチャ",
           "desc":"スクリーンを搭載する。開発案として、枠に微細な凹凸を設ける。反射を弱めて表示を見やすくすることを狙う。輝度で比較する。"}
    new = {"title":"別車種の表示枠", "proposal":"外周に微細な凹凸を加工する。", "benefit":"画面の反射を抑える。"}

    def test_news_fact_excluded_and_literal_evidence_checked(self):
        self.assertNotIn("搭載", "".join(idea_novelty.outline(self.old)))
        decisions = iter([{"match":1,"reason":"凹凸で反射を低減"},
                          {"sameMechanism":True,"sameTask":True,"newQuote":"微細な凹凸","oldQuote":"微細な凹凸"}])
        reason = idea_novelty.conflict(self.new, [self.old], lambda _: json.dumps(next(decisions)), json.loads)
        self.assertIn(self.old["title"], reason)

    def test_bezel_texture_repetition_even_when_model_wording_changes(self):
        next_idea = {**self.new, "title":"17インチタッチスクリーン枠の反射低減案"}
        reason = idea_novelty.conflict(next_idea, [self.old], lambda _: self.fail("明示的な一致はモデル不要"), json.loads)
        self.assertIn("凹凸による反射低減",reason)

    def test_one_common_design_feature_is_insufficient(self):
        decisions = iter([{"match":1},{"sameMechanism":True,"sameTask":False}])
        self.assertEqual(idea_novelty.conflict(self.new, [self.old], lambda _: json.dumps(next(decisions)), json.loads),"")
        self.assertEqual(idea_novelty.repeated_method(self.new, [self.old]), "")
        self.assertIn("凹凸",idea_novelty.repeated_method(self.new, [self.old,self.old]))
