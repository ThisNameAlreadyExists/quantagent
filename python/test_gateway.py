import os
import tempfile
import unittest

from fastapi.testclient import TestClient

from config import BrokerConfig, DataSourceConfig, LLMConfig, SystemConfig
from gateway import create_app

# 凭据密文库指向临时目录（生产清单①: 不污染真实 ~/.quantagent）
_TMP = tempfile.TemporaryDirectory()
os.environ["QUANTAGENT_SECRETS_DIR"] = _TMP.name


def sim_cfg() -> SystemConfig:
    return SystemConfig(
        broker=BrokerConfig(provider="sim"),
        datasource=DataSourceConfig(provider="sim"),
        llm=LLMConfig(base_url="", api_key="", model="", timeout=20, enabled=False),
    )


class TestGateway(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(create_app(sim_cfg()))

    def test_health(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["broker"], "sim")

    def test_submit_query(self):
        r = self.client.post("/orders", json={
            "order_id": "O1", "strategy_id": "s1", "instrument": "600000.SH",
            "side": "BUY", "quantity": 1000, "price": 10.0})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["order_id"], "O1")
        q = self.client.get("/orders/O1")
        self.assertEqual(q.status_code, 200)
        self.assertEqual(q.json()["status"], "FILLED")
        self.assertEqual(q.json()["filled_qty"], 1000)

    def test_cancel_filled_conflict(self):
        self.client.post("/orders", json={
            "order_id": "O2", "strategy_id": "s1", "instrument": "600000.SH",
            "side": "BUY", "quantity": 100, "price": 10.0})
        r = self.client.post("/orders/O2/cancel")
        self.assertEqual(r.status_code, 409)  # 模拟券商立即成交，不可撤

    def test_bad_order_400(self):
        r = self.client.post("/orders", json={"order_id": "O3"})
        self.assertEqual(r.status_code, 400)

    def test_reload(self):
        r = self.client.post("/reload")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["broker"], "sim")

    def test_query_missing_404(self):
        self.assertEqual(self.client.get("/orders/NOPE").status_code, 404)

    def test_qmt_gateway_fails_fast(self):
        cfg = SystemConfig(
            broker=BrokerConfig(provider="qmt", params={"account_id": "A1"}),
            datasource=DataSourceConfig(provider="sim"),
            llm=LLMConfig(base_url="", api_key="", model="", timeout=20, enabled=False))
        with self.assertRaises(Exception):
            create_app(cfg)  # 凭据缺失启动即失败（fail fast）


if __name__ == "__main__":
    unittest.main()
