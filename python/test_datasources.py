import os
import unittest

import httpx

from config import DataSourceConfig
from datasources import DataSourceError, create_datasource, supported_providers
from datasources.tushare import TushareDataSource


def _tushare_ok(fields, items):
    return {"code": 0, "data": {"fields": fields, "items": items}}


class TestDataSources(unittest.TestCase):

    def tearDown(self):
        os.environ.pop("TUSHARE_TOKEN", None)

    def test_supported(self):
        self.assertIn("sim", supported_providers())
        self.assertIn("tushare", supported_providers())

    def test_sim_klines(self):
        ds = create_datasource(DataSourceConfig(provider="sim"))
        bars = ds.klines("600000.SH")
        self.assertEqual(len(bars), 120)
        self.assertIn("close", bars[0])
        self.assertEqual(len(ds.financials("600000.SH")), 1)

    def test_tushare_klines_with_mock(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=_tushare_ok(
                ["ts_code", "trade_date", "open", "high", "low", "close", "vol"],
                [["600000.SH", "20250602", 10.0, 10.5, 9.9, 10.3, 100000],
                 ["600000.SH", "20250601", 9.8, 10.0, 9.7, 9.9, 90000]]))

        ds = TushareDataSource(
            {"token": "t", "base_url": "https://api.tushare.pro"},
            transport=httpx.MockTransport(handler))
        bars = ds.klines("600000.SH")
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[0]["date"], "20250601")  # 反转后升序
        self.assertEqual(bars[1]["close"], 10.3)

    def test_tushare_missing_token(self):
        os.environ.pop("TUSHARE_TOKEN", None)
        ds = TushareDataSource({})
        with self.assertRaises(DataSourceError) as ctx:
            ds.klines("600000.SH")
        self.assertIn("TUSHARE_TOKEN", str(ctx.exception))

    def test_tushare_api_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"code": 40013, "msg": "权限不足"})

        ds = TushareDataSource({"token": "t"}, transport=httpx.MockTransport(handler))
        with self.assertRaises(DataSourceError):
            ds.klines("600000.SH")

    def test_akshare_requires_install(self):
        ds = create_datasource(DataSourceConfig(provider="akshare"))
        with self.assertRaises(DataSourceError):
            ds.klines("600000.SH")

    def test_wind_requires_license(self):
        os.environ.pop("WIND_KEY", None)
        ds = create_datasource(DataSourceConfig(provider="wind"))
        with self.assertRaises(DataSourceError):
            ds.klines("600000.SH")

    def test_unknown_provider(self):
        with self.assertRaises(ValueError):
            create_datasource(DataSourceConfig(provider="bogus"))


if __name__ == "__main__":
    unittest.main()
