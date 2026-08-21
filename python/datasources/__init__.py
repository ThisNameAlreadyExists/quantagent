"""数据源适配器包：统一契约 + 主流数据源。

契约：klines / financials / dragon_tiger / northbound / quotes。
provider 注册表见 datasources.factory.create_datasource。
"""

from datasources.base import DataSource, DataSourceError
from datasources.factory import create_datasource, supported_providers

__all__ = ["DataSource", "DataSourceError", "create_datasource", "supported_providers"]
