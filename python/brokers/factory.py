"""券商适配器工厂：按配置选择实现。"""

from __future__ import annotations

from brokers.base import BrokerAdapter
from brokers.ptrade import PTradeBrokerAdapter
from brokers.qmt import QMTBrokerAdapter
from brokers.sim import SimBrokerAdapter
from brokers.xtp import XTPBrokerAdapter
from config import BrokerConfig

_REGISTRY: dict[str, type[BrokerAdapter]] = {
    "sim": SimBrokerAdapter,     # 模拟/纸面
    "qmt": QMTBrokerAdapter,     # 迅投 QMT（xtquant）
    "ptrade": PTradeBrokerAdapter,  # 恒生 PTrade
    "xtp": XTPBrokerAdapter,     # 中泰 XTP / 华鑫奇点类极速柜台
}


def supported_providers() -> list[str]:
    return sorted(_REGISTRY)


def create_broker(cfg: BrokerConfig) -> BrokerAdapter:
    cls = _REGISTRY.get(cfg.provider)
    if cls is None:
        raise ValueError(
            f"不支持的券商 provider: {cfg.provider!r}，可选: {supported_providers()}")
    return cls(cfg.params)
