"""Unit tests for the Python risk port. Mirrors risk_test.go / trailing_test.go."""

import unittest

from risk import Action, Config, Decision, Order, Position, RiskManager, TrailingStop


class FakeClock:
    def __init__(self, t=0.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


def good_order() -> Order:
    return Order(order_id="o1", strategy_id="s1", instrument="600000.SH",
                 side="BUY", quantity=1000, price=10.0)


class RiskManagerTest(unittest.TestCase):

    def test_circuit_breaker_freezes_everything(self):
        r = RiskManager()
        r.set_account_snapshot(1_000_000, -0.031)
        d = r.check_order(good_order())
        self.assertEqual(d.action, Action.REJECT, d.reason)
        self.assertTrue(r.is_frozen())
        sell = good_order()
        sell.side = "SELL"
        self.assertEqual(r.check_order(sell).action, Action.REJECT)

    def test_strategy_freeze_is_scoped(self):
        r = RiskManager()
        r.set_account_snapshot(1_000_000, -0.01, {"s1": -0.02})
        self.assertEqual(r.check_order(good_order()).action, Action.REJECT)
        ok = good_order()
        ok.strategy_id = "s2"
        self.assertEqual(r.check_order(ok).action, Action.APPROVE)

    def test_single_stock_limit(self):
        r = RiskManager()
        r.set_account_snapshot(1_000_000, 0.0)
        r.set_position("600000.SH", 90_000)  # 9%
        big = good_order()
        big.quantity = 2000  # +20k -> 11%
        self.assertEqual(r.check_order(big).action, Action.REJECT)
        small = good_order()
        small.quantity = 500  # +5k -> 9.5%
        self.assertEqual(r.check_order(small).action, Action.APPROVE)

    def test_sector_concentration(self):
        r = RiskManager()
        r.set_account_snapshot(1_000_000, 0.0)
        r.set_sector_mapping("600000.SH", "BANK")
        r.set_sector_mapping("601398.SH", "BANK")
        r.set_position("600000.SH", 140_000)
        r.set_position("601398.SH", 140_000)  # 28% sector
        o = good_order()
        o.quantity = 3000  # +30k -> 31%
        self.assertEqual(r.check_order(o).action, Action.REJECT)

    def test_cancel_rate_guard_rejects_above_red_line(self):
        r = RiskManager(now=FakeClock())
        r.set_account_snapshot(1_000_000, 0.0)
        for _ in range(20):
            r._now.advance(0.06)
            r.record_submit()
        for _ in range(4):  # 20% cancel rate > 5% red line
            r._now.advance(0.06)
            r.record_cancel()
        self.assertEqual(r.check_order(good_order()).action, Action.REJECT)

    def test_submit_smoother_defers_then_approves(self):
        r = RiskManager(now=FakeClock())
        r.set_account_snapshot(1_000_000, 0.0)
        r.record_submit()
        self.assertEqual(r.check_order(good_order()).action, Action.DEFER)
        r._now.advance(0.1)  # beyond min interval + max jitter
        self.assertEqual(r.check_order(good_order()).action, Action.APPROVE)

    def test_force_close_fails_freeze(self):
        r = RiskManager()
        for _ in range(r.cfg.max_force_close_fails):
            r.record_force_close_fail()
        self.assertTrue(r.is_frozen())
        r.manual_unlock()
        self.assertFalse(r.is_frozen())


class TrailingStopTest(unittest.TestCase):

    def test_ratchet_up_only(self):
        ts = TrailingStop()
        p = Position(instrument="X", avg_cost=10, quantity=1000)
        ev = ts.update(p, 10.5, 0.5)  # +5%, not armed
        self.assertFalse(ev.warned or ev.closed)
        ts.update(p, 11.0, 0.5)  # +10% arms
        self.assertAlmostEqual(p.stop_price, 10.45, places=9)
        ts.update(p, 12.0, 0.5)
        self.assertAlmostEqual(p.stop_price, 11.4, places=9)
        ev = ts.update(p, 11.39, 0.5)
        self.assertTrue(ev.closed)
        self.assertEqual(ev.reason, "trailing stop")

    def test_hard_stop_warns_then_closes(self):
        ts = TrailingStop()
        p = Position(instrument="X", avg_cost=10, quantity=1000)
        ev = ts.update(p, 9.4, 0.5)  # -6%
        self.assertTrue(ev.warned)
        self.assertFalse(ev.closed)
        ev = ts.update(p, 9.19, 0.5)  # -8.1%
        self.assertTrue(ev.closed)
        self.assertEqual(ev.reason, "hard stop")

    def test_atr_stop(self):
        ts = TrailingStop()
        p = Position(instrument="X", avg_cost=100, quantity=1000)
        ev = ts.update(p, 95.0, 2.0)  # -5% warn only; 3*ATR stop level = 94
        self.assertTrue(ev.warned)
        self.assertFalse(ev.closed)
        ev = ts.update(p, 93.9, 2.0)
        self.assertTrue(ev.closed)
        self.assertEqual(ev.reason, "ATR stop")

    def test_flat_position_no_events(self):
        ts = TrailingStop()
        p = Position(instrument="X", avg_cost=10, quantity=0)
        ev = ts.update(p, 1.0, 1.0)
        self.assertFalse(ev.warned or ev.closed)


if __name__ == "__main__":
    unittest.main()
