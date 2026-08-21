"""凭据加密库测试（生产迁移清单①: 密钥 AES-256-GCM 加密存储）。

- AES-256-GCM 加解密往返、篡改检测、脱敏视图、环境主密钥、删除
- credentials.resolve 三级回退: params > 密文库 > 环境变量；占位符强制走密文库
"""

import os
import tempfile
import unittest
from unittest import mock

from brokers.credentials import SECRET_PLACEHOLDER, resolve, store_secret
from db import StorageError
from secrets_store import SecretError, SecretsStore, get_secrets_store


def _store_dir() -> str:
    d = tempfile.mkdtemp(prefix="qa_secrets_")
    return d


class TestSecretsStore(unittest.TestCase):

    def test_roundtrip_and_persistence(self):
        d = _store_dir()
        s = SecretsStore(path=f"{d}/secrets.json", key_path=f"{d}/secrets.key")
        s.set("qmt", "account_id", "A88888")
        s.set("qmt", "password", "top-secret")
        self.assertEqual(s.get("qmt", "account_id"), "A88888")
        self.assertEqual(s.get("qmt", "password"), "top-secret")
        self.assertIsNone(s.get("qmt", "missing"))

        # 落盘密文，明文不可见
        raw = open(f"{d}/secrets.json").read()
        self.assertNotIn("A88888", raw)
        self.assertNotIn("top-secret", raw)

        # 重新打开（同 key）可解密
        s2 = SecretsStore(path=f"{d}/secrets.json", key_path=f"{d}/secrets.key")
        self.assertEqual(s2.get("qmt", "account_id"), "A88888")

    def test_tamper_detection(self):
        d = _store_dir()
        s = SecretsStore(path=f"{d}/secrets.json", key_path=f"{d}/secrets.key")
        s.set("xtp", "secret_key", "abc")
        # 篡改密文任意字节 -> 解密必须失败
        import json as _json
        p = f"{d}/secrets.json"
        data = _json.loads(open(p).read())
        blob = data["xtp"]["secret_key"]
        data["xtp"]["secret_key"] = ("A" if blob[0] != "A" else "B") + blob[1:]
        open(p, "w").write(_json.dumps(data))
        s2 = SecretsStore(path=p, key_path=f"{d}/secrets.key")
        with self.assertRaises(SecretError):
            s2.get("xtp", "secret_key")

    def test_wrong_key_rejected(self):
        d = _store_dir()
        s = SecretsStore(path=f"{d}/secrets.json", key_path=f"{d}/secrets.key")
        s.set("qmt", "password", "p1")
        other = SecretsStore(key=b"\x00" * 32, path=f"{d}/secrets.json",
                             key_path=f"{d}/secrets2.key")
        with self.assertRaises(SecretError):
            other.get("qmt", "password")

    def test_env_key_and_invalid_env_key(self):
        d = _store_dir()
        with mock.patch.dict(os.environ, {"QUANTAGENT_SECRETS_KEY": "ab" * 32}):
            s = SecretsStore(path=f"{d}/s.json", key_path=f"{d}/k.key")
            s.set("s", "f", "v")
            self.assertEqual(s.get("s", "f"), "v")
        with mock.patch.dict(os.environ, {"QUANTAGENT_SECRETS_KEY": "not-hex!!"}):
            with self.assertRaises(SecretError):
                SecretsStore(path=f"{d}/s2.json", key_path=f"{d}/k2.key")

    def test_mask_and_delete(self):
        d = _store_dir()
        s = SecretsStore(path=f"{d}/secrets.json", key_path=f"{d}/secrets.key")
        s.set("qmt", "account_id", "A1")
        s.set("qmt", "password", "p")
        mask = s.mask()
        self.assertEqual(mask, {"qmt": {"account_id": True, "password": True}})
        self.assertNotIn("A1", str(mask))
        s.delete("qmt", "account_id")
        self.assertEqual(s.mask(), {"qmt": {"password": True}})
        s.delete("qmt")
        self.assertEqual(s.mask(), {})

    def test_key_file_permissions(self):
        d = _store_dir()
        s = SecretsStore(path=f"{d}/secrets.json", key_path=f"{d}/secrets.key")
        self.assertEqual(os.stat(f"{d}/secrets.key").st_mode & 0o777, 0o600)


class TestCredentialsResolve(unittest.TestCase):

    def test_params_first(self):
        out = resolve("qmt", {"account_id": "from_params", "path": "/opt/qmt"}, ["account_id", "path"])
        self.assertEqual(out["account_id"], "from_params")
        self.assertEqual(out["path"], "/opt/qmt")

    def test_secrets_store_second(self):
        d = _store_dir()
        store = SecretsStore(path=f"{d}/secrets.json", key_path=f"{d}/secrets.key")
        store.set("qmt", "password", "secret-pw")
        with mock.patch("brokers.credentials.get_secrets_store", return_value=store):
            out = resolve("qmt", {"account_id": "A1"}, ["account_id", "password"])
        self.assertEqual(out["account_id"], "A1")
        self.assertEqual(out["password"], "secret-pw")

    def test_env_var_third(self):
        with mock.patch.dict(os.environ, {"BROKER_QMT_PASSWORD": "env-pw"}):
            with mock.patch("brokers.credentials.get_secrets_store",
                            return_value=SecretsStore(key=b"\x01" * 32)):
                out = resolve("qmt", {}, ["account_id", "password"])
        self.assertEqual(out["account_id"], "")
        self.assertEqual(out["password"], "env-pw")

    def test_placeholder_forces_secrets(self):
        d = _store_dir()
        store = SecretsStore(path=f"{d}/secrets.json", key_path=f"{d}/secrets.key")
        store.set("xtp", "secret_key", "real-key")
        # params 中显式放占位符 -> 不走 params，走密文库
        with mock.patch("brokers.credentials.get_secrets_store", return_value=store):
            out = resolve("xtp", {"secret_key": SECRET_PLACEHOLDER}, ["secret_key"])
        self.assertEqual(out["secret_key"], "real-key")

    def test_store_secret_helper(self):
        d = _store_dir()
        store = SecretsStore(path=f"{d}/secrets.json", key_path=f"{d}/secrets.key")
        with mock.patch("brokers.credentials.get_secrets_store", return_value=store):
            store_secret("ptrade", "password", "pw123")
            self.assertEqual(store.get("ptrade", "password"), "pw123")

    def test_corrupt_secret_propagates_storage_error(self):
        d = _store_dir()
        store = SecretsStore(path=f"{d}/secrets.json", key_path=f"{d}/secrets.key")
        store.set("qmt", "password", "good")
        store._data["qmt"]["password"] = "not-base64!!"  # 损坏密文
        with mock.patch("brokers.credentials.get_secrets_store", return_value=store):
            with self.assertRaises(StorageError):
                resolve("qmt", {}, ["password"])

    def test_singleton_respects_env_dir(self):
        d1, d2 = _store_dir(), _store_dir()
        with mock.patch.dict(os.environ, {"QUANTAGENT_SECRETS_DIR": d1}):
            s1 = get_secrets_store()
        with mock.patch.dict(os.environ, {"QUANTAGENT_SECRETS_DIR": d2}):
            s2 = get_secrets_store()
        self.assertIsNot(s1, s2)
        self.assertNotEqual(s1.path.parent, s2.path.parent)  # 目录不同 -> 不同实例


if __name__ == "__main__":
    unittest.main()
