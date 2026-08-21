import os
import tempfile
import unittest

from brokers import BrokerError, create_broker, supported_providers
from brokers.base import BrokerOrder
from brokers.sim import SimBrokerAdapter
from config import BrokerConfig

# 凭据密文库指向临时目录（生产清单①: 不污染真实 ~/.quantagent）。
# 注意: 进程内所有测试共享，测试结束由 OS 清理（unittest 单进程无 tearDownClass 清理）。
_TMP = tempfile.TemporaryDirectory()
os.environ["QUANTAGENT_SECRETS_DIR"] = _TMP.name


class TestBrokers(unittest.TestCase):

    def tearDown(self):
        os.environ.pop("XTP_API_KEY", None)

    def tearDown(self):
        os.environ.pop("XTP_API_KEY", None)

    def test_supported_providers(self):
        self.assertTrue({"sim", "qmt", "ptrade", "xtp"} <= set(supported_providers()))

    def test_sim_flow(self):
        b = create_broker(BrokerConfig(provider="sim"))
        self.assertIsInstance(b, SimBrokerAdapter)
        b.connect()
        oid = b.submit(BrokerOrder("O1", "s", "X", "BUY", 1000, 10.0))
        q = b.query(oid)
        self.assertEqual(q["status"], "FILLED")
        self.assertEqual(q["filled_qty"], 1000)
        with self.assertRaises(BrokerError):
            b.cancel(oid)  # 已成交不可撤

    def test_unknown_provider(self):
        with self.assertRaises(ValueError):
            create_broker(BrokerConfig(provider="bogus"))

    def test_qmt_requires_terminal(self):
        b = create_broker(BrokerConfig(provider="qmt", params={"account_id": "A1"}))
        with self.assertRaises(BrokerError) as ctx:
            b.connect()
        self.assertIn("xtquant", str(ctx.exception))  # 未安装提示含安装指引

    def test_xtp_requires_credential(self):
        os.environ.pop("BROKER_XTP_API_KEY", None)
        os.environ.pop("BROKER_XTP_SECRET_KEY", None)
        b = create_broker(BrokerConfig(provider="xtp"))
        with self.assertRaises(BrokerError) as ctx:
            b.connect()
        self.assertIn("api_key", str(ctx.exception))
        self.assertIn("secret_key", str(ctx.exception))

    def test_ptrade_requires_full_config(self):
        b = create_broker(BrokerConfig(provider="ptrade"))
        with self.assertRaises(BrokerError) as ctx:
            b.connect()
        self.assertIn("PTrade", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
