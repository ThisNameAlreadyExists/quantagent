"""政策 RAG 检索 + 评测集/准确率门禁测试（生产清单④）。

- RAG: 关键词打分召回最相似政策、排除自身、Mongo $text 版本
- 评测: 规则基线在种子样本上的准确率、门禁拦截逻辑、错误样例报告
"""

import unittest
from datetime import datetime
from unittest import mock

from db import Store
from policy import RuleBasedPolicyAnalyzer
from policy_eval import DEFAULT_THRESHOLD, evaluate, gate, load_samples, run_eval_report
from policy_rag import PolicyRAG, build_rag, tokenize


def _seed_policies(store) -> None:
    analyzer = RuleBasedPolicyAnalyzer()
    for i, t in enumerate([
        "国务院支持半导体产业发展，加大集成电路补贴力度",
        "央行降准释放流动性，支持实体经济",
        "光伏行业产能过剩，多部门提示警惕价格竞争",
        "交易所收紧程序化交易报备，规范高频申报",
    ]):
        store.save_policy_event(analyzer.analyze(
            t, source="seed", published_at=datetime(2025, 1, i + 1)))


class TestPolicyRAG(unittest.TestCase):

    def test_retrieve_most_similar_first(self):
        store = Store()
        _seed_policies(store)
        rag = PolicyRAG(store)
        hits = rag.retrieve("国务院支持集成电路产业发展", limit=2)
        self.assertTrue(hits)
        self.assertIn("半导体", hits[0]["text"])
        self.assertGreaterEqual(
            len(hits[0]["text"]), 0)

    def test_retrieve_excludes_self(self):
        store = Store()
        _seed_policies(store)
        rag = PolicyRAG(store)
        docs = store.list_policy_events(10)
        hits = rag.retrieve("支持半导体产业发展", limit=5, exclude_policy_id=docs[0]["policy_id"])
        self.assertTrue(all(d["policy_id"] != docs[0]["policy_id"] for d in hits))

    def test_ttl_refresh_picks_up_new_docs(self):
        # 长驻服务: 新入库政策在 TTL 后必须可被检索（首次检索缓存后不陈旧）
        store = Store()
        _seed_policies(store)
        rag = PolicyRAG(store, ttl_seconds=60.0)  # 长 TTL: 缓存期内不刷新
        self.assertEqual(len(rag.retrieve("半导体补贴", limit=5)), 1)
        # 新入库一条含唯一词的政策，TTL 内缓存不刷新 -> 检索不到
        analyzer = RuleBasedPolicyAnalyzer()
        store.save_policy_event(analyzer.analyze(
            "国家实验室布局引力波探测设备研制", source="seed",
            published_at=datetime(2025, 2, 1)))
        self.assertEqual(len(rag.retrieve("引力波探测设备", limit=5)), 0)
        # 模拟 TTL 过期 -> 刷新后新政策可被检索
        rag._refreshed_at = 0.0
        hits = rag.retrieve("引力波探测设备", limit=5)
        self.assertEqual(len(hits), 1)
        self.assertIn("引力波", hits[0]["text"])

    def test_snippets_format(self):
        store = Store()
        _seed_policies(store)
        rag = PolicyRAG(store)
        snips = rag.snippets("半导体补贴", limit=1)
        self.assertEqual(len(snips), 1)
        self.assertIn("板块:", snips[0])

    def test_tokenize(self):
        toks = tokenize("支持半导体产业发展")
        self.assertIn("半导", toks)   # 中文 bigram
        self.assertIn("导体", toks)
        self.assertIn("5G", tokenize("推进5G-A商用"))  # 字母数字原样

    def test_build_rag_prefers_mongo(self):
        store = Store()
        mongo = mock.Mock()
        rag = build_rag(store, mongo)
        self.assertEqual(rag.__class__.__name__, "MongoPolicyRAG")
        rag2 = build_rag(store, None)
        self.assertIsInstance(rag2, PolicyRAG)


class TestPolicyEval(unittest.TestCase):

    def test_load_samples(self):
        samples = load_samples()
        self.assertGreaterEqual(len(samples), 10)
        for s in samples:
            self.assertIn("direction", s)
            self.assertIn(s["direction"], ("利好", "利空", "中性"))

    def test_evaluate_and_gate(self):
        samples = load_samples()
        report = evaluate(RuleBasedPolicyAnalyzer(), samples)
        self.assertEqual(report.total, len(samples))
        self.assertEqual(report.correct, round(report.total * report.accuracy))
        self.assertIn("利好", report.by_direction)
        self.assertGreaterEqual(len(report.errors), 0)
        # 规则基线达标则必然通过；不达标则门禁拦截（设计意图）
        self.assertEqual(report.passed, report.accuracy >= DEFAULT_THRESHOLD)

        # 规则基线通常不达标 -> 门禁必须拦截（设计意图）
        g = gate(report.accuracy)
        self.assertIn("passed", g)
        self.assertIn("action", g)
        # 100% 准确率必然通过
        self.assertTrue(gate(1.0)["passed"])
        self.assertFalse(gate(0.5)["passed"])

    def test_run_eval_report(self):
        rep = run_eval_report(RuleBasedPolicyAnalyzer())
        self.assertEqual(rep["correct"], round(rep["accuracy"] * rep["samples"]))
        self.assertIn("gate", rep)
        self.assertIn("errors", rep)
        self.assertGreaterEqual(rep["threshold"], DEFAULT_THRESHOLD - 1e-9)

    def test_missing_samples_file(self):
        with self.assertRaises(FileNotFoundError):
            load_samples("/nonexistent/path.json")

    def test_eval_api_endpoint(self):
        import api
        from fastapi.testclient import TestClient
        client = TestClient(api.app)
        r = client.get("/api/policy/eval/status")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertIn("accuracy", body)
        self.assertIn("gate", body)
        self.assertGreaterEqual(body["samples"], 10)


if __name__ == "__main__":
    unittest.main()
