"""运行配置：JSON 配置文件 + 环境变量覆盖（密钥走 env）。

优先级：环境变量 > 配置文件 > 内置默认值。
配置文件默认读取 config/system.json（可用 QUANTAGENT_CONFIG 覆盖路径）。
券商/数据源 provider 也可用 BROKER_PROVIDER / DATASOURCE_PROVIDER 环境变量直接指定。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field


@dataclass
class LLMConfig:
    base_url: str
    api_key: str
    model: str
    timeout: float
    enabled: bool


@dataclass
class BrokerConfig:
    provider: str = "sim"
    params: dict = field(default_factory=dict)


@dataclass
class DataSourceConfig:
    provider: str = "sim"
    params: dict = field(default_factory=dict)


@dataclass
class SystemConfig:
    broker: BrokerConfig
    datasource: DataSourceConfig
    llm: LLMConfig
    newsfeeds: list = field(default_factory=list)
    alert_webhook_url: str = ""


def llm_config_from_env() -> LLMConfig:
    """兼容旧入口：仅从环境变量构建 LLM 配置。"""
    key = os.environ.get("LLM_API_KEY", "").strip()
    return LLMConfig(
        base_url=os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
        api_key=key,
        model=os.environ.get("LLM_MODEL", "gpt-4o-mini"),
        timeout=float(os.environ.get("LLM_TIMEOUT", "20")),
        enabled=bool(key),
    )


def _load_json(path: str | None) -> dict:
    if not path:
        return {}
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_config(path: str | None = None) -> SystemConfig:
    """加载系统配置（JSON 基线 + env 覆盖）。

    默认自动加载仓库内 config/system.json（可用 QUANTAGENT_CONFIG 覆盖路径）。
    """
    cfg_path = path or os.environ.get("QUANTAGENT_CONFIG", "")
    if not cfg_path and os.path.exists("config/system.json"):
        cfg_path = "config/system.json"
    data = _load_json(cfg_path)

    # ---------- broker ----------
    b = data.get("broker", {})
    provider = os.environ.get("BROKER_PROVIDER", b.get("provider", "sim"))
    broker = BrokerConfig(
        provider=provider,
        params={k: v for k, v in b.items() if k not in ("provider", "comment")},
    )

    # ---------- datasource ----------
    ds = data.get("datasource", {})
    ds_provider = os.environ.get("DATASOURCE_PROVIDER", ds.get("provider", "sim"))
    datasource = DataSourceConfig(
        provider=ds_provider,
        params={k: v for k, v in ds.items() if k not in ("provider", "comment")},
    )

    # ---------- llm (env 优先) ----------
    lj = data.get("llm", {})
    key = os.environ.get("LLM_API_KEY", lj.get("api_key", "")).strip()
    llm = LLMConfig(
        base_url=os.environ.get("LLM_BASE_URL", lj.get("base_url", "https://api.openai.com/v1")).rstrip("/"),
        api_key=key,
        model=os.environ.get("LLM_MODEL", lj.get("model", "gpt-4o-mini")),
        timeout=float(os.environ.get("LLM_TIMEOUT", lj.get("timeout", 20))),
        enabled=bool(key),
    )

    # ---------- newsfeeds / alerts ----------
    newsfeeds = data.get("newsfeeds", {}).get("rss", [])
    alerts = data.get("alerts", {})
    webhook_env = alerts.get("webhook_url_env", "ALERT_WEBHOOK_URL")
    alert_webhook = os.environ.get(webhook_env, "")

    return SystemConfig(
        broker=broker,
        datasource=datasource,
        llm=llm,
        newsfeeds=newsfeeds,
        alert_webhook_url=alert_webhook,
    )


def apply_overrides(cfg: SystemConfig, overrides: dict) -> SystemConfig:
    """把配置页写入 runtime_settings 的覆盖项合并到配置（db 优先于 json/env）。

    overrides 形如 {"llm": {...}, "broker": {...}, "datasource": {...}}。
    """
    import copy
    out = copy.deepcopy(cfg)

    b = overrides.get("broker")
    if isinstance(b, dict) and b.get("provider"):
        out.broker = BrokerConfig(
            provider=str(b["provider"]),
            params={k: v for k, v in b.items() if k not in ("provider",)},
        )

    ds = overrides.get("datasource")
    if isinstance(ds, dict) and ds.get("provider"):
        out.datasource = DataSourceConfig(
            provider=str(ds["provider"]),
            params={k: v for k, v in ds.items() if k not in ("provider",)},
        )

    l = overrides.get("llm")
    if isinstance(l, dict) and (l.get("base_url") or l.get("model") or l.get("api_key")):
        key = str(l.get("api_key", "") or "").strip()
        out.llm = LLMConfig(
            base_url=str(l.get("base_url") or out.llm.base_url).rstrip("/"),
            api_key=key,
            model=str(l.get("model") or out.llm.model),
            timeout=float(l.get("timeout", out.llm.timeout)),
            enabled=bool(key),
        )
    return out
