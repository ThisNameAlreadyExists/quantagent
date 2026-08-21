import unittest
from datetime import datetime, timedelta

from policy import RuleBasedPolicyAnalyzer, decay


class TestPolicy(unittest.TestCase):

    def setUp(self):
        self.analyzer = RuleBasedPolicyAnalyzer()
        self.now = datetime(2025, 6, 2, 9, 0)

    def test_positive(self):
        p = self.analyzer.analyze("国家出台政策支持半导体产业发展，加大投入，鼓励创新",
                                  source="财联社", published_at=self.now)
        self.assertGreater(p.sentiment_score, 0)
        self.assertEqual(p.direction, "利好")
        self.assertIn("半导体", p.sectors)
        self.assertGreater(p.confidence, 0.5)

    def test_negative(self):
        p = self.analyzer.analyze("证监会收紧程序化交易监管，限制高频申报，严厉处罚违规",
                                  source="上证报", published_at=self.now)
        self.assertLess(p.sentiment_score, 0)
        self.assertEqual(p.direction, "利空")

    def test_neutral(self):
        p = self.analyzer.analyze("今日天气晴朗，适合出行", published_at=self.now)
        self.assertEqual(p.sentiment_score, 0)
        self.assertEqual(p.direction, "中性")

    def test_low_confidence_needs_review(self):
        p = self.analyzer.analyze("某地举办行业会议", published_at=self.now)
        self.assertTrue(p.needs_review)
        self.assertLess(p.confidence, 0.5)

    def test_decay(self):
        self.assertAlmostEqual(decay(1.0, self.now, self.now), 1.0)
        d3 = decay(1.0, self.now - timedelta(days=3), self.now, tau_days=3.0)
        self.assertAlmostEqual(d3, 0.36787944117144233, places=6)  # exp(-1)
        d10 = decay(1.0, self.now - timedelta(days=10), self.now, tau_days=3.0)
        self.assertLess(d10, d3)  # monotonic decreasing


if __name__ == "__main__":
    unittest.main()
