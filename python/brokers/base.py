"""券商适配器统一契约（对齐 Go 侧 oms.Broker）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


class BrokerError(Exception):
    pass


@dataclass
class BrokerOrder:
    order_id: str
    strategy_id: str
    instrument: str
    side: str          # BUY | SELL
    quantity: int
    price: float
    created_at: str = ""


@dataclass
class BrokerFill:
    order_id: str
    quantity: int
    price: float
    ts: str = ""


class BrokerAdapter(ABC):
    """券商通道抽象：connect 校验凭据，submit/cancel/query 完成交易操作。

    生产要求：断线指数退避重连、订单对账（以券商侧为准）、
    密钥经 HSM/AES-256（本层只引用环境变量名，不落盘明文）。
    """

    name = "base"

    def __init__(self, params: dict | None = None):
        self.params = params or {}

    @abstractmethod
    def connect(self) -> None:
        """建立会话；凭据缺失/不可用必须抛 BrokerError（含可读提示）。"""

    @abstractmethod
    def submit(self, o: BrokerOrder) -> str:
        """提交委托，返回券商侧报单号。"""

    @abstractmethod
    def cancel(self, order_id: str) -> None:
        """撤单（已成交则抛 BrokerError）。"""

    @abstractmethod
    def query(self, order_id: str) -> dict:
        """查询委托状态: {"order_id", "status", "filled_qty", "avg_price"}。"""

    def close(self) -> None:
        pass
