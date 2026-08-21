"""数据源统一契约。

生产分层（对应架构）：
- 实时 Level-2：qmt(xtquant行情) / 券商自带
- 历史K线/财务/龙虎榜/北向：tushare / akshare / wind / ifind
- 政策文本：newsfeeds（独立模块，RSS + 财联社 API）
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class DataSourceError(Exception):
    pass


class DataSource(ABC):
    name = "base"

    def __init__(self, params: dict | None = None):
        self.params = params or {}

    # ---------- 必须实现 ----------

    @abstractmethod
    def klines(self, instrument: str, start: str = "", end: str = "",
               freq: str = "1d") -> list[dict]:
        """日/分钟K线: [{"date","open","high","low","close","volume"}]。"""

    # ---------- 可选覆盖（默认空实现） ----------

    def financials(self, instrument: str) -> list[dict]:
        """财报/估值: [{"date","pe","pb","roe",...}]。"""
        return []

    def dragon_tiger(self, date: str) -> list[dict]:
        """龙虎榜: [{"code","name","net_buy",...}]。"""
        return []

    def northbound(self, date: str) -> list[dict]:
        """北向资金（盘后）: [{"code","name","net_buy",...}]。"""
        return []

    def quotes(self, instruments: list[str]) -> list[dict]:
        """实时快照: [{"code","name","last","bid1",...}]。"""
        return []
