"""券商凭据解析（生产迁移清单①）：params/密文库/环境变量三级回退。

优先级: 1) 适配器 params（config/system.json 或配置页，适合非敏感项）
        2) SecretsStore 密文库（AES-256-GCM，适合账号/密码/token）
        3) 环境变量 BROKER_<NAME>_<FIELD>（K8s Secret 注入，次选）

适配器只需调用 resolve()，无需关心凭据来源；config 中的密码字段
（如 password）若配置为占位值（"__secret__"）则强制走密文库。
"""

from __future__ import annotations

import os

from db import StorageError
from secrets_store import SecretError, get_secrets_store

SECRET_PLACEHOLDER = "__secret__"


def resolve(name: str, params: dict | None, fields: list[str]) -> dict:
    """返回 {field: value}；解析不到的字段返回空字符串（由适配器报错）。"""
    params = params or {}
    out: dict = {}
    for f in fields:
        v = params.get(f, "")
        if v and v != SECRET_PLACEHOLDER:
            out[f] = v
            continue
        # 密文库
        try:
            sv = get_secrets_store().get(name, f)
        except SecretError as e:
            raise StorageError(f"broker[{name}].{f}: {e}") from e
        if sv is not None:
            out[f] = sv
            continue
        # 环境变量
        env_key = f"BROKER_{name.upper()}_{f.upper()}"
        ev = os.environ.get(env_key, "")
        if ev:
            out[f] = ev
            continue
        out[f] = ""
    return out


def store_secret(name: str, field: str, value: str) -> None:
    """把凭据写入密文库（配置页保存密码时调用）。"""
    get_secrets_store().set(name, field, value)
