import json
import os
import tempfile
import unittest

from config import load_config


class TestConfig(unittest.TestCase):

    def tearDown(self):
        for k in ("QUANTAGENT_CONFIG", "BROKER_PROVIDER", "DATASOURCE_PROVIDER",
                  "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
            os.environ.pop(k, None)

    def test_defaults_sim_offline(self):
        cfg = load_config()
        self.assertEqual(cfg.broker.provider, "sim")
        self.assertEqual(cfg.datasource.provider, "sim")
        self.assertFalse(cfg.llm.enabled)
        self.assertEqual(cfg.alert_webhook_url, "")

    def test_json_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as f:
            json.dump({
                "broker": {"provider": "qmt", "qmt": {"path": "/opt/q", "account_id": "A1"}},
                "datasource": {"provider": "tushare", "tushare": {"token_env": "T"}},
                "newsfeeds": {"rss": [{"name": "证监会", "url": "http://x/rss"}]},
            }, f)
            path = f.name
        try:
            cfg = load_config(path)
            self.assertEqual(cfg.broker.provider, "qmt")
            self.assertEqual(cfg.broker.params["qmt"]["path"], "/opt/q")
            self.assertEqual(cfg.datasource.provider, "tushare")
            self.assertEqual(len(cfg.newsfeeds), 1)
        finally:
            os.unlink(path)

    def test_env_overrides_json(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as f:
            json.dump({"broker": {"provider": "qmt"}}, f)
            path = f.name
        try:
            os.environ["BROKER_PROVIDER"] = "ptrade"
            cfg = load_config(path)
            self.assertEqual(cfg.broker.provider, "ptrade")  # env 优先
        finally:
            os.unlink(path)

    def test_llm_env_wins(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as f:
            json.dump({"llm": {"base_url": "http://json", "api_key": "jsonkey",
                               "model": "json-model"}}, f)
            path = f.name
        try:
            os.environ["LLM_API_KEY"] = "envkey"
            os.environ["LLM_MODEL"] = "env-model"
            cfg = load_config(path)
            self.assertEqual(cfg.llm.api_key, "envkey")
            self.assertEqual(cfg.llm.model, "env-model")
            self.assertEqual(cfg.llm.base_url, "http://json")  # json 兜底
            self.assertTrue(cfg.llm.enabled)
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
