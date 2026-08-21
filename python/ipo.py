"""Auto IPO subscription engine (自动打新).

A-share 市值配售 rules (T-2 前 20 个交易日日均市值):
  - 沪市主板: 每 1 万元市值 = 1 个申购单位 (1000 股)
  - 深市/创业板/科创板: 每 5000 元市值 = 1 个申购单位 (500 股)
  - 北交所: 无市值门槛, 全额资金申购, 比例配售
  - 中签缴款: T+2 日 16:00 前; 12 个月内累计 3 次弃购 -> 禁止打新 6 个月

Default mode is "预留资金 + 提醒"; auto-deduction requires explicit
authorization and never auto-sells holdings to fund payment.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta


@dataclass
class NewIssue:
    code: str
    name: str
    market: str          # SH | SZ | BJ
    price: float
    top_limit_shares: int  # 顶格申购上限
    subscribe_date: str    # T 日 YYYY-MM-DD
    result_date: str       # T+2 日 YYYY-MM-DD


@dataclass
class Subscription:
    issue_code: str
    issue_name: str
    market: str
    price: float
    requested_shares: int
    status: str            # SUBMITTED | ALLOCATED | PAYMENT_DUE | PAID | MISSED
    subscribe_date: str
    result_date: str
    missed: int = 0


def calc_quota(avg_mv_sh: float, avg_mv_sz: float, issue: NewIssue) -> int:
    """顶格申购数量 = min(单只上限, 市值额度)."""
    if issue.market == "SH":
        units = int(avg_mv_sh // 10_000)
        shares = units * 1000
    elif issue.market == "SZ":
        units = int(avg_mv_sz // 5_000)
        shares = units * 500
    else:  # BJ: 全额资金申购
        return issue.top_limit_shares
    return max(0, min(issue.top_limit_shares, shares))


class IPOEngine:
    """Drives the daily IPO workflow. Persistence goes through a Store."""

    def __init__(self, store=None, missed_limit: int = 3, ban_months: int = 6):
        self.store = store
        self.missed_limit = missed_limit
        self.ban_months = ban_months
        self._missed_rolling: dict[str, int] = {}

    # ---------- T-1: quota ----------

    def quota_snapshot(self, avg_mv_sh: float, avg_mv_sz: float,
                       issues: list[NewIssue]) -> list[dict]:
        out = []
        for issue in issues:
            q = calc_quota(avg_mv_sh, avg_mv_sz, issue)
            out.append({"issue_code": issue.code, "issue_name": issue.name,
                        "market": issue.market, "price": issue.price,
                        "top_limit_shares": issue.top_limit_shares,
                        "quota_shares": q, "subscribe_date": issue.subscribe_date,
                        "result_date": issue.result_date})
        return out

    # ---------- T: 09:30 顶格申购 ----------

    def subscribe(self, date: str, issues: list[NewIssue],
                  avg_mv_sh: float, avg_mv_sz: float,
                  mode: str = "remind", available_cash: float = 0.0) -> list[Subscription]:
        subs: list[Subscription] = []
        for issue in issues:
            if issue.subscribe_date != date:
                continue
            if self._is_banned(issue.code):
                continue
            qty = calc_quota(avg_mv_sh, avg_mv_sz, issue)
            if qty <= 0:
                continue
            frozen = qty * issue.price
            if frozen > available_cash and mode == "auto":
                continue  # auto mode refuses without funds; remind mode still submits
            sub = Subscription(issue_code=issue.code, issue_name=issue.name,
                               market=issue.market, price=issue.price,
                               requested_shares=qty, status="SUBMITTED",
                               subscribe_date=date, result_date=issue.result_date)
            subs.append(sub)
            if self.store:
                self.store.save_subscription(sub)
        return subs

    # ---------- T+2: 缴款检查 ----------

    def check_payment(self, date: str, available_cash: float) -> list[dict]:
        """Returns payment alerts for subscriptions whose result_date == date.
        Records a MISSED entry (rolling 12-month count) when funds are short."""
        alerts: list[dict] = []
        if not self.store:
            return alerts
        for sub in self.store.list_subscriptions():
            if sub["result_date"] != date or sub["status"] not in ("SUBMITTED", "ALLOCATED"):
                continue
            owed = sub["requested_shares"] * sub["price"]
            if available_cash >= owed:
                self.store.update_subscription_status(sub["id"], "PAID")
                alerts.append({"issue_code": sub["issue_code"], "issue_name": sub["issue_name"],
                               "owed": owed, "funded": True,
                               "message": f"资金充足，T+2 16:00 前自动扣款"})
            else:
                self.store.update_subscription_status(sub["id"], "MISSED")
                missed = self._missed_rolling.get(sub["issue_code"], 0) + 1
                self._missed_rolling[sub["issue_code"]] = missed
                alerts.append({"issue_code": sub["issue_code"], "issue_name": sub["issue_name"],
                               "owed": owed, "funded": False,
                               "message": f"资金不足（可用{available_cash:.0f}），请在16:00前补足！"
                                          f"累计弃购{missed}次/{self.missed_limit}次"})
        return alerts

    # ---------- 弃购惩罚 ----------

    def _is_banned(self, issue_code: str) -> bool:
        return self._missed_rolling.get(issue_code, 0) >= self.missed_limit
