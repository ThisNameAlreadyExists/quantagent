"""迅投 QMT 行情数据源（xtquant 本地行情，Level-2 需订阅权限）。

与 brokers.qmt 同套终端；配置 datasources.qmt.path。
"""

from __future__ import annotations

from datasources.base import DataSource, DataSourceError


class QMTDataSource(DataSource):
    name = "qmt"

    def klines(self, instrument: str, start: str = "", end: str = "",
               freq: str = "1d") -> list[dict]:
        try:
            from xtquant import xtdata  # noqa: F401
        except ImportError as e:
            raise DataSourceError(
                "QMT 行情不可用：请安装迅投 QMT 终端并 pip install xtquant；"
                "Level-2（十档/逐笔）需向营业部单独订阅") from e
        # 生产接线: xtdata.get_market_data_ex([], [instrument], period=freq, start_time=start)
        # 注意: 历史数据需先 xtdata.download_history_data 全量预热
        raise DataSourceError("QMT 行情骨架已就绪：请按 xtdata.get_market_data_ex 实现并做字段映射")
