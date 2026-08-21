"""券商/数据源/LLM 凭据加密存储（生产迁移清单①: 密钥 AES-256 加密存储）。

- 主密钥: QUANTAGENT_SECRETS_KEY（hex，64 字符 = 32B）优先；未设置时自动
  生成并持久化到 <QUANTAGENT_SECRETS_DIR|~/.quantagent>/secrets.key（0600）。
- 凭据文件: secrets.json —— {service: {field: ciphertext_b64}}，
  每条密文 = base64( nonce(12B) || AES-256-GCM tag || ciphertext )。
- 篡改/错钥解密抛 cryptography 的 InvalidTag（可被调用方捕获为凭据失效）。
- 只落盘密文；mask() 提供脱敏视图（仅字段是否有值），永不回显明文。

生产要求（架构文档 §6）为 HSM 托管主密钥；本模块将 HSM 视为"外部主密钥
提供方"，接口预留 get_key() 覆盖点，K8s 下主密钥走 Secret 注入环境变量。
"""

from __future__ import annotations

import base64
import json
import os
import secrets as _secrets
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from db import StorageError

KEY_BYTES = 32          # AES-256
NONCE_BYTES = 12        # GCM 标准 nonce


class SecretError(StorageError):
    """凭据解密/格式错误。"""


def _default_dir() -> Path:
    return Path(os.environ.get("QUANTAGENT_SECRETS_DIR", "~/.quantagent")).expanduser()


class SecretsStore:
    """AES-256-GCM 凭据库：set/get/delete/mask，密文落盘。"""

    def __init__(self, key: bytes | None = None,
                 path: str | Path | None = None,
                 key_path: str | Path | None = None):
        self.path = Path(path) if path else _default_dir() / "secrets.json"
        self.key_path = Path(key_path) if key_path else self.path.parent / "secrets.key"
        self._key = key if key is not None else self._load_or_create_key()
        self._data = self._load()

    # ---------------- 主密钥 ----------------

    def _load_or_create_key(self) -> bytes:
        env_key = os.environ.get("QUANTAGENT_SECRETS_KEY", "")
        if env_key:
            try:
                k = bytes.fromhex(env_key)
            except ValueError as e:
                raise SecretError("QUANTAGENT_SECRETS_KEY 必须是 64 位 hex（32 字节）") from e
            if len(k) != KEY_BYTES:
                raise SecretError("QUANTAGENT_SECRETS_KEY 长度错误：需 32 字节")
            return k
        if self.key_path.exists():
            k = self.key_path.read_bytes()
            if len(k) != KEY_BYTES:
                raise SecretError(f"主密钥文件 {self.key_path} 长度错误（需 32 字节）")
            return k
        k = AESGCM.generate_key(bit_length=256)
        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        self.key_path.write_bytes(k)
        os.chmod(self.key_path, 0o600)
        return k

    # ---------------- 密文落盘 ----------------

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text())
        except json.JSONDecodeError as e:
            raise SecretError(f"凭据文件损坏: {self.path}") from e

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    # ---------------- 接口 ----------------

    def set(self, service: str, field: str, value: str) -> None:
        """加密并持久化一条凭据。"""
        aesgcm = AESGCM(self._key)
        nonce = _secrets.token_bytes(NONCE_BYTES)
        ct = aesgcm.encrypt(nonce, value.encode("utf-8"), None)
        self._data.setdefault(service, {})[field] = base64.b64encode(nonce + ct).decode("ascii")
        self._save()

    def get(self, service: str, field: str) -> str | None:
        """解密读取；不存在返回 None，篡改/错钥抛 SecretError。"""
        blob = self._data.get(service, {}).get(field)
        if not blob:
            return None
        try:
            raw = base64.b64decode(blob)
        except ValueError as e:
            raise SecretError(f"{service}.{field} 密文格式非法") from e
        nonce, ct = raw[:NONCE_BYTES], raw[NONCE_BYTES:]
        aesgcm = AESGCM(self._key)
        try:
            return aesgcm.decrypt(nonce, ct, None).decode("utf-8")
        except Exception as e:  # InvalidTag / ValueError
            raise SecretError(f"{service}.{field} 解密失败（密文被篡改或主密钥不符）") from e

    def delete(self, service: str, field: str | None = None) -> None:
        if service not in self._data:
            return
        if field is None:
            del self._data[service]
        else:
            self._data[service].pop(field, None)
            if not self._data[service]:
                del self._data[service]
        self._save()

    def mask(self) -> dict:
        """脱敏视图: {service: {field: has_value}}，永不回显明文。"""
        return {svc: {f: bool(v) for f, v in fields.items()}
                for svc, fields in self._data.items()}

    def has(self, service: str, field: str) -> bool:
        return bool(self._data.get(service, {}).get(field))


def get_secrets_store() -> SecretsStore:
    """进程级单例（api/gateway 复用同一密钥与文件）。

    按 (QUANTAGENT_SECRETS_DIR, QUANTAGENT_SECRETS_KEY) 缓存：
    环境变化（如测试注入临时目录）自动重建，不串数据。
    """
    global _SECRETS, _SECRETS_ENV
    env_key = (os.environ.get("QUANTAGENT_SECRETS_DIR", ""),
               os.environ.get("QUANTAGENT_SECRETS_KEY", ""))
    if _SECRETS is None or _SECRETS_ENV != env_key:
        _SECRETS = SecretsStore()
        _SECRETS_ENV = env_key
    return _SECRETS


_SECRETS: SecretsStore | None = None
_SECRETS_ENV: tuple[str, str] | None = None
