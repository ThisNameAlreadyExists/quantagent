import unittest

from backtest import BacktestConfig
from db import Store
from marketdata import generate_ohlcv
from strategy_factory import (StrategyFactory, generate_strategy_code,
                              parse_guru_text, run_sandbox_backtest)

TEXT = ("只做放量突破年线的票，突破当天换手率大于5%，第二天不涨我就走，"
        "亏损超过3个点无条件止损，赚钱的票跌破5日线才卖")


class TestGuruStrategyFactory(unittest.TestCase):

    def test_parse_rules(self):
        r = parse_guru_text(TEXT)
        self.assertEqual(r["break_ma"], 250)      # 年线
        self.assertEqual(r["stop_loss_pct"], 3.0)
        self.assertEqual(r["trail_ma"], 5)
        self.assertTrue(r["require_volume"])
        self.assertEqual(r["min_turnover_pct"], 5.0)

    def test_generate_and_run(self):
        rules = parse_guru_text(TEXT)
        code = generate_strategy_code("guru_test", rules)
        self.assertIn("class Guruguru_test(Strategy)", code)
        data = {"X": generate_ohlcv(n_days=260, seed=5, start=10.0, drift=0.001, vol=0.02)}
        res = run_sandbox_backtest(code, data)
        self.assertIn("total_return", res.metrics)
        self.assertIn("max_drawdown", res.metrics)

    def test_factory_gating_and_persistence(self):
        store = Store()
        factory = StrategyFactory(store)
        data = {"X": generate_ohlcv(n_days=260, seed=5, start=10.0)}
        rec = factory.create_from_text(TEXT, data, name="guru1")
        self.assertIn(rec["gate"], ("PASS", "FAIL"))
        # 三级门禁(生产清单⑤): 沙箱通过 -> draft(待人工review)，不再直接 active
        self.assertEqual(rec["status"], "draft" if rec["gate"] == "PASS" else "rejected")
        self.assertEqual(rec["gate_stage"], rec["status"])
        self.assertEqual(len(store.list_strategies()), 1)
        self.assertIsNotNone(store.latest_backtest(rec["id"]))

    def test_sandbox_blocks_imports(self):
        rules = parse_guru_text(TEXT)
        code = generate_strategy_code("bad", rules) + "\nimport os\n"
        with self.assertRaises(Exception):
            run_sandbox_backtest(code, {"X": generate_ohlcv(20)})

    def test_sandbox_blocks_file_io(self):
        rules = parse_guru_text(TEXT)
        code = generate_strategy_code("bad2", rules) + "\nopen('/tmp/x','w')\n"
        with self.assertRaises(Exception):
            run_sandbox_backtest(code, {"X": generate_ohlcv(20)})

    def test_piecemeal_text_parse(self):
        r = parse_guru_text("持有3至7个交易日，止盈15%，仓位10%")
        self.assertEqual(r["hold_days"], (3, 7))
        self.assertEqual(r["take_profit_pct"], 15.0)
        self.assertAlmostEqual(r["position_pct"], 0.10)


if __name__ == "__main__":
    unittest.main()
