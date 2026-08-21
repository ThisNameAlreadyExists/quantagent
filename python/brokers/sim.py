"""模拟券商（纸面交易）：限价立即全额成交，用于回测/演示/网关自测。"""

from __future__ import annotations

from datetime import datetime

from brokers.base import BrokerAdapter, BrokerError, BrokerFill, BrokerOrder


class SimBrokerAdapter(BrokerAdapter):
    name = "sim"

    def __init__(self, params: dict | None = None):
        super().__init__(params)
        self.orders: dict[str, BrokerOrder] = {}
        self.fills: dict[str, list[BrokerFill]] = {}
        self.cancelled: set[str] = set()

    def connect(self) -> None:
        return None  # 模拟通道无需凭据

    def submit(self, o: BrokerOrder) -> str:
        self.orders[o.order_id] = o
        self.fills[o.order_id] = [
            BrokerFill(o.order_id, o.quantity, o.price, datetime.now().isoformat(timespec="seconds"))
        ]
        return o.order_id

    def cancel(self, order_id: str) -> None:
        if order_id in self.fills and self.fills[order_id]:
            raise BrokerError(f"order {order_id} already filled")
        if order_id not in self.orders:
            raise BrokerError(f"order {order_id} not found")
        self.cancelled.add(order_id)

    def query(self, order_id: str) -> dict:
        if order_id not in self.orders:
            raise BrokerError(f"order {order_id} not found")
        fills = self.fills.get(order_id, [])
        filled_qty = sum(f.quantity for f in fills)
        status = "FILLED" if filled_qty >= self.orders[order_id].quantity else (
            "CANCELLED" if order_id in self.cancelled else "SUBMITTED")
        avg = (sum(f.price * f.quantity for f in fills) / filled_qty) if filled_qty else 0.0
        return {"order_id": order_id, "status": status,
                "filled_qty": filled_qty, "avg_price": round(avg, 4)}
