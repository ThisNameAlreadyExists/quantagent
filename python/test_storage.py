"""生产存储适配层测试（生产迁移清单②: SQLite→PostgreSQL/MongoDB/InfluxDB）。

- dialect 层: pg SQL 生成（ON CONFLICT / ->> / BIGSERIAL / %s）不依赖真实 PG
- PostgresStore: 非法 DSN / 驱动缺失 -> StorageError
- MongoPolicyStore / InfluxTimeSeries: mock 驱动验证序列化与查询构建
- create_store / create_policy_store / create_ts_store: 环境变量选择
"""

import sys
import unittest
from types import ModuleType
from unittest import mock

import db
from db import PostgresStore, StorageError, Store, _json_extract_sql, _upsert_sql
from policy import RuleBasedPolicyAnalyzer
from storage import InfluxTimeSeries, MongoPolicyStore, create_policy_store, create_ts_store


class FakeCursor:
    def __init__(self, rows=None):
        self._rows = rows or []
        self.description = [("id",)] if rows else None
        self._i = 0

    def execute(self, sql, params=None):
        self.last_sql, self.params = sql, params
        return self

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class TestDialect(unittest.TestCase):

    def test_pg_upsert_uses_on_conflict(self):
        sql = _upsert_sql("postgres", "positions",
                          ["instrument", "quantity"], "instrument")
        self.assertIn("ON CONFLICT(instrument) DO UPDATE SET quantity=EXCLUDED.quantity", sql)
        self.assertNotIn("INSERT OR REPLACE", sql)
        sql_sqlite = _upsert_sql("sqlite", "positions",
                                 ["instrument", "quantity"], "instrument")
        self.assertIn("INSERT OR REPLACE INTO positions", sql_sqlite)

    def test_pg_json_extract_uses_arrow(self):
        self.assertEqual(_json_extract_sql("postgres", "b.metrics", "sharpe"),
                         "b.metrics->>'sharpe'")
        self.assertEqual(_json_extract_sql("sqlite", "b.metrics", "sharpe"),
                         "json_extract(b.metrics, '$.sharpe')")

    def test_pg_ddl_and_placeholders(self):
        self.assertEqual(db._dialect_id_type("postgres"), "BIGSERIAL PRIMARY KEY")
        self.assertEqual(db._dialect_json_type("postgres"), "JSONB")
        self.assertEqual(db._ph("postgres"), "%s")
        self.assertEqual(db._ph("sqlite"), "?")
        self.assertIn("BIGSERIAL", db.SCHEMA.format(
            id_type=db._dialect_id_type("postgres"),
            json_type=db._dialect_json_type("postgres")))
        self.assertIn("AUTOINCREMENT", db.SCHEMA.format(
            id_type=db._dialect_id_type("sqlite"),
            json_type=db._dialect_json_type("sqlite")))


class TestPostgresStore(unittest.TestCase):

    def test_invalid_dsn_rejected(self):
        with self.assertRaises(StorageError):
            PostgresStore("mysql://root@localhost/x")

    def test_missing_driver_clear_error(self):
        with mock.patch.dict(sys.modules, {"psycopg2": None}):
            with mock.patch("builtins.__import__", side_effect=ImportError("no psycopg2")):
                with self.assertRaises(StorageError) as ctx:
                    PostgresStore("postgres://u:p@localhost:5432/q")
        self.assertIn("psycopg2", str(ctx.exception))

    def test_create_store_env_selection(self):
        env = {"QUANTAGENT_DB_DSN": "postgres://u:p@h:5432/q"}
        with mock.patch("db.PostgresStore", side_effect=StorageError("pg down")):
            with self.assertRaises(StorageError):
                db.create_store(env)
        with mock.patch("db.PostgresStore", side_effect=StorageError("pg down")):
            with self.assertRaises(StorageError):
                db.create_store({"QUANTAGENT_DB_DSN": "postgresql://u:p@h:5432/q"})
        env2 = {"QUANTAGENT_DB": "/tmp/x.db"}
        with mock.patch("db.Store") as m:
            db.create_store(env2)
            m.assert_called_once_with("/tmp/x.db")


class FakePymongo:
    class MongoClient:
        def __init__(self, *a, **k):
            self.calls = []

        def __getitem__(self, name):
            return FakeDb()


class FakeDb:
    def __getitem__(self, name):
        return FakeCollection()


class FakeCollection:
    def __init__(self):
        self.created = []
        self.saved = []
        self.find_result = []

    def create_index(self, spec):
        self.created.append(spec)

    def replace_one(self, filt, doc, upsert=False):
        self.saved.append((filt, doc))

    def find(self, *a, **k):
        self.find_calls = (a, k)
        return self

    def sort(self, *a, **k):
        self.sort_calls = a
        return self

    def limit(self, n):
        return iter(self.find_result)

    def __iter__(self):
        return iter(self.find_result)


class TestMongoPolicyStore(unittest.TestCase):

    def _store(self):
        fake_mod = ModuleType("pymongo")
        fake_mod.MongoClient = FakePymongo.MongoClient
        with mock.patch.dict(sys.modules, {"pymongo": fake_mod}):
            return MongoPolicyStore("mongodb://localhost:27017"), fake_mod

    def test_invalid_uri(self):
        with self.assertRaises(StorageError):
            MongoPolicyStore("http://nope")

    def test_save_serializes_policy(self):
        store, _ = self._store()
        coll = store.coll
        analyzer = RuleBasedPolicyAnalyzer()
        p = analyzer.analyze("国务院支持半导体产业发展，加大集成电路补贴力度",
                             source="test", published_at=None)
        store.save_policy_event(p)
        filt, doc = coll.saved[0]
        self.assertEqual(filt, {"policy_id": p.policy_id})
        self.assertEqual(doc["sentiment_score"], p.sentiment_score)
        self.assertEqual(doc["direction"], p.direction)
        self.assertIsInstance(doc["sectors"], list)
        self.assertIn("text", doc)

    def test_search_builds_text_query(self):
        store, _ = self._store()
        store.coll.find_result = [{"policy_id": "POL1", "text": "半导体补贴"}]
        docs = store.search("半导体 补贴 政策")
        self.assertEqual(docs[0]["policy_id"], "POL1")
        self.assertEqual(store.coll.find_calls[0][0]["$text"]["$search"], "半导体 补贴 政策")

    def test_create_policy_store_env(self):
        self.assertIsNone(create_policy_store({}))
        fake_mod = ModuleType("pymongo")
        fake_mod.MongoClient = FakePymongo.MongoClient
        with mock.patch.dict(sys.modules, {"pymongo": fake_mod}):
            s = create_policy_store({"QUANTAGENT_MONGO_URI": "mongodb://h:27017"})
            self.assertIsInstance(s, MongoPolicyStore)


class FakeInflux:
    class Point:
        def __init__(self, measurement):
            self.measurement = measurement
            self.tags, self._fields, self._t = {}, {}, None

        def tag(self, k, v):
            self.tags[k] = v
            return self

        def time(self, ts, write_precision=None):
            self._t = ts
            return self

        def fields(self, f):
            self._fields = f
            return self

    class WritePrecision:
        S = "s"

    class InfluxDBClient:
        def __init__(self, *a, **k):
            self.saved = []

        def write_api(self):
            class WA:
                def __init__(self, outer):
                    self.outer = outer

                def write(self, bucket, org, record):
                    self.outer.saved.extend(record)
            return WA(self)

        def query_api(self):
            return self


class TestInfluxTimeSeries(unittest.TestCase):

    def _store(self):
        fake_mod = ModuleType("influxdb_client")
        fake_mod.InfluxDBClient = FakeInflux.InfluxDBClient
        fake_mod.Point = FakeInflux.Point
        fake_mod.WritePrecision = FakeInflux.WritePrecision
        with mock.patch.dict(sys.modules, {"influxdb_client": fake_mod}):
            return InfluxTimeSeries("http://localhost:8086", "t", "org", "bucket")

    def test_write_klines_builds_points(self):
        store = self._store()
        n = store.write_klines("600519.SH", [
            {"ts": "2025-01-01T00:00:00", "open": 10, "high": 11, "low": 9,
             "close": 10.5, "volume": 1000},
            {"ts": "2025-01-02T00:00:00", "open": 10.5, "high": 12, "low": 10,
             "close": 11, "volume": 2000},
        ])
        self.assertEqual(n, 2)
        pts = store.client.saved
        self.assertEqual(pts[0].measurement, "klines")
        self.assertEqual(pts[0].tags, {"instrument": "600519.SH"})
        self.assertEqual(pts[0]._fields["close"], 10.5)
        self.assertEqual(pts[1]._fields["volume"], 2000.0)

    def test_create_ts_store_env(self):
        self.assertIsNone(create_ts_store({}))
        fake_mod = ModuleType("influxdb_client")
        fake_mod.InfluxDBClient = FakeInflux.InfluxDBClient
        fake_mod.Point = FakeInflux.Point
        fake_mod.WritePrecision = FakeInflux.WritePrecision
        with mock.patch.dict(sys.modules, {"influxdb_client": fake_mod}):
            s = create_ts_store({"QUANTAGENT_INFLUX_URL": "http://h:8086"})
            self.assertIsInstance(s, InfluxTimeSeries)


class TestRelationalStoreSqlite(unittest.TestCase):

    def test_store_interface_intact(self):
        s = Store()
        sid = s.save_strategy("x", "src", "code")
        self.assertEqual(s.get_strategy(sid)["gate_stage"], "draft")
        s.set_position("600519.SH", "s1", 100, 10.5)
        self.assertEqual(len(s.get_positions()), 1)
        s.save_setting("llm", {"model": "deepseek-chat"})
        self.assertEqual(s.load_settings()["llm"]["model"], "deepseek-chat")
        s.close()


if __name__ == "__main__":
    unittest.main()
