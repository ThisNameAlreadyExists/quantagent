"""中泰 XTP / 华鑫奇点类极速柜台券商适配器（C++/Python SDK）。

XTP 官方提供 Python API（xtp_trader），通常跑在独立 adapter 进程，
Go 引擎通过本系统 gateway 转发（保持 Go 引擎零 cgo 依赖）。
"""

from __future__ import annotations

from brokers.base import BrokerAdapter, BrokerError, BrokerOrder
from brokers.credentials import resolve


class XTPBrokerAdapter(BrokerAdapter):
    name = "xtp"

    def connect(self) -> None:
        # 凭据三级解析: params -> AES-256 密文库 -> BROKER_XTP_* 环境变量（生产清单①）
        cred = resolve(self.name, self.params,
                       ["api_key", "secret_key", "user_id", "ip", "port"])
        if not cred.get("api_key") or not cred.get("secret_key"):
            raise BrokerError(
                "XTP 未配置凭据：config/system.json brokers.xtp 或密文库 "
                "（api_key/secret_key，生产建议 HSM 托管主密钥），并需向券商申请极速柜台权限"
                "（托管机房部署，<500ms 全链路的前提）")
        try:
            from xtp_trader import XTP  # noqa: F401
        except ImportError as e:
            raise BrokerError(
                "XTP Python SDK 未安装（pip install xtp_trader 或券商提供），"
                "且 SDK 需在托管机房/直连网络运行") from e
        return None

    def submit(self, o: BrokerOrder) -> str:
        self.connect()
        # 生产接线: XTP下单(xtp_id) -> 回报回调 -> gateway 转 FillEvent
        raise BrokerError(
            f"XTP 实盘下单骨架已就绪（order_id={o.order_id}），"
            "请在 connect() 成功后按 XTP Python API 完成下单与回报订阅")

    def cancel(self, order_id: str) -> None:
        self.connect()
        raise BrokerError("XTP 撤单骨架已就绪，请按 XTP API 实现")

    def query(self, order_id: str) -> dict:
        self.connect()
        raise BrokerError("XTP 查询骨架已就绪，请按 XTP API 实现")
