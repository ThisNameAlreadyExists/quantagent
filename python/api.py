"""智盈·QuantAgent 控制面 API (FastAPI)。

管控面职责（低频、高智）：策略工厂/查询、政策解析、趋势推荐、自动打新、
告警、风控状态。实时数据面（Go quantengine，<500ms 链路）独立运行，
本 API 通过 HTTP 与其对接，不参与实时下单路径。

默认使用内存 SQLite（测试友好）；生产设置 QUANTAGENT_DB 指向数据文件，
并通过 ALERT_WEBHOOK_URL 配置企微/飞书机器人。
"""

from __future__ import annotations

import os
from datetime import datetime

from fastapi import FastAPI, HTTPException

from alerts import AlertBus, ConsoleSink, WebhookSink, kline_card
from brokers import BrokerError, create_broker, supported_providers as broker_providers
from config import BrokerConfig, DataSourceConfig, apply_overrides, load_config
from datasources import DataSourceError, create_datasource, supported_providers as ds_providers
from db import Store, create_store
from indicators import golden_cross, kdj, macd
from ipo import IPOEngine, NewIssue
from llm_client import LLMClient
from marketdata import generate_universe
from newsfeeds import feeds_from_config
from policy import (CrossCheckedPolicyAnalyzer, LLMPolicyAnalyzer,
                    RuleBasedPolicyAnalyzer)
from policy_eval import run_eval_report
from policy_rag import build_rag
from recommender import FundFlow, Recommender, TechnicalSignal
from strategy_factory import StrategyFactory, StrategyGate
from universe import SECTOR_MAP, all_instruments

app = FastAPI(title="智盈·QuantAgent 控制面", version="0.1.0")

# 关系存储: QUANTAGENT_DB(sqlite) 或 QUANTAGENT_DB_DSN(postgres://...)（生产清单②）
store = create_store()
# 政策全文存储（MongoDB, 生产清单②④）: 配置 QUANTAGENT_MONGO_URI 后用于 RAG 检索
try:
    from storage import create_policy_store
    _policy_store = create_policy_store()
except Exception:
    _policy_store = None

_rules = RuleBasedPolicyAnalyzer()

# ---------- 运行时状态（配置页可热重建） ----------
# 优先级: runtime_settings(db) > config/system.json + 环境变量 > 内置默认
_state: dict = {}


def _build_state() -> None:
    """按当前 _cfg 重建 LLM 解析器/策略工厂/数据源（配置页保存后调用）。"""
    global _state
    llm_cfg = _cfg.llm
    llm_client = LLMClient(llm_cfg.base_url, llm_cfg.api_key, llm_cfg.model, llm_cfg.timeout) if llm_cfg.enabled else None
    policy_analyzer = (CrossCheckedPolicyAnalyzer(_rules, LLMPolicyAnalyzer(llm_client))
                       if llm_client else _rules)
    rag = build_rag(store, _policy_store)
    factory = StrategyFactory(store, llm_client=llm_client)
    gate = StrategyGate(store)
    datasource = create_datasource(_cfg.datasource)
    _state.update({
        "llm_cfg": llm_cfg,
        "llm_client": llm_client,
        "policy_analyzer": policy_analyzer,
        "rag": rag,
        "factory": factory,
        "gate": gate,
        "datasource": datasource,
    })


def _rebuild_llm(cfg_llm) -> None:
    """热重建 LLM 相关组件（policy_analyzer / factory）。"""
    global _cfg
    _cfg.llm = cfg_llm
    llm_client = LLMClient(cfg_llm.base_url, cfg_llm.api_key, cfg_llm.model, cfg_llm.timeout) if cfg_llm.enabled else None
    _state["llm_cfg"] = cfg_llm
    _state["llm_client"] = llm_client
    _state["policy_analyzer"] = (CrossCheckedPolicyAnalyzer(_rules, LLMPolicyAnalyzer(llm_client))
                                 if llm_client else _rules)
    _state["factory"] = StrategyFactory(store, llm_client=llm_client)


def _rebuild_datasource() -> None:
    global _cfg
    _state["datasource"] = create_datasource(_cfg.datasource)


_cfg = apply_overrides(load_config(), store.load_settings())
_build_state()

recommender = Recommender(SECTOR_MAP)
ipo_engine = IPOEngine(store)
alerts = AlertBus([
    ConsoleSink(),
    WebhookSink(_cfg.alert_webhook_url),
])


@app.get("/health")
def health():
    return {"status": "ok", "db": store.path, "llm_enabled": _state["llm_cfg"].enabled}


@app.get("/api/config/status")
def config_status():
    """查看当前券商/数据源/LLM/新闻源配置（不暴露密钥）。"""
    return {
        "broker": {
            "provider": _cfg.broker.provider,
            "supported": broker_providers(),
            "note": "切换: 系统配置页 / BROKER_PROVIDER 环境变量",
        },
        "datasource": {
            "provider": _cfg.datasource.provider,
            "supported": ds_providers() + ["akshare", "wind", "ifind", "qmt"],
            "note": "切换: 系统配置页 / DATASOURCE_PROVIDER 环境变量",
        },
        "llm": {
            "enabled": _state["llm_cfg"].enabled,
            "provider": _state["llm_client"].provider if _state["llm_client"] else None,
            "base_url": _state["llm_cfg"].base_url,
            "model": _state["llm_cfg"].model,
        },
        "newsfeeds": {"rss_count": len(_cfg.newsfeeds)},
        "alert_webhook_configured": bool(_cfg.alert_webhook_url),
    }


@app.get("/api/llm/status")
def llm_status():
    """查看当前 LLM 服务配置（不暴露密钥）。"""
    return {
        "enabled": _state["llm_cfg"].enabled,
        "provider": _state["llm_client"].provider if _state["llm_client"] else None,
        "base_url": _state["llm_cfg"].base_url,
        "model": _state["llm_cfg"].model,
        "note": "配置: 系统配置页 / LLM_BASE_URL 等环境变量，OpenAI 兼容即可",
    }


# ---------------- 系统配置（LLM / 券商 / 数据源） ----------------

def _fetch_backtest_data(ds, n_days: int = 300) -> dict:
    """从当前数据源拉取真实历史K线（universe 子集）用于回测。"""
    data: dict = {}
    instruments = all_instruments()[:8]
    for inst in instruments:
        try:
            bars = ds.klines(inst, freq="1d")
            if len(bars) > n_days:
                bars = bars[-n_days:]
            if bars:
                data[inst] = bars
        except DataSourceError:
            continue
    return data


def _compute_technicals(ds, universe: list[str]) -> dict[str, TechnicalSignal]:
    """用真实行情计算 MACD/KDJ 金叉与量比（技术面因子）。"""
    techs: dict[str, TechnicalSignal] = {}
    for inst in universe:
        try:
            bars = ds.klines(inst, freq="1d")
            if len(bars) < 40:
                continue
            closes = [b["close"] for b in bars]
            highs = [b["high"] for b in bars]
            lows = [b["low"] for b in bars]
            vols = [b["volume"] for b in bars]
            macd_line, sig, _ = macd(closes)
            k, d, _ = kdj(highs, lows, closes)
            vol_ratio = (vols[-1] / (sum(vols[-21:-1]) / 20)) if len(vols) > 21 and sum(vols[-21:-1]) > 0 else 1.0
            techs[inst] = TechnicalSignal(
                instrument=inst,
                macd_golden=golden_cross(macd_line, sig),
                kdj_golden=golden_cross(k, d),
                volume_ratio=round(vol_ratio, 2),
            )
        except DataSourceError:
            continue
    return techs


@app.get("/api/settings")
def get_settings():
    """配置页读取：当前生效配置 + 可配置项 + 就绪状态。"""
    ds = _state["datasource"]
    llm_c = _state["llm_cfg"]
    broker_ready = False
    broker_error = ""
    try:
        create_broker(BrokerConfig(provider=_cfg.broker.provider, params=_cfg.broker.params)).connect()
        broker_ready = True
    except Exception as e:  # BrokerError 等
        broker_error = str(e)
    return {
        "llm": {
            "base_url": llm_c.base_url, "model": llm_c.model,
            "enabled": llm_c.enabled, "api_key_set": bool(llm_c.api_key),
            "provider": _state["llm_client"].provider if _state["llm_client"] else None,
        },
        "broker": {
            "provider": _cfg.broker.provider, "params": _cfg.broker.params,
            "supported": broker_providers(), "ready": broker_ready, "error": broker_error,
        },
        "datasource": {
            "provider": _cfg.datasource.provider, "params": _cfg.datasource.params,
            "supported": ds_providers() + ["akshare", "wind", "ifind", "qmt"],
            "mode": "真实数据" if ds.name != "sim" else "模拟数据(合成行情)",
        },
        "source": "runtime_settings(db)" if store.load_settings() else "config/system.json",
    }


@app.put("/api/settings/llm")
def put_llm(body: dict):
    """保存 LLM 配置并热重建（OpenAI 兼容，任意 provider）。"""
    from config import LLMConfig
    base_url = str(body.get("base_url", "") or _state["llm_cfg"].base_url).rstrip("/")
    model = str(body.get("model", "") or _state["llm_cfg"].model)
    api_key = str(body.get("api_key", "")).strip()
    timeout = float(body.get("timeout", _state["llm_cfg"].timeout))
    if not base_url:
        raise HTTPException(400, "base_url 不能为空")
    cfg_llm = LLMConfig(base_url=base_url, api_key=api_key, model=model,
                        timeout=timeout, enabled=bool(api_key))
    store.save_setting("llm", {"base_url": base_url, "model": model,
                               "api_key": api_key, "timeout": timeout})
    _rebuild_llm(cfg_llm)
    return {"saved": True, "enabled": cfg_llm.enabled, "model": model, "base_url": base_url}


@app.put("/api/settings/broker")
def put_broker(body: dict):
    """保存券商配置到 db；gateway 将热重载（经 /reload 或下次启动）。

    敏感字段（password/secret_key/api_key）自动写入 AES-256-GCM 密文库
    （生产清单①），config 中仅留占位符，永不回显明文。
    """
    provider = str(body.get("provider", "")).strip()
    if provider not in broker_providers():
        raise HTTPException(400, f"不支持的券商 provider: {provider!r}，可选 {broker_providers()}")
    params = {k: v for k, v in body.get("params", {}).items() if v not in ("", None)}
    SECRET_FIELDS = ("password", "secret_key", "api_key")
    try:
        from brokers.credentials import SECRET_PLACEHOLDER, store_secret
        for f in SECRET_FIELDS:
            if f in params and params[f]:
                store_secret(provider, f, str(params[f]))
                params[f] = SECRET_PLACEHOLDER  # 不落盘明文
    except Exception as e:
        raise HTTPException(500, f"凭据加密存储失败: {e}")
    payload = {"provider": provider, **params}
    store.save_setting("broker", payload)
    _cfg.broker = BrokerConfig(provider=provider, params=params)
    # 尝试即时校验（凭据缺失不阻止保存，仅提示）
    ready, error = False, ""
    try:
        create_broker(_cfg.broker).connect()
        ready = True
    except Exception as e:
        error = str(e)
    return {"saved": True, "ready": ready, "error": error, "provider": provider}


@app.get("/api/secrets/mask")
def secrets_mask():
    """凭据密文库脱敏视图（哪些服务/字段已加密存储，不回显明文）。"""
    try:
        from secrets_store import get_secrets_store
        return {"secrets": get_secrets_store().mask()}
    except Exception as e:
        raise HTTPException(500, f"密文库不可用: {e}")


@app.put("/api/settings/datasource")
def put_datasource(body: dict):
    """保存数据源配置并热重建（真实数据源需 token）。"""
    provider = str(body.get("provider", "")).strip()
    supported = ds_providers() + ["akshare", "wind", "ifind", "qmt"]
    if provider not in supported:
        raise HTTPException(400, f"不支持的数据源 provider: {provider!r}，可选 {supported}")
    params = {k: v for k, v in body.get("params", {}).items() if v not in ("", None)}
    payload = {"provider": provider, **params}
    store.save_setting("datasource", payload)
    _cfg.datasource = DataSourceConfig(provider=provider, params=params)
    _rebuild_datasource()
    return {"saved": True, "provider": provider, "mode": "真实数据" if provider != "sim" else "模拟数据"}


@app.post("/api/settings/test/llm")
def test_llm(body: dict):
    """连通性测试：向目标 LLM 服务发一条最小请求。"""
    from config import LLMConfig
    from llm_client import LLMError
    base_url = str(body.get("base_url", "")).rstrip("/")
    model = str(body.get("model", ""))
    api_key = str(body.get("api_key", "")).strip()
    if not base_url or not api_key:
        raise HTTPException(400, "base_url 与 api_key 必填（测试用）")
    client = LLMClient(base_url, api_key, model or "gpt-4o-mini", timeout=10.0)
    try:
        obj = client.chat_json("你是连通性测试助手，只回复JSON。", "回复 {\"ok\": true}")
        return {"ok": True, "provider": client.provider, "response": obj}
    except LLMError as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/datasource/preview")
def datasource_preview(instrument: str = "600519.SH", days: int = 60):
    """用当前数据源拉真实K线（验证 token / 展示数据质量）。"""
    ds = _state["datasource"]
    try:
        bars = ds.klines(instrument, freq="1d")
    except DataSourceError as e:
        raise HTTPException(502, f"{ds.name} 拉取失败: {e}")
    if not bars:
        raise HTTPException(404, f"{ds.name} 无 {instrument} 数据")
    bars = bars[-days:]
    return {
        "provider": ds.name, "mode": "真实数据" if ds.name != "sim" else "模拟数据",
        "instrument": instrument, "bars": bars,
        "summary": {
            "latest_close": bars[-1]["close"], "days": len(bars),
            "range": f"{min(b['low'] for b in bars):.2f} ~ {max(b['high'] for b in bars):.2f}",
        },
    }


# ---------------- 策略工厂 & 查询 ----------------

@app.post("/api/strategies/guru")
def guru_parse(body: dict):
    """大佬策略解析: 文本 -> 规则 -> 代码 -> 沙箱回测 -> 门禁 -> 入库.

    数据来源: 配置了真实数据源(tushare等)用真实历史K线回测;
    否则使用合成行情并明确标注 data_mode=sim。
    """
    text = body.get("text", "")
    if not text.strip():
        raise HTTPException(400, "text 不能为空")
    ds = _state["datasource"]
    data = body.get("data")
    data_mode = f"{ds.name}(真实数据)"
    if not data:
        data = _fetch_backtest_data(ds)
        if not data:
            # 真实数据源拉取失败/未配置 -> 明确回退合成行情并标注
            data = generate_universe(SECTOR_MAP, n_days=300)
            data_mode = "sim(合成行情，请先在系统配置页配置真实数据源)"
    result = _state["factory"].create_from_text(text, data, name=body.get("name"),
                                                source_type=body.get("source_type", "语录"))
    result["data_mode"] = data_mode
    return result


@app.get("/api/strategies")
def list_strategies():
    out = []
    for s in store.list_strategies():
        bt = store.latest_backtest(s["id"])
        out.append({**s, "latest_metrics": bt["metrics"] if bt else None})
    return {"strategies": out}


@app.get("/api/strategies/top")
def top_strategy(metric: str = "sharpe", months: int = 3):
    """自然语言查询「最近三个月夏普比率最高的策略」的落地点."""
    top = store.top_strategy(metric, months)
    if not top:
        raise HTTPException(404, "无符合条件的策略")
    return {**top, "current_positions": store.get_positions()}


@app.get("/api/strategies/{sid}")
def strategy_detail(sid: int):
    s = store.get_strategy(sid)
    if not s:
        raise HTTPException(404, "策略不存在")
    bt = store.latest_backtest(sid)
    return {"strategy": s, "backtest": bt}


# ---------------- 策略门禁（生产清单⑤: 沙箱回测->人工review->模拟盘>=5日->实盘） ----------------

@app.post("/api/strategies/{sid}/review")
def gate_review(sid: int, body: dict):
    """人工 code review: 批准 -> 进入模拟盘(paper)；驳回 -> rejected。"""
    approved = bool(body.get("approved", False))
    try:
        info = _state["gate"].review(
            sid, approved, reviewer=body.get("reviewer", "manual"),
            note=body.get("note", ""))
    except KeyError:
        raise HTTPException(404, "策略不存在")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return info


@app.post("/api/strategies/{sid}/promote")
def gate_promote(sid: int, body: dict):
    """模拟盘观察 >=5 日后提升为实盘(live)。force 仅供双人复核兜底。"""
    try:
        info = _state["gate"].promote(
            sid, force=bool(body.get("force", False)),
            reviewer=body.get("reviewer", "manual"), note=body.get("note", ""))
    except KeyError:
        raise HTTPException(404, "策略不存在")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return info


@app.get("/api/strategies/{sid}/gate")
def gate_status(sid: int):
    try:
        return _state["gate"].gate_info(sid)
    except KeyError:
        raise HTTPException(404, "策略不存在")


# ---------------- 政策 NLP ----------------

@app.post("/api/policies")
def analyze_policy(body: dict):
    text = body.get("text", "")
    if not text.strip():
        raise HTTPException(400, "text 不能为空")
    rag_snippets = _state["rag"].snippets(text, limit=3)
    if _state["llm_client"] is not None:
        # RAG 注入 LLM 通道（生产清单④: LLM+RAG 提升政策情绪准确率）
        llm_analyzer = LLMPolicyAnalyzer(_state["llm_client"], rag_snippets=rag_snippets)
        p = CrossCheckedPolicyAnalyzer(_rules, llm_analyzer).analyze(
            text, source=body.get("source", "manual"))
    else:
        p = _state["policy_analyzer"].analyze(text, source=body.get("source", "manual"))
    store.save_policy_event(p)
    return {
        "policy_id": p.policy_id, "sentiment_score": p.sentiment_score,
        "direction": p.direction, "confidence": p.confidence,
        "sectors": p.sectors, "keywords": p.keywords,
        "needs_review": p.needs_review,
        "rag_snippets": rag_snippets,  # 相似历史政策（可审计）
    }


@app.get("/api/policies")
def list_policies(limit: int = 20):
    return {"policies": store.list_policy_events(limit)}


@app.get("/api/policies/search")
def search_policies(q: str, limit: int = 5):
    """政策相似检索（生产清单②④ RAG 底库）。

    MongoDB 配置(QUANTAGENT_MONGO_URI)时走 $text 全文检索；
    否则回退 SQLite LIKE（离线可测，生产请配置 Mongo/向量索引）。
    """
    if not q.strip():
        raise HTTPException(400, "q 不能为空")
    if _policy_store is not None:
        try:
            return {"engine": "mongodb", "results": _policy_store.search(q, limit)}
        except Exception as e:
            raise HTTPException(502, f"Mongo 检索失败: {e}")
    rows = [r for r in store.list_policy_events(200) if q in r["text"]][:limit]
    return {"engine": "sqlite-like", "results": rows}


# ---------------- 政策 NLP 评测（生产清单④: >85% 准确率门禁） ----------------

@app.get("/api/policy/eval/status")
def policy_eval_status():
    """在标注评测集上跑规则基线（+LLM 若配置），报告准确率与门禁结论。

    规则基线通常不达标（这正是设计意图：强制接 LLM+RAG 并扩充标注集）。
    """
    try:
        return run_eval_report(_rules)
    except Exception as e:
        raise HTTPException(500, f"评测失败: {e}")


# ---------------- 趋势推荐 ----------------

@app.post("/api/recommendations")
def recommend(body: dict):
    """policy(0.4) + funds(0.35) + technical(0.25) -> Top5 金股池 + CoT.

    技术面自动用当前数据源的真实行情计算（sim 则为合成并标注）。
    """
    universe = body.get("universe") or all_instruments()
    policies = [_state["policy_analyzer"].analyze(p["text"], source=p.get("source", "manual"))
                for p in body.get("policies", [])]
    if not policies:  # 兜底: 使用已入库政策
        for ev in store.list_policy_events(50):
            policies.append(_state["policy_analyzer"].analyze(
                ev["text"], source=ev["source"],
                published_at=datetime.fromisoformat(ev["published_at"])))
    flows = {k: FundFlow(**v) for k, v in body.get("flows", {}).items()}
    techs = {k: TechnicalSignal(**v) for k, v in body.get("techs", {}).items()}

    ds = _state["datasource"]
    data_mode = f"{ds.name}(真实行情)"
    if not techs:
        techs = _compute_technicals(ds, universe)
        if ds.name == "sim":
            data_mode = "sim(合成行情，请先在系统配置页配置真实数据源)"
    if not flows:
        data_mode += "；资金面未配置(可选) "

    now = datetime.now()
    top = recommender.recommend(universe, policies, flows, techs, now,
                                top_k=body.get("top_k", 5))
    return {"date": now.isoformat(), "data_mode": data_mode,
            "top": [r.__dict__ for r in top]}


# ---------------- 自动打新 ----------------

@app.post("/api/ipo/quota")
def ipo_quota(body: dict):
    issues = [NewIssue(**i) for i in body.get("issues", [])]
    return {"quotas": ipo_engine.quota_snapshot(
        body.get("avg_mv_sh", 0.0), body.get("avg_mv_sz", 0.0), issues)}


@app.post("/api/ipo/subscribe")
def ipo_subscribe(body: dict):
    issues = [NewIssue(**i) for i in body.get("issues", [])]
    subs = ipo_engine.subscribe(
        body["date"], issues, body.get("avg_mv_sh", 0.0), body.get("avg_mv_sz", 0.0),
        mode=body.get("mode", "remind"), available_cash=body.get("available_cash", 0.0))
    return {"subscriptions": [s.__dict__ for s in subs]}


@app.post("/api/ipo/payment")
def ipo_payment(body: dict):
    return {"alerts": ipo_engine.check_payment(body["date"], body.get("available_cash", 0.0))}


@app.get("/api/ipo/subscriptions")
def ipo_subscriptions():
    return {"subscriptions": store.list_subscriptions()}


# ---------------- 告警 & 风控 ----------------

@app.post("/api/alerts/test")
def alert_test(body: dict):
    title = body.get("title", "测试告警")
    markdown = body.get("markdown", "")
    results = alerts.send(title, markdown)
    return {"sent": any(results), "results": results}


@app.post("/api/alerts/kline")
def alert_kline(body: dict):
    """带 K 线图卡片的消息（ASCII 形态，生产换图表服务）. """
    closes = body.get("closes", [])
    card = kline_card(body.get("instrument", "?"), body.get("name", "?"),
                      closes, body.get("title", "股价异动预警"),
                      extra=body.get("extra", ""))
    results = alerts.send(body.get("title", "股价异动预警"), card)
    return {"sent": any(results), "card": card}


@app.get("/api/risk/status")
def risk_status():
    return {
        "thresholds": {
            "circuit_break_loss_pct": -3.0,
            "strategy_freeze_pct": -1.5,
            "max_position_pct": 10.0,
            "max_sector_pct": 30.0,
            "cancel_rate_red_line_pct": 5.0,
        },
        "recent_events": store.list_risk_events(20),
        "note": "实时风控由 Go 数据面 quantengine 执行；此处为管控面视图",
    }


# =====================================================================
# Web 控制台: 静态托管 + 引擎/网关代理（浏览器同源访问，无需 CORS）
# =====================================================================
import os as _os
from pathlib import Path

import httpx as _httpx
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

ENGINE_URL = _os.environ.get("ENGINE_URL", "http://127.0.0.1:8080").rstrip("/")
GATEWAY_URL = _os.environ.get("GATEWAY_URL", "http://127.0.0.1:9000").rstrip("/")
_engine_http = _httpx.Client(timeout=5.0)
_gateway_http = _httpx.Client(timeout=5.0)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/engine/status")
def engine_status():
    """引擎健康（含冻结状态与净资产）。"""
    try:
        r = _engine_http.get(f"{ENGINE_URL}/health")
        r.raise_for_status()
        return {"reachable": True, **r.json()}
    except Exception as e:
        return {"reachable": False, "error": str(e)}


@app.get("/api/engine/orders")
def engine_orders():
    try:
        r = _engine_http.get(f"{ENGINE_URL}/orders")
        r.raise_for_status()
        return r.json()
    except Exception as e:
        raise HTTPException(502, f"引擎不可达: {e}")


@app.post("/api/engine/signal")
def engine_signal(body: dict):
    try:
        r = _engine_http.post(f"{ENGINE_URL}/signal", json=body, timeout=5)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        raise HTTPException(502, f"引擎不可达: {e}")


@app.post("/api/engine/tick")
def engine_tick(body: dict):
    try:
        r = _engine_http.post(f"{ENGINE_URL}/tick", json=body, timeout=5)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        raise HTTPException(502, f"引擎不可达: {e}")


@app.post("/api/engine/cancel")
def engine_cancel(body: dict):
    try:
        r = _engine_http.post(f"{ENGINE_URL}/cancel", json=body, timeout=5)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        raise HTTPException(502, f"引擎不可达: {e}")


@app.get("/api/gateway/status")
def gateway_status():
    try:
        r = _gateway_http.get(f"{GATEWAY_URL}/health")
        r.raise_for_status()
        return r.json()
    except Exception as e:
        raise HTTPException(502, f"网关不可达: {e}")


app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.post("/api/gateway/reload")
def gateway_reload():
    """通知券商网关从配置库热重载适配器。"""
    try:
        r = _gateway_http.post(f"{GATEWAY_URL}/reload", timeout=10)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        raise HTTPException(502, f"网关重载失败: {e}")
