import unittest

from backtest import BacktestConfig, Strategy, run_backtest
from marketdata import generate_ohlcv


class BuyHold(Strategy):
    params = {"invest_pct": 0.9}

    def next(self, ctx):
        inst = ctx.symbols[0]
        if ctx.position(inst) == 0:
            qty = int((ctx.cash * self.p["invest_pct"]) // (ctx.close(inst) * 100)) * 100
            ctx.order(inst, qty, tag="entry")


class TestBacktest(unittest.TestCase):

    def test_buy_hold_profits_on_uptrend(self):
        # 强趋势: 日漂移0.5% > 波动0.4%，60日约+35%，噪声不会抵消
        data = {"X": generate_ohlcv(n_days=60, seed=1, start=10.0, drift=0.005, vol=0.004)}
        r = run_backtest(BuyHold(), data)
        self.assertGreater(r.metrics["total_return"], 0.05)
        self.assertEqual(len(r.equity_curve), 60)
        self.assertEqual(len(r.drawdown_series), 60)
        self.assertGreater(r.metrics["sharpe"], 0)
        self.assertGreaterEqual(r.metrics["trade_count"], 1)

    def test_no_lookahead(self):
        seen = {}

        class Spy(Strategy):
            def next(self, ctx):
                inst = ctx.symbols[0]
                seen[ctx.i] = len(ctx.closes(inst))

        data = {"X": generate_ohlcv(n_days=10, seed=2)}
        run_backtest(Spy(), data)
        for i, n in seen.items():
            self.assertEqual(n, i + 1, f"bar {i} must see only {i+1} bars")

    def test_lot_rounding_and_cash(self):
        data = {"X": generate_ohlcv(n_days=20, seed=7, start=100.0, vol=0.0)}

        class AllIn(Strategy):
            def next(self, ctx):
                inst = ctx.symbols[0]
                if ctx.position(inst) == 0 and ctx.i == 1:
                    qty = int((ctx.cash * 0.99) // (ctx.close(inst) * 100)) * 100
                    ctx.order(inst, qty, tag="allin")

        cfg = BacktestConfig(start_cash=1_000_000, commission=0.0003, slippage=0.0002)
        r = run_backtest(AllIn(), data, cfg)
        self.assertEqual(len(r.trades), 1)
        self.assertEqual(r.trades[0].qty % 100, 0)  # A股 100 股一手
        self.assertGreater(r.equity_curve[-1][1], 0)

    def test_metrics_keys(self):
        data = {"X": generate_ohlcv(n_days=30, seed=3)}
        r = run_backtest(BuyHold(), data)
        for k in ("total_return", "annual_return", "sharpe", "sortino",
                  "max_drawdown", "win_rate", "profit_factor", "trade_count"):
            self.assertIn(k, r.metrics)


if __name__ == "__main__":
    unittest.main()
