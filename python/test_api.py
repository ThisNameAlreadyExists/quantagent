import unittest

from fastapi.testclient import TestClient

import api

ISSUES = [{
    "code": "C1", "name": "示例科技", "market": "SH", "price": 10.0,
    "top_limit_shares": 20_000, "subscribe_date": "2025-06-03",
    "result_date": "2025-06-05",
}]


class TestAPI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(api.app)
        # 清空内存库，保证测试隔离
        c = api.store.conn
        for t in ("strategies", "backtests", "policy_events", "subscriptions", "positions"):
            c.execute(f"DELETE FROM {t}")
        c.commit()

    def test_health(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")

    def test_guru_parse(self):
        r = self.client.post("/api/strategies/guru", json={
            "text": "亏损超过3个点无条件止损，赚钱的票跌破5日线才卖",
            "name": "api_guru"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertIn("metrics", body)
        self.assertIn("status", body)
        self.assertIn("code", body)

    def test_strategies_and_top(self):
        self.client.post("/api/strategies/guru", json={
            "text": "只做放量突破年线的票，亏损超过3个点无条件止损，跌破5日线才卖",
            "name": "api_guru2"})
        r = self.client.get("/api/strategies")
        self.assertEqual(r.status_code, 200)
        self.assertGreaterEqual(len(r.json()["strategies"]), 1)

        # 注入一条确定性 active 策略+回测，验证 Top 查询（不依赖随机行情触发信号）
        sid = api.store.save_strategy("top_test", "manual", "code", status="active")
        api.store.save_backtest(
            sid,
            {"sharpe": 3.2, "sortino": 2.1, "total_return": 0.5, "max_drawdown": 0.1,
             "annual_return": 0.3, "win_rate": 0.6, "profit_factor": 1.8, "trade_count": 10},
            [["D1", 1_000_000.0], ["D2", 1_050_000.0], ["D3", 1_020_000.0]],
            [["D1", 0.0], ["D2", 0.0], ["D3", 0.0286]])

        top = self.client.get("/api/strategies/top", params={"metric": "sharpe", "months": 3})
        self.assertEqual(top.status_code, 200)
        body = top.json()
        self.assertIn("strategy_id", body)
        self.assertIn("drawdown", body)        # 历史回撤曲线
        self.assertIn("current_positions", body)
        self.assertGreaterEqual(body["metrics"]["sharpe"], 3.2)

    def test_policy_analyze(self):
        r = self.client.post("/api/policies", json={
            "text": "国家出台政策支持半导体产业发展，加大投入", "source": "财联社"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["direction"], "利好")
        self.assertIn("半导体", body["sectors"])

    def test_policy_search_fallback(self):
        # 未配置 Mongo 时回退 sqlite-like 检索（生产清单②④ RAG 底库）
        r = self.client.get("/api/policies/search", params={"q": "半导体"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["engine"], "sqlite-like")
        self.assertTrue(any("半导体" in p["text"] for p in body["results"]))
        bad = self.client.get("/api/policies/search", params={"q": ""})
        self.assertEqual(bad.status_code, 400)

    def test_gate_api_lifecycle(self):
        # 注入确定性行情（sim 数据源用 hash() 做种子，进程间不稳定）
        from marketdata import generate_ohlcv
        data = {"X": generate_ohlcv(n_days=300, seed=2, start=10.0,
                                    drift=0.002, vol=0.02)}
        r = self.client.post("/api/strategies/guru", json={
            "text": "亏损超过3个点无条件止损，跌破5日线才卖",
            "name": "gate_api", "data": data})
        self.assertEqual(r.status_code, 200)
        sid = r.json()["id"]
        self.assertEqual(r.json()["gate_stage"], "draft")

        info = self.client.get(f"/api/strategies/{sid}/gate").json()
        self.assertIn("gate_stage", info)

        # draft -> paper（人工 review 批准）
        rv = self.client.post(f"/api/strategies/{sid}/review",
                              json={"approved": True, "reviewer": "tester"})
        self.assertEqual(rv.status_code, 200)
        self.assertEqual(rv.json()["gate_stage"], "paper")

        # 未满 5 日提升 -> 400
        pm = self.client.post(f"/api/strategies/{sid}/promote", json={})
        self.assertEqual(pm.status_code, 400)

        # 非法迁移: paper 不可再 review
        rv2 = self.client.post(f"/api/strategies/{sid}/review", json={"approved": False})
        self.assertEqual(rv2.status_code, 400)

    def test_recommendations(self):
        r = self.client.post("/api/recommendations", json={
            "policies": [{"text": "支持半导体产业发展，加大投入", "source": "财联社"}],
            "flows": {}, "techs": {}, "top_k": 3})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertLessEqual(len(body["top"]), 3)
        self.assertIn("cot", body["top"][0])
        self.assertIn("政策面", body["top"][0]["cot"])

    def test_ipo_flow(self):
        q = self.client.post("/api/ipo/quota", json={
            "avg_mv_sh": 85_000, "avg_mv_sz": 0, "issues": ISSUES})
        self.assertEqual(q.status_code, 200)
        self.assertEqual(q.json()["quotas"][0]["quota_shares"], 8_000)

        s = self.client.post("/api/ipo/subscribe", json={
            "date": "2025-06-03", "avg_mv_sh": 85_000, "avg_mv_sz": 0,
            "issues": ISSUES, "mode": "remind", "available_cash": 1_000_000})
        self.assertEqual(s.status_code, 200)
        self.assertEqual(len(s.json()["subscriptions"]), 1)

        subs = self.client.get("/api/ipo/subscriptions")
        self.assertEqual(subs.status_code, 200)
        self.assertGreaterEqual(len(subs.json()["subscriptions"]), 1)

    def test_alert_and_risk(self):
        r = self.client.post("/api/alerts/test", json={"title": "t", "markdown": "m"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["sent"])

        k = self.client.post("/api/alerts/kline", json={
            "instrument": "600584.SH", "name": "长电科技",
            "closes": [10, 10.5, 10.3, 11.0], "title": "异动预警"})
        self.assertEqual(k.status_code, 200)
        self.assertIn("▁", k.json()["card"])  # sparkline 块字符

        rs = self.client.get("/api/risk/status")
        self.assertEqual(rs.status_code, 200)
        self.assertEqual(rs.json()["thresholds"]["max_position_pct"], 10.0)

    # ---------- Web 控制台 ----------

    def test_index_serves_html(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/html", r.headers["content-type"])
        self.assertIn("QuantAgent", r.text)

    def test_static_assets(self):
        for path in ("/static/style.css", "/static/app.js"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)

    def test_engine_status_down_graceful(self):
        # 测试环境无 Go 引擎: 代理应返回 reachable=False 而不是抛错
        r = self.client.get("/api/engine/status")
        self.assertEqual(r.status_code, 200)
        self.assertIn("reachable", r.json())

    def test_engine_orders_proxy_tolerant(self):
        # 无引擎时 502; 有引擎时 200 (容错断言, 不依赖运行环境)
        r = self.client.get("/api/engine/orders")
        self.assertIn(r.status_code, (200, 502))


if __name__ == "__main__":
    unittest.main()
