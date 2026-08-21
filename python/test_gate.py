"""策略三级门禁生命周期测试（生产迁移清单⑤）。

沙箱回测 -> 人工 code review -> 模拟盘 >=5 日 -> 实盘；
任意环节可 rejected；非法状态迁移必须被拒绝。
"""

import unittest
from datetime import datetime, timedelta

from db import Store
from marketdata import generate_ohlcv
from strategy_factory import FactoryConfig, StrategyFactory, StrategyGate

TEXT = ("只做放量突破年线的票，突破当天换手率大于5%，第二天不涨我就走，"
        "亏损超过3个点无条件止损，赚钱的票跌破5日线才卖")

# 确定可通过沙箱门禁（trades>0 且 annual>=0 且 maxdd<40%）的配置
PASS_TEXT = "突破60日线就买入，亏损超过3个点无条件止损，跌破5日线才卖"


def _make_passed_strategy(store, name="guru"):
    factory = StrategyFactory(store)
    data = {"X": generate_ohlcv(n_days=300, seed=2, start=10.0, drift=0.002, vol=0.02)}
    rec = factory.create_from_text(PASS_TEXT, data, name=name)
    assert rec["gate"] == "PASS", rec
    return rec


class TestStrategyGate(unittest.TestCase):

    def setUp(self):
        self.store = Store()
        self.gate = StrategyGate(self.store)

    def test_sandbox_fail_goes_straight_to_rejected(self):
        # 空转策略（无交易）必然 FAIL -> rejected，不可进入人工环节
        factory = StrategyFactory(self.store)
        data = {"X": generate_ohlcv(n_days=20, seed=1, start=10.0)}
        rec = factory.create_from_text("持有1个交易日", data, name="empty")
        self.assertEqual(rec["gate_stage"], "rejected")
        info = self.gate.gate_info(rec["id"])
        self.assertEqual(info["gate_stage"], "rejected")
        with self.assertRaises(ValueError):
            self.gate.review(rec["id"], approved=True)  # rejected 不可 review

    def test_full_lifecycle_draft_paper_live(self):
        rec = _make_passed_strategy(self.store)
        self.assertEqual(rec["gate_stage"], "draft")
        self.assertIn("review", rec["next_step"])

        # 人工 review 批准 -> paper，记录模拟盘起点
        info = self.gate.review(rec["id"], approved=True, reviewer="风控A", note="代码审查通过")
        self.assertEqual(info["gate_stage"], "paper")
        self.assertIsNotNone(info["paper_started_at"])
        self.assertEqual(info["reviewer"], "风控A")
        self.assertEqual(info["min_paper_days"], 5)
        self.assertFalse(info["promotable"])  # 尚未满 5 日

        # 未满 5 日不可提升
        with self.assertRaises(ValueError):
            self.gate.promote(rec["id"])

        # 把模拟盘起点拨回 6 天前 -> 满足观察期 -> 实盘
        self.store.update_gate(rec["id"], "paper",
                               paper_started_at=(datetime.now() - timedelta(days=6)).isoformat(timespec="seconds"))
        info = self.gate.promote(rec["id"], reviewer="运营B", note="模拟盘6日观察通过")
        self.assertEqual(info["gate_stage"], "live")
        self.assertIsNotNone(info["promoted_at"])
        # live 之后不可再迁移
        with self.assertRaises(ValueError):
            self.gate.review(rec["id"], approved=False)
        with self.assertRaises(ValueError):
            self.gate.promote(rec["id"], force=True)

    def test_review_reject_goes_rejected(self):
        rec = _make_passed_strategy(self.store, name="guru_bad")
        info = self.gate.review(rec["id"], approved=False, reviewer="风控A",
                                note="仓位规则与风控红线冲突")
        self.assertEqual(info["gate_stage"], "rejected")
        self.assertEqual(info["review_note"], "仓位规则与风控红线冲突")
        with self.assertRaises(ValueError):
            self.gate.promote(rec["id"], force=True)  # rejected 不可复活

    def test_force_promote_bypasses_observation(self):
        rec = _make_passed_strategy(self.store)
        self.gate.review(rec["id"], approved=True)
        info = self.gate.promote(rec["id"], force=True, note="双人复核兜底")
        self.assertEqual(info["gate_stage"], "live")

    def test_missing_strategy_raises(self):
        with self.assertRaises(KeyError):
            self.gate.gate_info(9999)
        with self.assertRaises(KeyError):
            self.gate.review(9999, approved=True)

    def test_old_active_rows_migrated_to_live(self):
        # 模拟旧版本库（strategies 无 gate_stage 列、status='active'），
        # 用新版 Store 打开后应自动迁移为 gate_stage='live'
        import os
        import sqlite3
        import tempfile
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = sqlite3.connect(path)
            conn.execute("""CREATE TABLE strategies(
                id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, source TEXT,
                code TEXT, status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL)""")
            conn.execute(
                "INSERT INTO strategies(name, source, code, status, created_at)"
                " VALUES('legacy','src','code','active','2025-01-01T00:00:00')")
            conn.commit()
            conn.close()

            store = Store(path)  # 触发 _migrate
            row = store.get_strategy(1)
            self.assertEqual(row["gate_stage"], "live")  # active -> live
            self.assertEqual(row["status"], "active")    # status 列保留原值，gate_stage 为准
            store.close()
        finally:
            os.unlink(path)

    def test_save_strategy_active_normalized_to_live(self):
        sid = self.store.save_strategy("legacy2", "src", "code", status="active")
        self.assertEqual(self.store.get_strategy(sid)["gate_stage"], "live")


if __name__ == "__main__":
    unittest.main()
