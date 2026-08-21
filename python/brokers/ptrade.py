"""恒生 PTrade 券商适配器（云端策略平台 / 终端网关）。

PTrade 为券商托管平台：本系统生成策略代码部署到 PTrade 服务器执行，
或通过 PTrade 网关 REST 接口下发委托。此处实现网关 REST 契约骨架。
"""

from __future__ import annotations

import httpx

from brokers.base import BrokerAdapter, BrokerError, BrokerOrder
from brokers.credentials import resolve


class PTradeBrokerAdapter(BrokerAdapter):
    name = "ptrade"

    def connect(self) -> None:
        # 凭据三级解析: params -> AES-256 密文库 -> BROKER_PTRADE_* 环境变量（生产清单①）
        cred = resolve(self.name, self.params,
                       ["host", "port", "username", "password"])
        if not cred.get("host") or not cred.get("port") or not cred.get("username") \
                or not cred.get("password"):
            raise BrokerError(
                "PTrade 未配置完整：config/system.json brokers.ptrade 需 host/port/username，"
                "密码走密文库（配置页保存）或环境变量 BROKER_PTRADE_PASSWORD")
        return None

    def _base(self) -> str:
        return f"http://{self.params.get('host')}:{self.params.get('port')}"

    def submit(self, o: BrokerOrder) -> str:
        self.connect()
        # 生产: POST {base}/order {"username","password", ...} 按券商 PTrade 网关契约
        raise BrokerError(
            f"PTrade 实盘下单骨架已就绪（order_id={o.order_id}），"
            "请按贵司 PTrade 网关接口文档实现 _base()/order 调用")

    def cancel(self, order_id: str) -> None:
        self.connect()
        raise BrokerError("PTrade 撤单骨架已就绪，请按 PTrade 网关契约实现")

    def query(self, order_id: str) -> dict:
        self.connect()
        raise BrokerError("PTrade 查询骨架已就绪，请按 PTrade 网关契约实现")
