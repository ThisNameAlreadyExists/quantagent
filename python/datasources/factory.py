"""数据源工厂：按配置选择实现。"""

from __future__ import annotations

from config import DataSourceConfig

from .base import DataSource
from .sim import SimDataSource
from .tushare import TushareDataSource

_REGISTRY: dict[str, type[DataSource]] = {
    "sim": SimDataSource,        # 模拟/离线
    "tushare": TushareDataSource,  # Tushare Pro（真实 HTTP）
}


def supported_providers() -> list[str]:
    return sorted(_REGISTRY)


def create_datasource(cfg: DataSourceConfig) -> DataSource:
    if cfg.provider in ("akshare", "wind", "ifind", "qmt"):
        # 惰性加载：避免未安装依赖时 import 失败
        if cfg.provider == "akshare":
            from .akshare import AkShareDataSource
            return AkShareDataSource(cfg.params)
        if cfg.provider == "wind":
            from .stubs import WindDataSource
            return WindDataSource(cfg.params)
        if cfg.provider == "ifind":
            from .stubs import IFinDDataSource
            return IFinDDataSource(cfg.params)
        if cfg.provider == "qmt":
            from .qmt import QMTDataSource
            return QMTDataSource(cfg.params)
    cls = _REGISTRY.get(cfg.provider)
    if cls is None:
        raise ValueError(
            f"不支持的数据源 provider: {cfg.provider!r}，可选: {supported_providers() + ['akshare','wind','ifind','qmt']}")
    return cls(cfg.params)
