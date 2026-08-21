"""迅投 QMT（xtquant）券商适配器：本地终端行情+交易。

接入前置条件（开通后向营业部申请）：
  1. 安装迅投 QMT 终端并登录（含开通量化交易权限，通常 50 万资金门槛）；
  2. 终端"模型交易"目录可被 xtquant 调用；
  3. pip install xtquant（终端自带或 PyPI）。
配置: brokers.qmt.path / session_id / account_id（见 config/system.json）。
"""

from __future__ import annotations

from brokers.base import BrokerAdapter, BrokerError, BrokerOrder
from brokers.credentials import resolve


class QMTBrokerAdapter(BrokerAdapter):
    name = "qmt"

    def connect(self) -> None:
        try:
            from xtquant import xttrader  # noqa: F401
        except ImportError as e:
            raise BrokerError(
                "QMT(xtquant) 不可用：请先安装迅投 QMT 终端并 `pip install xtquant`，"
                "再在 config/system.json 配置 brokers.qmt.path") from e
        # 凭据三级解析: params -> AES-256 密文库 -> BROKER_QMT_* 环境变量（生产清单①）
        cred = resolve(self.name, self.params, ["account_id", "path", "session_id"])
        if not cred.get("account_id"):
            raise BrokerError(
                "QMT 未配置 account_id（config/system.json brokers.qmt.account_id，"
                "或密文库/环境变量 BROKER_QMT_ACCOUNT_ID）")
        # 生产接线（xtquant 官方 API 形态）:
        #   trader = xttrader.XtQuantTrader(cred['path'], int(cred['session_id'] or 0))
        #   trader.start(); trader.connect()  # 断线自动重连由终端保证
        #   trader.subscribe(account)         # 订阅资金/委托/成交回报
        return None

    def submit(self, o: BrokerOrder) -> str:
        self.connect()
        # 生产接线: trader.order_stock(account, o.instrument, o.side, o.quantity,
        #                              xtconstant.FIX_PRICE, o.price, 'strategy', o.order_id)
        # 返回 XtOrderID 作为券商侧报单号
        raise BrokerError(
            f"QMT 实盘下单骨架已就绪（order_id={o.order_id}），"
            "请在 connect() 成功后按 xtquant 官方 API 完成 order_stock 调用")

    def cancel(self, order_id: str) -> None:
        self.connect()
        # 生产接线: trader.cancel_order_stock(account, order_id)
        raise BrokerError("QMT 撤单骨架已就绪，请按 xtquant 官方 API 完成 cancel_order_stock")

    def query(self, order_id: str) -> dict:
        self.connect()
        # 生产接线: trader.query_stock_orders(account) / query_stock_trades(account)
        raise BrokerError("QMT 查询骨架已就绪，请按 xtquant 官方 API 完成 query_stock_orders")
