"""Lightweight event-driven backtest engine (A-share style: T+1, 100-share
lots, commission + slippage). Strategies implement `next(ctx)`; the engine
fills pending orders at the day's close and marks equity at each close.

Used by the strategy factory to validate guru-generated code in a sandbox.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class PendingOrder:
    instrument: str
    qty: int  # >0 buy, <0 sell
    limit_price: Optional[float] = None
    tag: str = ""


@dataclass
class Trade:
    instrument: str
    side: str
    qty: int
    price: float
    date: object
    pnl: float
    tag: str = ""


class Context:
    """Strategy-facing view of the engine. No look-ahead: all series end at
    the current bar."""

    def __init__(self, engine: "_Engine"):
        self._e = engine

    @property
    def symbols(self) -> list[str]:
        return self._e.symbols

    @property
    def i(self) -> int:
        return self._e.i

    def bars(self, inst: str) -> list[dict]:
        return self._e.data[inst][: self._e.i + 1]

    def closes(self, inst: str) -> list[float]:
        return [b["close"] for b in self.bars(inst)]

    def highs(self, inst: str) -> list[float]:
        return [b["high"] for b in self.bars(inst)]

    def lows(self, inst: str) -> list[float]:
        return [b["low"] for b in self.bars(inst)]

    def close(self, inst: str) -> float:
        return self._e.data[inst][self._e.i]["close"]

    def high(self, inst: str) -> float:
        return self._e.data[inst][self._e.i]["high"]

    def low(self, inst: str) -> float:
        return self._e.data[inst][self._e.i]["low"]

    def volume(self, inst: str) -> float:
        return self._e.data[inst][self._e.i]["volume"]

    def volume_ratio(self, inst: str, window: int = 20) -> float:
        vols = [b["volume"] for b in self._e.data[inst][max(0, self._e.i - window):self._e.i]]
        if not vols:
            return 1.0
        avg = sum(vols) / len(vols)
        return self.volume(inst) / avg if avg > 0 else 1.0

    def position(self, inst: str) -> int:
        return self._e.positions.get(inst, 0)

    def avg_cost(self, inst: str) -> float:
        return self._e.avg_cost.get(inst, 0.0)

    @property
    def cash(self) -> float:
        return self._e.cash

    def order(self, instrument: str, qty: int, limit_price: Optional[float] = None, tag: str = ""):
        self._e.pending.append(PendingOrder(instrument, int(qty), limit_price, tag))


class Strategy(ABC):
    params: dict = {}

    def __init__(self):
        # 子类只需声明 params；self.p 提供可变的参数字典
        self.p = dict(type(self).params)

    @abstractmethod
    def next(self, ctx: Context) -> None: ...


@dataclass
class BacktestConfig:
    start_cash: float = 1_000_000.0
    commission: float = 0.0003  # 双边费率（万三）
    slippage: float = 0.0002    # 单边滑点
    lot_size: int = 100         # A股一手


@dataclass
class BacktestResult:
    equity_curve: list  # [(date, equity)]
    drawdown_series: list  # [(date, drawdown_pct)]
    trades: list
    metrics: dict
    n_days: int


def run_backtest(strategy: Strategy, data: dict[str, list[dict]],
                 cfg: Optional[BacktestConfig] = None) -> BacktestResult:
    cfg = cfg or BacktestConfig()
    symbols = list(data.keys())
    n = len(data[symbols[0]])
    engine = _Engine(strategy, data, symbols, n, cfg)
    return engine.run()


def _metrics(equity_curve: list, trades: list) -> dict:
    eqs = [e for _, e in equity_curve]
    if len(eqs) < 2 or eqs[0] <= 0:
        return {"total_return": 0.0, "annual_return": 0.0, "sharpe": 0.0,
                "sortino": 0.0, "max_drawdown": 0.0, "win_rate": 0.0,
                "profit_factor": 0.0, "trade_count": 0}
    returns = [eqs[i] / eqs[i - 1] - 1 for i in range(1, len(eqs))]
    n = len(returns)
    total = eqs[-1] / eqs[0] - 1
    annual = (1 + total) ** (252 / n) - 1 if n > 0 else 0.0
    mean = sum(returns) / n if n else 0.0
    var = sum((r - mean) ** 2 for r in returns) / n if n else 0.0
    std = math.sqrt(var)
    sharpe = mean / std * math.sqrt(252) if std > 0 else 0.0
    downside = [r for r in returns if r < 0]
    dstd = math.sqrt(sum(r * r for r in downside) / n) if n else 0.0
    sortino = mean / dstd * math.sqrt(252) if dstd > 0 else 0.0

    peak = eqs[0]
    mdd = 0.0
    for e in eqs:
        if e > peak:
            peak = e
        dd = (peak - e) / peak
        if dd > mdd:
            mdd = dd

    wins = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl <= 0]
    gp = sum(t.pnl for t in wins)
    gl = abs(sum(t.pnl for t in losses))
    pf = gp / gl if gl > 0 else (1.0 if gp > 0 else 0.0)
    return {"total_return": total, "annual_return": annual, "sharpe": sharpe,
            "sortino": sortino, "max_drawdown": mdd,
            "win_rate": len(wins) / len(trades) if trades else 0.0,
            "profit_factor": pf, "trade_count": len(trades)}


class _Engine:
    def __init__(self, strategy: Strategy, data, symbols, n, cfg):
        self.strategy = strategy
        self.data = data
        self.symbols = symbols
        self.n = n
        self.cfg = cfg
        self.cash = cfg.start_cash
        self.positions: dict[str, int] = {}
        self.avg_cost: dict[str, float] = {}
        self.trades: list = []
        self.pending: list = []
        self.i = 0

    def run(self) -> BacktestResult:
        ctx = Context(self)
        eq_curve, dd_series = [], []
        peak = self.cfg.start_cash
        for i in range(self.n):
            self.i = i
            self.pending = []
            self.strategy.next(ctx)
            self._execute()
            eq = self._equity()
            eq_curve.append((self._date(i), eq))
            if eq > peak:
                peak = eq
            dd_series.append((self._date(i), (peak - eq) / peak if peak > 0 else 0.0))
        m = _metrics(eq_curve, self.trades)
        return BacktestResult(equity_curve=eq_curve, drawdown_series=dd_series,
                              trades=self.trades, metrics=m, n_days=self.n)

    def _date(self, i):
        return self.data[self.symbols[0]][i]["date"]

    def _execute(self):
        for po in self.pending:
            bar = self.data[po.instrument][self.i]
            px = po.limit_price if po.limit_price else bar["close"]
            if po.qty > 0:  # BUY
                fill = px * (1 + self.cfg.slippage)
                qty = (po.qty // self.cfg.lot_size) * self.cfg.lot_size
                notional = qty * fill
                fee = notional * self.cfg.commission
                if qty <= 0 or notional + fee > self.cash:
                    continue
                self.cash -= notional + fee
                old = self.positions.get(po.instrument, 0)
                self.positions[po.instrument] = old + qty
                cost = self.avg_cost.get(po.instrument, 0.0)
                self.avg_cost[po.instrument] = (cost * old + notional) / (old + qty)
                self.trades.append(Trade(po.instrument, "BUY", qty, fill,
                                         self._date(self.i), 0.0, po.tag))
            else:  # SELL
                qty = min(-po.qty, self.positions.get(po.instrument, 0))
                if qty <= 0:
                    continue
                fill = px * (1 - self.cfg.slippage)
                proceeds = qty * fill
                fee = proceeds * self.cfg.commission
                self.cash += proceeds - fee
                self.positions[po.instrument] -= qty
                pnl = (fill - self.avg_cost.get(po.instrument, 0.0)) * qty - fee
                self.trades.append(Trade(po.instrument, "SELL", qty, fill,
                                         self._date(self.i), pnl, po.tag))
                if self.positions[po.instrument] == 0:
                    self.avg_cost[po.instrument] = 0.0

    def _equity(self) -> float:
        eq = self.cash
        for inst, q in self.positions.items():
            eq += q * self.data[inst][self.i]["close"]
        return eq
