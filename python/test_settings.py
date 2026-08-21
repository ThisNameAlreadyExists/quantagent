import os
import tempfile
import unittest

from fastapi.testclient import TestClient

import api
from db import Store

# 凭据密文库指向临时目录（生产清单①: 不污染真实 ~/.quantagent）
_TMP = tempfile.TemporaryDirectory()
os.environ["QUANTAGENT_SECRETS_DIR"] = _TMP.name


class TestRuntimeSettingsDb(unittest.TestCase):
    """runtime_settings 表：配置页持久化的基础。"""

    def test_save_load_clear(self):
        store = Store()
        store.save_setting("llm", {"base_url": "http://x", "model": "m"})
        s = store.load_settings()
        self.assertEqual(s["llm"]["model"], "m")
        store.clear_setting("llm")
        self.assertEqual(store.load_settings(), {})

    def test_json_roundtrip(self):
        store = Store()
        store.save_setting("broker", {"provider": "qmt", "path": "/opt/q"})
        self.assertEqual(store.load_settings()["broker"]["path"], "/opt/q")


class TestSettingsAPI(unittest.TestCase):
    """系统配置页 API：保存 -> 持久化 -> 热重建。"""

    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(api.app)

    def setUp(self):
        # 清空配置覆盖，保证测试隔离
        api.store.conn.execute("DELETE FROM runtime_settings")
        api.store.conn.commit()
        api._cfg = api.apply_overrides(api.load_config(), {})
        api._build_state()

    def test_get_settings(self):
        r = self.client.get("/api/settings")
        self.assertEqual(r.status_code, 200)
        s = r.json()
        for k in ("llm", "broker", "datasource"):
            self.assertIn(k, s)
        self.assertIn("sim", s["broker"]["supported"])
        self.assertIn("tushare", s["datasource"]["supported"])
        self.assertIn("mode", s["datasource"])

    def test_put_llm_enables_and_persists(self):
        r = self.client.put("/api/settings/llm", json={
            "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat",
            "api_key": "sk-test"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["enabled"])
        self.assertEqual(api.store.load_settings()["llm"]["model"], "deepseek-chat")
        self.assertTrue(api._state["llm_cfg"].enabled)          # 热重建
        self.assertIsNotNone(api._state["llm_client"])

    def test_put_llm_without_key_disables(self):
        r = self.client.put("/api/settings/llm", json={
            "base_url": "https://x/v1", "model": "m"})
        self.assertFalse(r.json()["enabled"])
        self.assertIsNone(api._state["llm_client"])

    def test_put_broker_unknown_400(self):
        r = self.client.put("/api/settings/broker", json={"provider": "bogus"})
        self.assertEqual(r.status_code, 400)

    def test_put_broker_sim_ready(self):
        r = self.client.put("/api/settings/broker", json={"provider": "sim"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ready"])

    def test_put_broker_qmt_not_ready_but_saved(self):
        r = self.client.put("/api/settings/broker", json={
            "provider": "qmt", "params": {"account_id": "A1"}})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["ready"])          # 无 xtquant，未就绪
        self.assertEqual(api.store.load_settings()["broker"]["provider"], "qmt")

    def test_put_broker_password_encrypted(self):
        # 生产清单①: 密码自动入 AES-256 密文库，config 仅留占位符
        from brokers.credentials import SECRET_PLACEHOLDER
        r = self.client.put("/api/settings/broker", json={
            "provider": "ptrade", "params": {"host": "127.0.0.1", "port": 8000,
                                             "username": "u1", "password": "P@ssw0rd"}})
        self.assertEqual(r.status_code, 200)
        settings = api.store.load_settings()["broker"]
        self.assertEqual(settings["password"], SECRET_PLACEHOLDER)
        self.assertNotIn("P@ssw0rd", str(settings))
        mask = self.client.get("/api/secrets/mask").json()["secrets"]
        self.assertTrue(mask["ptrade"]["password"])   # 已加密入库（脱敏视图仅示有/无）

    def test_put_broker_password_roundtrip_via_resolve(self):
        # 占位符在 connect 时经密文库解析回真实密码
        from unittest import mock
        self.client.put("/api/settings/broker", json={
            "provider": "ptrade", "params": {"host": "h", "port": 1,
                                             "username": "u", "password": "real-pw"}})
        from brokers.credentials import resolve
        with mock.patch("brokers.ptrade.httpx.get", side_effect=Exception("no net")):
            cred = resolve("ptrade", api._cfg.broker.params,
                           ["host", "port", "username", "password"])
        self.assertEqual(cred["password"], "real-pw")

    def test_put_datasource_tushare(self):
        r = self.client.put("/api/settings/datasource", json={"provider": "tushare"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["mode"], "真实数据")

    def test_preview_sim(self):
        r = self.client.get("/api/datasource/preview?instrument=600519.SH&days=30")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["provider"], "sim")
        self.assertEqual(len(d["bars"]), 30)

    def test_preview_tushare_without_token_502(self):
        self.client.put("/api/settings/datasource", json={"provider": "tushare"})
        r = self.client.get("/api/datasource/preview?instrument=600519.SH")
        self.assertEqual(r.status_code, 502)
        self.assertIn("TUSHARE_TOKEN", r.json()["detail"])

    def test_test_llm_requires_key(self):
        r = self.client.post("/api/settings/test/llm", json={"base_url": "http://x", "model": "m"})
        self.assertEqual(r.status_code, 400)

    def test_gateway_reload_proxy_tolerant(self):
        r = self.client.post("/api/gateway/reload")
        self.assertIn(r.status_code, (200, 502))  # 无网关 502 / 有网关 200


if __name__ == "__main__":
    unittest.main()
