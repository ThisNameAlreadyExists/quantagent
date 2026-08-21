import unittest
from datetime import datetime, timedelta

from policy import PolicyParse
from recommender import FundFlow, Recommender, TechnicalSignal

NOW = datetime(2025, 6, 2, 9, 0)

SECTOR_MAP = {"半导体": ["600584.SH"], "新能源": ["300750.SZ"]}
UNIVERSE = ["600584.SH", "300750.SZ", "600036.SH"]


def make_policy(score: float, sector: str, hours_ago: float, confidence: float = 0.9):
    return PolicyParse(
        policy_id="p", source="财联社", text="支持产业发展",
        published_at=NOW - timedelta(hours=hours_ago),
        sentiment_score=score, direction="利好" if score > 0 else "利空",
        confidence=confidence, sectors=[sector], keywords=["支持"])


class TestRecommender(unittest.TestCase):

    def test_policy_lifts_matching_sector(self):
        rec = Recommender(SECTOR_MAP)
        p = make_policy(0.9, "半导体", 2)
        flows = {"600584.SH": FundFlow("600584.SH", 2e6, 1e5, 2)}
        techs = {"600584.SH": TechnicalSignal("600584.SH", True, True, 1.8)}
        top = rec.recommend(UNIVERSE, [p], flows, techs, NOW, top_k=3)
        self.assertEqual(top[0].instrument, "600584.SH")
        self.assertIn("政策面", top[0].cot)

    def test_negative_policy_demotes(self):
        rec = Recommender(SECTOR_MAP)
        p = make_policy(-0.9, "半导体", 2)
        top = rec.recommend(UNIVERSE, [p], {}, {}, NOW, top_k=3)
        self.assertEqual(top[-1].instrument, "600584.SH")  # 负分垫底

    def test_scores_bounded(self):
        rec = Recommender(SECTOR_MAP)
        p = make_policy(0.9, "半导体", 2)
        flows = {u: FundFlow(u, 5e6, 2e5, 4) for u in UNIVERSE}
        techs = {u: TechnicalSignal(u, True, True, 2.0) for u in UNIVERSE}
        top = rec.recommend(UNIVERSE, [p], flows, techs, NOW, top_k=3)
        for r in top:
            self.assertGreaterEqual(r.score, -1.0)
            self.assertLessEqual(r.score, 1.0)
            self.assertIn("【风险】", r.cot)

    def test_decay_reduces_old_policy(self):
        rec = Recommender(SECTOR_MAP)
        old = make_policy(0.9, "半导体", 24 * 10)  # 10 天前
        self.assertLess(rec._policy_score("600584.SH", [old], NOW), 0.9)

    def test_top_k(self):
        rec = Recommender(SECTOR_MAP)
        top = rec.recommend(UNIVERSE, [make_policy(0.5, "半导体", 1)],
                            {}, {}, NOW, top_k=2)
        self.assertLessEqual(len(top), 2)


if __name__ == "__main__":
    unittest.main()
