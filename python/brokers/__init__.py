"""券商适配器包：统一契约 + 主流券商实现。

契约对齐 Go 侧 oms.Broker（Submit/Cancel/Fill），任意券商接入只需实现
BrokerAdapter 四个方法。provider 注册表见 factory.create_broker。
"""

from brokers.base import BrokerAdapter, BrokerError, BrokerFill, BrokerOrder
from brokers.factory import create_broker, supported_providers

__all__ = [
    "BrokerAdapter", "BrokerError", "BrokerFill", "BrokerOrder",
    "create_broker", "supported_providers",
]
