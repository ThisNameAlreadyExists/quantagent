"""券商网关服务：把配置的券商适配器暴露为 REST，供 Go 引擎 HTTPBroker 调用。

端点:
  POST /orders             提交委托 {"order_id","strategy_id","instrument","side","quantity","price"}
  POST /orders/{id}/cancel  撤单
  GET  /orders/{id}         查询 {"order_id","status","filled_qty","avg_price"}
  GET  /health              当前券商通道
  POST /reload              从配置库重载券商适配器（配置页保存后调用）

配置优先级: runtime_settings(db, 配置页写入) > config/system.json > 默认。
运行: cd quantagent && .venv/bin/uvicorn --app-dir python gateway:app --port 9000
配合 Go 引擎: BROKER=http HTTP_GATEWAY_URL=http://127.0.0.1:9000 go run ./cmd/quantengine
"""

from __future__ import annotations

import os

from fastapi import FastAPI, HTTPException

from brokers import BrokerError, BrokerOrder, create_broker
from config import apply_overrides, load_config
from db import Store

_db_path = os.environ.get("QUANTAGENT_DB", ":memory:")
_store = Store(_db_path)

# 可变状态：/reload 后重建适配器（配置页改券商无需重启网关）
_state: dict = {}


def _reload_adapter() -> None:
    cfg = apply_overrides(load_config(), _store.load_settings())
    adapter = create_broker(cfg.broker)
    adapter.connect()  # 凭据缺失启动即失败（fail fast）
    _state["cfg"] = cfg
    _state["adapter"] = adapter


def create_app(cfg=None) -> FastAPI:
    if cfg is not None:
        # 测试注入：跳过 db/文件加载
        adapter = create_broker(cfg.broker)
        adapter.connect()
        _state["cfg"] = cfg
        _state["adapter"] = adapter
    else:
        _reload_adapter()

    app = FastAPI(title="QuantAgent Broker Gateway", version="0.1.0")
    adapter = _state["adapter"]
    cfg = _state["cfg"]

    @app.get("/health")
    def health():
        return {"status": "ok", "broker": adapter.name, "provider": cfg.broker.provider}

    @app.post("/reload")
    def reload():
        """从配置库(db)重载券商适配器（配置页保存后调用）。"""
        try:
            _reload_adapter()
            return {"status": "ok", "broker": _state["adapter"].name,
                    "provider": _state["cfg"].broker.provider}
        except BrokerError as e:
            raise HTTPException(502, f"券商配置不可用: {e}")

    @app.post("/orders")
    def submit(body: dict):
        try:
            oid = _state["adapter"].submit(BrokerOrder(
                order_id=body["order_id"],
                strategy_id=body.get("strategy_id", ""),
                instrument=body["instrument"],
                side=body["side"],
                quantity=int(body["quantity"]),
                price=float(body["price"]),
            ))
            return {"order_id": oid}
        except BrokerError as e:
            raise HTTPException(502, str(e))
        except (KeyError, TypeError, ValueError) as e:
            raise HTTPException(400, f"无效委托: {e}")

    @app.post("/orders/{order_id}/cancel")
    def cancel(order_id: str):
        try:
            _state["adapter"].cancel(order_id)
            return {"status": "cancelled"}
        except BrokerError as e:
            raise HTTPException(409, str(e))

    @app.get("/orders/{order_id}")
    def query(order_id: str):
        try:
            return _state["adapter"].query(order_id)
        except BrokerError as e:
            raise HTTPException(404, str(e))

    return app


app = create_app()
