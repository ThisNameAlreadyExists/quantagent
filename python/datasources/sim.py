"""模拟数据源：确定性合成行情 + 假财务/龙虎榜/北向（离线可用）。"""

from __future__ import annotations

from datasources.base import DataSource
from marketdata import generate_ohlcv


class SimDataSource(DataSource):
    name = "sim"

    def klines(self, instrument: str, start: str = "", end: str = "",
               freq: str = "1d") -> list[dict]:
        seed = abs(hash(instrument)) % 10000 + 1
        bars = generate_ohlcv(n_days=120, seed=seed, start=10.0 + (seed % 5) * 2.0)
        if start:
            bars = [b for b in bars if b["date"] >= start]
        if end:
            bars = [b for b in bars if b["date"] <= end]
        return bars

    def financials(self, instrument: str) -> list[dict]:
        seed = abs(hash(instrument)) % 100
        return [{"date": "2024-12-31", "pe": round(15 + seed % 30, 2),
                 "pb": round(1.5 + (seed % 10) / 10, 2),
                 "roe": round(8 + (seed % 15), 2)}]

    def dragon_tiger(self, date: str) -> list[dict]:
        return [{"code": "600584.SH", "name": "长电科技", "net_buy": 12_300_000}]

    def northbound(self, date: str) -> list[dict]:
        return [{"code": "600584.SH", "name": "长电科技", "net_buy": 4_500_000}]

    def quotes(self, instruments: list[str]) -> list[dict]:
        return [{"code": c, "name": c, "last": 10.0 + (abs(hash(c)) % 100) / 10} for c in instruments]
