"""Tushare Pro 数据源（真实 HTTP 实现，可测试）。

需 TUSHARE_TOKEN（或配置文件 token_env 指定的环境变量）。
接口: daily(日线), income/fina_indicator(财务), top_list(龙虎榜),
      moneyflow_hsgt(北向)。HTTP 客户端支持注入 transport（测试用 Mock）。
"""

from __future__ import annotations

import os

import httpx

from datasources.base import DataSource, DataSourceError


class TushareDataSource(DataSource):
    name = "tushare"

    def __init__(self, params: dict | None = None, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(params)
        token_env = self.params.get("token_env", "TUSHARE_TOKEN")
        self.token = self.params.get("token") or os.environ.get(token_env, "")
        self.base_url = self.params.get("base_url", "https://api.tushare.pro").rstrip("/")
        self._transport = transport

    def _call(self, api: str, fields: str = "", **kwargs) -> list[dict]:
        if not self.token:
            raise DataSourceError(
                f"Tushare token 未配置：设置环境变量 {self.params.get('token_env', 'TUSHARE_TOKEN')}"
                "（https://tushare.pro 注册获取积分）")
        body = {"api_name": api, "token": self.token, "params": kwargs, "fields": fields}
        try:
            if self._transport is not None:
                with httpx.Client(transport=self._transport) as client:
                    resp = client.post(f"{self.base_url}", json=body, timeout=20)
            else:
                resp = httpx.post(f"{self.base_url}", json=body, timeout=20)
            resp.raise_for_status()
        except Exception as e:
            raise DataSourceError(f"Tushare 请求失败: {e}") from e
        data = resp.json()
        if data.get("code") != 0:
            raise DataSourceError(f"Tushare 错误: {data.get('msg')}")
        flds = data["data"]["fields"]
        return [dict(zip(flds, row)) for row in data["data"]["items"]]

    def klines(self, instrument: str, start: str = "", end: str = "",
               freq: str = "1d") -> list[dict]:
        rows = self._call("daily", ts_code=instrument,
                          start_date=start.replace("-", ""), end_date=end.replace("-", ""))
        out = []
        for r in rows:  # 注意 daily 按日期倒序，需反转
            out.append({"date": r["trade_date"], "open": r["open"], "high": r["high"],
                        "low": r["low"], "close": r["close"], "volume": r["vol"]})
        out.reverse()
        return out

    def financials(self, instrument: str) -> list[dict]:
        rows = self._call("fina_indicator", ts_code=instrument, fields="end_date,pe,pb,roe")
        return [{"date": r["end_date"], "pe": r.get("pe"), "pb": r.get("pb"),
                 "roe": r.get("roe")} for r in rows]

    def dragon_tiger(self, date: str) -> list[dict]:
        rows = self._call("top_list", trade_date=date.replace("-", ""))
        return [{"code": r["ts_code"], "name": r.get("name", ""),
                 "net_buy": r.get("net_amount", 0)} for r in rows]

    def northbound(self, date: str) -> list[dict]:
        rows = self._call("moneyflow_hsgt", trade_date=date.replace("-", ""))
        return [{"code": r.get("code", ""), "name": r.get("name", ""),
                 "net_buy": r.get("north_money", 0)} for r in rows]
