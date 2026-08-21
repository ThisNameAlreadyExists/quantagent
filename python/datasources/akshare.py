"""免费数据源适配器：AkShare（开发/原型用，接口不稳定勿用于生产）。

AkShare 需 `pip install akshare`；依赖 pandas，本适配器惰性导入。
"""

from __future__ import annotations

from datasources.base import DataSource, DataSourceError


class AkShareDataSource(DataSource):
    name = "akshare"

    def klines(self, instrument: str, start: str = "", end: str = "",
               freq: str = "1d") -> list[dict]:
        try:
            import akshare as ak  # noqa: F401
        except ImportError as e:
            raise DataSourceError(
                "AkShare 未安装（pip install akshare）；仅建议开发/原型使用，生产请用 tushare/wind/ifind") from e
        # 生产接线: ak.stock_zh_a_hist(symbol=..., period="daily", start_date=..., end_date=...)
        # 注意: 该接口数据来自公开网页，稳定性无保证（架构文档已标注）
        raise DataSourceError("AkShare 骨架已就绪：请按 akshare 官方接口实现 stock_zh_a_hist 并做字段映射")
