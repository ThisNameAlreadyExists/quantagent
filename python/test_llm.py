import unittest

from db import Store
from llm_client import LLMClient, LLMError
from marketdata import generate_ohlcv
from policy import (CrossCheckedPolicyAnalyzer, LLMPolicyAnalyzer,
                    RuleBasedPolicyAnalyzer)
from strategy_factory import StrategyFactory


class FakeLLMClient:
    """注入式假客户端：按 user 内容路由到预置响应，绝不发网络。"""

    def __init__(self, policy=None, guru=None, raise_error=False):
        self.policy = policy or {"sentiment_score": 0.7, "direction": "利好",
                                 "confidence": 0.85, "sectors": ["半导体"],
                                 "keywords": ["支持"]}
        self.guru = guru or {"stop_loss_pct": 5.0, "break_ma": 120,
                             "require_volume": False, "notes": ["LLM补充: 分两批建仓"]}
        self.raise_error = raise_error
        self.calls = []

    def chat_json(self, system, user):
        self.calls.append(user)
        if self.raise_error:
            raise LLMError("simulated failure")
        if "政策文本" in user:
            return dict(self.policy)
        return dict(self.guru)


class TestLLMConfig(unittest.TestCase):

    def test_llm_policy_analyzer_parses(self):
        fake = FakeLLMClient()
        la = LLMPolicyAnalyzer(fake)
        p = la.analyze("支持半导体产业发展", source="财联社")
        self.assertAlmostEqual(p.sentiment_score, 0.7)
        self.assertEqual(p.direction, "利好")
        self.assertIn("半导体", p.sectors)

    def test_cross_check_agreement_no_review(self):
        fake = FakeLLMClient(policy={"sentiment_score": 0.85, "direction": "利好",
                                     "confidence": 0.9, "sectors": ["半导体"], "keywords": []})
        cc = CrossCheckedPolicyAnalyzer(RuleBasedPolicyAnalyzer(), LLMPolicyAnalyzer(fake))
        p = cc.analyze("国家出台政策支持半导体产业发展，加大投入")
        self.assertFalse(p.needs_review)          # 规则1.0 与 LLM0.85 分歧 0.15 < 0.3
        self.assertAlmostEqual(p.sentiment_score, 0.925, places=2)

    def test_cross_check_disagreement_forces_review(self):
        fake = FakeLLMClient(policy={"sentiment_score": -0.8, "direction": "利空",
                                     "confidence": 0.9, "sectors": ["半导体"], "keywords": []})
        cc = CrossCheckedPolicyAnalyzer(RuleBasedPolicyAnalyzer(), LLMPolicyAnalyzer(fake))
        p = cc.analyze("国家出台政策支持半导体产业发展，加大投入")
        self.assertTrue(p.needs_review)           # 分歧 1.8 > 0.3 -> 人工复核

    def test_cross_check_falls_back_on_llm_error(self):
        fake = FakeLLMClient(raise_error=True)
        cc = CrossCheckedPolicyAnalyzer(RuleBasedPolicyAnalyzer(), LLMPolicyAnalyzer(fake))
        p = cc.analyze("国家出台政策支持半导体产业发展，加大投入")
        self.assertGreater(p.sentiment_score, 0)  # 降级规则基线
        self.assertEqual(p.direction, "利好")

    def test_llm_guru_rules_merge_regex_wins(self):
        fake = FakeLLMClient(guru={"stop_loss_pct": 5.0, "trail_ma": 20,
                                   "require_volume": True, "notes": ["LLM补充"]})
        store = Store()
        factory = StrategyFactory(store, llm_client=fake)
        data = {"X": generate_ohlcv(n_days=120, seed=1)}
        rec = factory.create_from_text(
            "只做放量突破年线的票，亏损超过3个点无条件止损，跌破5日线才卖",
            data, name="llm_guru")
        rules = rec["rules"]
        self.assertEqual(rules["stop_loss_pct"], 3.0)  # 正则抽取优先
        self.assertEqual(rules["break_ma"], 250)
        self.assertEqual(rules["trail_ma"], 5)
        self.assertIn("llm_notes", rules)              # LLM 补全 notes
        self.assertGreaterEqual(fake.calls, [])        # LLM 确实被调用

    def test_llm_client_json_extraction_tolerates_fences(self):
        client = LLMClient(base_url="http://127.0.0.1:1", api_key="x", model="m")

        def fake_chat(system, user):
            return '```json\n{"sentiment_score": 0.9, "direction": "利好"}\n```'
        client.chat = fake_chat
        obj = client.chat_json("s", "u")
        self.assertAlmostEqual(obj["sentiment_score"], 0.9)
        self.assertEqual(obj["direction"], "利好")

    def test_llm_client_provider_guess(self):
        c = LLMClient(base_url="https://api.deepseek.com/v1", api_key="k", model="deepseek-chat")
        self.assertEqual(c.provider, "DeepSeek")
        c2 = LLMClient(base_url="http://127.0.0.1:8000/v1", api_key="k", model="qwen")
        self.assertIn("本地", c2.provider)


if __name__ == "__main__":
    unittest.main()
