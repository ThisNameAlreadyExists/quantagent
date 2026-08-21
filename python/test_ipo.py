import unittest

from db import Store
from ipo import IPOEngine, NewIssue, calc_quota


def issue(market: str, price: float = 10.0, top: int = 20_000,
          sub: str = "2025-06-03", res: str = "2025-06-05"):
    return NewIssue("C1", "测试", market, price, top, sub, res)


class TestIPO(unittest.TestCase):

    def test_quota_sh(self):
        # 沪市: 每1万元 = 1单位(1000股); 8.5万 -> 8单位 -> 8000股
        self.assertEqual(calc_quota(85_000, 0, issue("SH")), 8_000)

    def test_quota_sz(self):
        # 深市: 每5000元 = 1单位(500股); 6.2万 -> 12单位 -> 6000股
        self.assertEqual(calc_quota(0, 62_000, issue("SZ")), 6_000)

    def test_quota_capped_by_top(self):
        self.assertEqual(calc_quota(5_000_000, 0, issue("SH", top=5_000)), 5_000)

    def test_quota_bj_full_subscription(self):
        # 北交所: 无市值门槛, 全额资金, 按顶格上限
        self.assertEqual(calc_quota(0, 0, issue("BJ")), 20_000)

    def test_subscribe_only_on_subscribe_date(self):
        eng = IPOEngine()
        self.assertEqual(eng.subscribe("2025-06-02", [issue("SH")], 85_000, 0), [])
        subs = eng.subscribe("2025-06-03", [issue("SH")], 85_000, 0)
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0].requested_shares, 8_000)
        self.assertEqual(subs[0].status, "SUBMITTED")

    def test_payment_funded_and_missed(self):
        store = Store()
        eng = IPOEngine(store)
        eng.subscribe("2025-06-03", [issue("SH", price=10.0)], 85_000, 0,
                      available_cash=1_000_000)
        al = eng.check_payment("2025-06-05", available_cash=500_000)
        self.assertEqual(len(al), 1)
        self.assertTrue(al[0]["funded"])
        self.assertEqual(store.list_subscriptions()[0]["status"], "PAID")

        eng2 = IPOEngine(store)
        eng2.subscribe("2025-06-03", [issue("SH", price=10.0)], 85_000, 0,
                       available_cash=1_000_000)
        al2 = eng2.check_payment("2025-06-05", available_cash=100)  # 应缴8万
        self.assertFalse(al2[0]["funded"])
        self.assertIn("弃购", al2[0]["message"])

    def test_ban_after_three_misses(self):
        store = Store()
        eng = IPOEngine(store)
        for i in range(3):
            d = f"2025-06-{10 + i:02d}"
            r = f"2025-06-{12 + i:02d}"
            it = issue("SH", sub=d, res=r)
            eng.subscribe(d, [it], 85_000, 0, available_cash=0)
            eng.check_payment(r, available_cash=0)
        self.assertTrue(eng._is_banned("C1"))
        subs = eng.subscribe("2025-06-30", [issue("SH", sub="2025-06-30", res="2025-07-02")],
                             85_000, 0, available_cash=1_000_000)
        self.assertEqual(subs, [])


if __name__ == "__main__":
    unittest.main()
