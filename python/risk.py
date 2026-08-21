"""Real-time risk control gate for QuantAgent (Python port).

Mirrors the Go package `risk` 1:1. It is used by the management plane for
simulation / replay / strategy validation; the production low-latency data
plane runs the Go implementation. Keeping both in lock-step lets every
backtested strategy be re-validated against the exact same gates that will
guard its live orders.
"""

from __future__ import annotations

import random
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum


class Action(Enum):
    APPROVE = "approve"
    REJECT = "reject"
    DEFER = "defer"


@dataclass
class Decision:
    action: Action
    reason: str = ""


@dataclass
class Order:
    order_id: str
    strategy_id: str
    instrument: str
    side: str  # BUY | SELL
    quantity: int
    price: float


@dataclass
class Config:
    # circuit breaker
    circuit_loss_pct: float = -0.03
    strategy_loss_pct: float = -0.015
    # portfolio limits
    max_position_pct: float = 0.10
    max_sector_pct: float = 0.30
    # dynamic stops
    warn_stop_pct: float = -0.05
    hard_stop_pct: float = -0.08
    trailing_start_pct: float = 0.08
    trailing_pct: float = 0.05
    atr_multiplier: float = 3.0
    # cancel-rate guard / submit smoother
    cancel_rate_red_line: float = 0.05
    cancel_window_s: float = 60.0
    min_submit_interval_s: float = 0.05
    submit_jitter: float = 0.4
    max_force_close_fails: int = 3


class RiskManager:
    """In-memory risk gate. Thread-safe. Every order must pass check_order."""

    def __init__(self, cfg: Config | None = None, now=None):
        self.cfg = cfg or Config()
        self._now = now or time.monotonic
        self._lock = threading.Lock()

        self.net_asset = 0.0
        self.daily_pnl_pct = 0.0
        self.strategy_pnl_pct: dict[str, float] = {}

        self.position_value: dict[str, float] = {}
        self.sector_value: dict[str, float] = {}
        self.sector_of: dict[str, str] = {}

        self.frozen = False
        self.frozen_strategies: set[str] = set()
        self.force_close_fails = 0

        self.submits: deque[float] = deque()
        self.cancels: deque[float] = deque()
        self.last_submit: float | None = None

    # ---------- state setters ----------

    def set_account_snapshot(self, net_asset: float, daily_pnl_pct: float,
                             strategy_pnl_pct: dict[str, float] | None = None):
        with self._lock:
            self.net_asset = net_asset
            self.daily_pnl_pct = daily_pnl_pct
            if strategy_pnl_pct:
                self.strategy_pnl_pct.update(strategy_pnl_pct)

    def set_position(self, instrument: str, market_value: float):
        with self._lock:
            old = self.position_value.get(instrument, 0.0)
            self.position_value[instrument] = market_value
            sector = self.sector_of.get(instrument)
            if sector:
                self.sector_value[sector] = self.sector_value.get(sector, 0.0) + market_value - old

    def set_sector_mapping(self, instrument: str, sector: str):
        with self._lock:
            prev = self.sector_of.get(instrument)
            if prev == sector:
                return
            if prev:
                self.sector_value[prev] = self.sector_value.get(prev, 0.0) - self.position_value.get(instrument, 0.0)
            self.sector_of[instrument] = sector
            v = self.position_value.get(instrument, 0.0)
            if v > 0:
                self.sector_value[sector] = self.sector_value.get(sector, 0.0) + v

    def record_submit(self):
        with self._lock:
            t = self._now()
            self.submits.append(t)
            self.last_submit = t

    def record_cancel(self):
        with self._lock:
            self.cancels.append(self._now())

    def record_force_close_fail(self):
        with self._lock:
            self.force_close_fails += 1
            if self.force_close_fails >= self.cfg.max_force_close_fails:
                self.frozen = True

    def manual_unlock(self):
        with self._lock:
            self.frozen = False
            self.force_close_fails = 0

    def is_frozen(self) -> bool:
        with self._lock:
            return self.frozen

    # ---------- the gate ----------

    def check_order(self, order: Order) -> Decision:
        with self._lock:
            d = self._circuit_breaker(order)
            if d.action is not Action.APPROVE:
                return d
            d = self._portfolio_level(order)
            if d.action is not Action.APPROVE:
                return d
            d = self._order_level(order)
            if d.action is not Action.APPROVE:
                return d
            return self._cancel_rate_guard(order)

    def _circuit_breaker(self, order: Order) -> Decision:
        if self.frozen:
            return Decision(Action.REJECT, "global circuit breaker active: manual unlock required")
        if self.net_asset > 0 and self.daily_pnl_pct <= self.cfg.circuit_loss_pct:
            self.frozen = True
            return Decision(Action.REJECT, f"daily loss {self.daily_pnl_pct:.2%} hit circuit breaker")
        if self.strategy_pnl_pct.get(order.strategy_id, 0.0) <= self.cfg.strategy_loss_pct:
            self.frozen_strategies.add(order.strategy_id)
            return Decision(Action.REJECT, f"strategy {order.strategy_id} frozen")
        return Decision(Action.APPROVE, "circuit breaker clear")

    def _portfolio_level(self, order: Order) -> Decision:
        if order.side == "SELL":
            return Decision(Action.APPROVE, "sell reduces exposure")
        if self.net_asset <= 0:
            return Decision(Action.REJECT, "net asset not initialized")
        delta = order.quantity * order.price
        cur = self.position_value.get(order.instrument, 0.0)
        if (cur + delta) / self.net_asset > self.cfg.max_position_pct:
            return Decision(Action.REJECT,
                            f"single-stock position would reach {(cur+delta)/self.net_asset:.1%} > cap")
        sector = self.sector_of.get(order.instrument)
        if sector:
            expo = self.sector_value.get(sector, 0.0) + delta
            if expo / self.net_asset > self.cfg.max_sector_pct:
                return Decision(Action.REJECT,
                                f"sector {sector} concentration would reach {expo/self.net_asset:.1%} > cap")
        return Decision(Action.APPROVE, "portfolio limits clear")

    def _order_level(self, order: Order) -> Decision:
        if order.quantity <= 0:
            return Decision(Action.REJECT, "order quantity must be positive")
        if order.price <= 0:
            return Decision(Action.REJECT, "order price must be positive")
        if not order.strategy_id:
            return Decision(Action.REJECT, "strategy id is required")
        return Decision(Action.APPROVE, "order sane")

    def _cancel_rate_guard(self, order: Order) -> Decision:
        now = self._now()
        cut = now - self.cfg.cancel_window_s
        while self.submits and self.submits[0] < cut:
            self.submits.popleft()
        while self.cancels and self.cancels[0] < cut:
            self.cancels.popleft()

        if self.submits:
            rate = len(self.cancels) / len(self.submits)
            if rate > self.cfg.cancel_rate_red_line:
                return Decision(Action.REJECT, f"cancel rate {rate:.1%} above red line")

        if self.last_submit is not None:
            gap = now - self.last_submit
            need = self.cfg.min_submit_interval_s * (1 + self.cfg.submit_jitter * random.random())
            if gap < need:
                return Decision(Action.DEFER, f"submit smoother: gap {gap*1000:.1f}ms < {need*1000:.1f}ms")
        return Decision(Action.APPROVE, "cancel-rate guard clear")


@dataclass
class Position:
    instrument: str
    avg_cost: float
    quantity: int
    trailing_high: float = 0.0
    stop_price: float = 0.0


@dataclass
class TrailingEvent:
    warned: bool = False
    closed: bool = False
    reason: str = ""


class TrailingStop:
    """Three-layer dynamic stop: hard stop / trailing stop / ATR stop."""

    def __init__(self, cfg: Config | None = None):
        self.cfg = cfg or Config()

    def update(self, pos: Position, price: float, atr: float) -> TrailingEvent:
        ev = TrailingEvent()
        if pos.quantity <= 0 or pos.avg_cost <= 0:
            return ev
        unrealized = (price - pos.avg_cost) / pos.avg_cost

        # layer 1: hard stop (warn at -5%, force close at -8%)
        if unrealized <= self.cfg.warn_stop_pct:
            ev.warned = True
            if unrealized <= self.cfg.hard_stop_pct:
                ev.closed = True
                ev.reason = "hard stop"
                return ev

        # layer 2: trailing stop (armed after +8% profit, trail 5% from high)
        if unrealized >= self.cfg.trailing_start_pct:
            pos.trailing_high = max(pos.trailing_high, price)
            trail = pos.trailing_high * (1 - self.cfg.trailing_pct)
            pos.stop_price = max(pos.stop_price, trail)  # ratchet up only
            if price <= pos.stop_price:
                ev.closed = True
                ev.reason = "trailing stop"
                return ev

        # layer 3: ATR stop (3*ATR below cost)
        if pos.avg_cost - price >= self.cfg.atr_multiplier * atr:
            ev.closed = True
            ev.reason = "ATR stop"
        return ev
