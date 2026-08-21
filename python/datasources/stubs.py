"""机构级数据源骨架：Wind / 同花顺 iFinD。

需采购授权并部署 WindPy / iFinDPy 环境（机构级 API，数据质量高）。
接入后实现 klines/financials/dragon_tiger/northbound 即可。
"""

from __future__ import annotations

import os

from datasources.base import DataSource, DataSourceError


class WindDataSource(DataSource):
    name = "wind"

    def klines(self, instrument: str, start: str = "", end: str = "",
               freq: str = "1d") -> list[dict]:
        if not os.environ.get(self.params.get("api_env", "WIND_KEY")):
            raise DataSourceError("Wind 未配置授权（WIND_KEY）；需采购 Wind 终端/API 并部署 WindPy")
        # 生产接线: w.wsd(instrument, "open,high,low,close,volume", start, end)
        raise DataSourceError("Wind 骨架已就绪：请按 WindPy wsd 接口实现")


class IFinDDataSource(DataSource):
    name = "ifind"

    def klines(self, instrument: str, start: str = "", end: str = "",
               freq: str = "1d") -> list[dict]:
        if not os.environ.get(self.params.get("api_env", "IFIND_KEY")):
            raise DataSourceError("iFinD 未配置授权（IFIND_KEY）；需采购同花顺 iFinD 并部署 iFinDPy")
        # 生产接线: THS_iFinDDB 接口（同花顺 iFinDPy）
        raise DataSourceError("iFinD 骨架已就绪：请按 iFinDPy 接口实现")
