import unittest

from indicators import atr, ema, golden_cross, kdj, latest, macd, sma


class TestIndicators(unittest.TestCase):

    def test_sma_alignment(self):
        v = [1.0, 2.0, 3.0, 4.0, 5.0]
        s = sma(v, 3)
        self.assertIsNone(s[0])
        self.assertIsNone(s[1])
        self.assertAlmostEqual(s[2], 2.0)  # (1+2+3)/3
        self.assertAlmostEqual(s[4], 4.0)  # (3+4+5)/3

    def test_ema_constant_series(self):
        v = [5.0] * 10
        e = ema(v, 3)
        self.assertEqual(len(e), len(v))
        self.assertAlmostEqual(e[-1], 5.0)

    def test_macd_alignment(self):
        v = [float(i) for i in range(1, 60)]
        line, sig, hist = macd(v)
        self.assertEqual(len(line), len(v))
        self.assertEqual(line[0], 0.0)  # EMA 无预热，首值差为 0
        self.assertIsNotNone(latest(line))
        self.assertGreater(latest(line), 0)  # 上升序列 -> MACD 为正

    def test_kdj_bounds_and_relation(self):
        closes = [10 + (i % 5) * 0.5 for i in range(40)]
        highs = [c + 0.3 for c in closes]
        lows = [c - 0.3 for c in closes]
        k, d, j = kdj(highs, lows, closes)
        self.assertEqual(len(k), len(closes))
        for kk, dd, jj in zip(k, d, j):
            self.assertTrue(0 <= kk <= 120 and 0 <= dd <= 120)
            self.assertAlmostEqual(jj, 3 * kk - 2 * dd, places=6)

    def test_atr_positive(self):
        closes = [10 + i * 0.1 for i in range(40)]
        highs = [c + 0.5 for c in closes]
        lows = [c - 0.5 for c in closes]
        a = atr(highs, lows, closes, 14)
        self.assertEqual(len(a), len(closes))
        self.assertGreater(latest(a), 0)

    def test_golden_cross(self):
        fast = [1, 2, 3, 4]
        slow = [3, 3, 3, 3]
        self.assertTrue(golden_cross(fast, slow))   # crossed above at last bar
        fast2 = [4, 3, 2, 1]
        self.assertFalse(golden_cross(fast2, slow))
        self.assertFalse(golden_cross([1, None], [1, 2]))  # warmup guard

    def test_latest(self):
        self.assertEqual(latest([None, None, 3.0, 4.0]), 4.0)
        self.assertIsNone(latest([None]))


if __name__ == "__main__":
    unittest.main()
