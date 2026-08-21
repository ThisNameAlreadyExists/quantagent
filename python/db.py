"""Relational storage adapter for the QuantAgent control plane (生产迁移清单②).

Production architecture: PostgreSQL (relational) / MongoDB (unstructured) /
InfluxDB (time series). This module implements a DB-API2 relational store
with two dialects — SQLite (default, zero-dependency, whole system runs and
is tested offline) and PostgreSQL (production, `QUANTAGENT_DB_DSN`). The
MongoDB / InfluxDB adapters live in `storage.py`.

Schema mirrors the ER design: strategies, backtests, orders, positions,
policy_events, subscriptions, risk_events. `Store` keeps the historical
name/API (SQLite); `RelationalStore` is the dialect-generic base.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta

SCHEMA = """
CREATE TABLE IF NOT EXISTS strategies(
  id {id_type},
  name TEXT NOT NULL,
  source TEXT,
  code TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft',
  gate_stage TEXT NOT NULL DEFAULT 'draft',
  reviewer TEXT,
  review_note TEXT,
  paper_started_at TEXT,
  promoted_at TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS backtests(
  id {id_type},
  strategy_id INTEGER NOT NULL,
  metrics {json_type} NOT NULL,
  equity {json_type} NOT NULL,
  drawdown {json_type} NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders(
  id {id_type}, order_id TEXT, strategy_id TEXT, instrument TEXT, side TEXT,
  quantity INTEGER, price REAL, status TEXT, filled_qty INTEGER,
  reason TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS positions(
  instrument TEXT PRIMARY KEY, strategy_id TEXT, quantity INTEGER,
  avg_cost REAL, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS policy_events(
  id {id_type}, policy_id TEXT UNIQUE, source TEXT,
  text TEXT, sentiment REAL, direction TEXT, confidence REAL,
  sectors {json_type}, published_at TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS subscriptions(
  id {id_type}, issue_code TEXT, issue_name TEXT,
  market TEXT, price REAL, requested_shares INTEGER, status TEXT,
  subscribe_date TEXT, result_date TEXT, missed INTEGER DEFAULT 0, created_at TEXT
);
CREATE TABLE IF NOT EXISTS risk_events(
  id {id_type}, event TEXT, detail TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS runtime_settings(
  key TEXT PRIMARY KEY, value {json_type} NOT NULL, updated_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _json_loads(v):
    """兼容 TEXT(占位) 与 JSONB(psycopg2 返回 dict) 两种存储。"""
    if isinstance(v, str):
        return json.loads(v)
    return v


# ---------------------------------------------------------------- dialect

class StorageError(RuntimeError):
    """存储配置/连接错误（驱动缺失、DSN 非法等）。"""


def _pg_id_type() -> str:
    return "BIGSERIAL PRIMARY KEY"


def _dialect_id_type(dialect: str) -> str:
    return _pg_id_type() if dialect == "postgres" else "INTEGER PRIMARY KEY AUTOINCREMENT"


def _dialect_json_type(dialect: str) -> str:
    return "JSONB" if dialect == "postgres" else "TEXT"


def _ph(dialect: str) -> str:
    return "%s" if dialect == "postgres" else "?"


def _upsert_sql(dialect: str, table: str, cols: list[str],
                conflict_col: str) -> str:
    """INSERT ... ON CONFLICT (sqlite 用 INSERT OR REPLACE)。"""
    placeholders = ", ".join(_ph(dialect) for _ in cols)
    base = f"INSERT INTO {table}({', '.join(cols)}) VALUES({placeholders})"
    if dialect == "postgres":
        assign = ", ".join(f"{c}=EXCLUDED.{c}" for c in cols if c != conflict_col)
        return f"{base} ON CONFLICT({conflict_col}) DO UPDATE SET {assign}"
    return f"INSERT OR REPLACE INTO {table}({', '.join(cols)}) VALUES({placeholders})"


def _json_extract_sql(dialect: str, col: str, key: str) -> str:
    if dialect == "postgres":
        return f"{col}->>'{key}'"
    return f"json_extract({col}, '$.{key}')"


def _table_info_sql(dialect: str, table: str) -> str:
    if dialect == "postgres":
        return ("SELECT column_name AS name FROM information_schema.columns "
                f"WHERE table_name = '{table}'")
    return f"PRAGMA table_info({table})"


# ---------------------------------------------------------------- store

class RelationalStore:
    """DB-API2 关系存储：同一套 Store API，sqlite/postgres 双方言。

    直接注入连接对象（sqlite3.Connection 或 psycopg2 连接），
    测试可用 sqlite 连接驱动全部逻辑；生产由 PostgresStore 提供 pg 连接。
    """

    dialect = "sqlite"

    def __init__(self, conn, path: str = "<conn>"):
        self.path = path
        self.conn = conn
        for stmt in SCHEMA.format(
                id_type=_dialect_id_type(self.dialect),
                json_type=_dialect_json_type(self.dialect)).split(";"):
            if stmt.strip():
                self._execute(stmt)
        self._migrate()
        self.conn.commit()

    # ---- 底层执行（DB-API2 统一） ----

    def _execute(self, sql: str, params: tuple | None = None):
        cur = self.conn.cursor()
        cur.execute(sql, params or ())
        return cur

    def _rows(self, cur) -> list[dict]:
        cols = [d[0] for d in cur.description] if cur.description else []
        return [dict(zip(cols, row)) for row in cur.fetchall()]

    def _migrate(self) -> None:
        """幂等迁移：为既有库补齐门禁字段（生产清单⑤），active -> live。"""
        existing = {r["name"] for r in self._rows(self._execute(
            _table_info_sql(self.dialect, "strategies")))}
        wanted = {
            "gate_stage": "TEXT NOT NULL DEFAULT 'draft'",
            "reviewer": "TEXT",
            "review_note": "TEXT",
            "paper_started_at": "TEXT",
            "promoted_at": "TEXT",
        }
        for col, ddl in wanted.items():
            if col not in existing:
                self._execute(f"ALTER TABLE strategies ADD COLUMN {col} {ddl}")
        self._execute(
            "UPDATE strategies SET gate_stage='live' "
            "WHERE status='active' AND gate_stage='draft'")
        self.conn.commit()

    def close(self):
        self.conn.close()

    # ---------- strategies / backtests ----------

    def save_strategy(self, name: str, source: str, code: str,
                      status: str = "draft", gate_stage: str | None = None) -> int:
        if status == "active":  # 旧语义兼容: active -> live（曾直接激活=已实盘）
            status, gate_stage = "live", "live"
        returning = " RETURNING id" if self.dialect == "postgres" else ""
        cur = self._execute(
            "INSERT INTO strategies(name, source, code, status, gate_stage, created_at)"
            f" VALUES({_ph(self.dialect)},{_ph(self.dialect)},{_ph(self.dialect)},"
            f"{_ph(self.dialect)},{_ph(self.dialect)},{_ph(self.dialect)}){returning}",
            (name, source, code, status, gate_stage or status, _now()))
        if self.dialect == "postgres":
            row = cur.fetchone()
            return int(row[0]) if row else 0
        return cur.lastrowid

    def list_strategies(self) -> list[dict]:
        return self._rows(self._execute("SELECT * FROM strategies ORDER BY id"))

    def get_strategy(self, sid: int) -> dict | None:
        rows = self._rows(self._execute(
            f"SELECT * FROM strategies WHERE id={_ph(self.dialect)}", (sid,)))
        return rows[0] if rows else None

    def update_gate(self, sid: int, stage: str, reviewer: str | None = None,
                    note: str | None = None, paper_started_at: str | None = None,
                    promoted_at: str | None = None) -> None:
        """策略门禁状态迁移 (生产清单⑤): draft->paper->live / ->rejected。"""
        p = _ph(self.dialect)
        self._execute(
            f"""UPDATE strategies SET status={p}, gate_stage={p},
               reviewer=COALESCE({p}, reviewer),
               review_note=COALESCE({p}, review_note),
               paper_started_at=COALESCE({p}, paper_started_at),
               promoted_at=COALESCE({p}, promoted_at)
               WHERE id={p}""",
            (stage, stage, reviewer, note, paper_started_at, promoted_at, sid))
        self.conn.commit()

    def save_backtest(self, strategy_id: int, metrics: dict, equity: list,
                      drawdown: list) -> int:
        returning = " RETURNING id" if self.dialect == "postgres" else ""
        cur = self._execute(
            "INSERT INTO backtests(strategy_id, metrics, equity, drawdown, created_at)"
            f" VALUES({_ph(self.dialect)},{_ph(self.dialect)},{_ph(self.dialect)},"
            f"{_ph(self.dialect)},{_ph(self.dialect)}){returning}",
            (strategy_id, json.dumps(metrics), json.dumps(equity),
             json.dumps(drawdown), _now()))
        if self.dialect == "postgres":
            row = cur.fetchone()
            return int(row[0]) if row else 0
        return cur.lastrowid

    def latest_backtest(self, strategy_id: int) -> dict | None:
        rows = self._rows(self._execute(
            "SELECT * FROM backtests WHERE strategy_id=" + _ph(self.dialect)
            + " ORDER BY id DESC LIMIT 1", (strategy_id,)))
        if not rows:
            return None
        d = rows[0]
        d["metrics"] = _json_loads(d["metrics"])
        d["equity"] = _json_loads(d["equity"])
        d["drawdown"] = _json_loads(d["drawdown"])
        return d

    def top_strategy(self, metric: str = "sharpe", months: int = 3) -> dict | None:
        """最近 N 个月该指标最高的策略（含最新回测的净值/回撤曲线）。

        只统计已实盘(live)或模拟盘(paper)策略——draft/rejected 不进入查询结果，
        与三级门禁（生产清单⑤）语义一致。
        """
        cutoff = (datetime.now() - timedelta(days=30 * months)).isoformat(timespec="seconds")
        rows = self._rows(self._execute(
            """SELECT s.id AS sid, s.name AS name, s.status AS status, b.metrics AS metrics,
                      b.equity AS equity, b.drawdown AS drawdown, b.created_at AS bt
               FROM backtests b JOIN strategies s ON s.id = b.strategy_id
               WHERE b.created_at >= %s AND s.gate_stage IN ('live','paper')
               ORDER BY %s DESC LIMIT 1""" % (
                _ph(self.dialect), _json_extract_sql(self.dialect, "b.metrics", metric)),
            (cutoff,)))
        if not rows:
            return None
        r = rows[0]
        return {"strategy_id": r["sid"], "name": r["name"], "status": r["status"],
                "metrics": _json_loads(r["metrics"]), "equity": _json_loads(r["equity"]),
                "drawdown": _json_loads(r["drawdown"]), "backtest_at": r["bt"]}

    # ---------- positions ----------

    def set_position(self, instrument: str, strategy_id: str, quantity: int,
                     avg_cost: float):
        cols = ["instrument", "strategy_id", "quantity", "avg_cost", "updated_at"]
        self._execute(_upsert_sql(self.dialect, "positions", cols, "instrument"),
                      (instrument, strategy_id, quantity, avg_cost, _now()))
        self.conn.commit()

    def get_positions(self) -> list[dict]:
        return self._rows(self._execute("SELECT * FROM positions"))

    def clear_positions(self):
        self._execute("DELETE FROM positions")
        self.conn.commit()

    # ---------- policy events ----------

    def save_policy_event(self, policy) -> None:
        cols = ["policy_id", "source", "text", "sentiment", "direction",
                "confidence", "sectors", "published_at", "created_at"]
        self._execute(
            _upsert_sql(self.dialect, "policy_events", cols, "policy_id"),
            (policy.policy_id, policy.source, policy.text, policy.sentiment_score,
             policy.direction, policy.confidence, json.dumps(policy.sectors),
             policy.published_at.isoformat(timespec="seconds"), _now()))
        self.conn.commit()

    def list_policy_events(self, limit: int = 50) -> list[dict]:
        rows = self._rows(self._execute(
            "SELECT * FROM policy_events ORDER BY published_at DESC LIMIT "
            + _ph(self.dialect), (limit,)))
        for d in rows:
            d["sectors"] = _json_loads(d["sectors"])
        return rows

    # ---------- subscriptions ----------

    def save_subscription(self, sub) -> int:
        returning = " RETURNING id" if self.dialect == "postgres" else ""
        cols = ["issue_code", "issue_name", "market", "price", "requested_shares",
                "status", "subscribe_date", "result_date", "missed", "created_at"]
        cur = self._execute(
            "INSERT INTO subscriptions(" + ", ".join(cols) + ")"
            f" VALUES({', '.join(_ph(self.dialect) for _ in cols)}){returning}",
            (sub.issue_code, sub.issue_name, sub.market, sub.price,
             sub.requested_shares, sub.status, sub.subscribe_date,
             sub.result_date, sub.missed, _now()))
        if self.dialect == "postgres":
            row = cur.fetchone()
            return int(row[0]) if row else 0
        return cur.lastrowid

    def list_subscriptions(self) -> list[dict]:
        return self._rows(self._execute("SELECT * FROM subscriptions ORDER BY id"))

    def update_subscription_status(self, sub_id: int, status: str):
        p = _ph(self.dialect)
        self._execute(f"UPDATE subscriptions SET status={p} WHERE id={p}",
                      (status, sub_id))
        self.conn.commit()

    # ---------- risk events ----------

    def log_risk_event(self, event: str, detail: str):
        self._execute("INSERT INTO risk_events(event, detail, created_at) VALUES(?,?,?)",
                      (event, detail, _now()))
        self.conn.commit()

    def list_risk_events(self, limit: int = 50) -> list[dict]:
        return self._rows(self._execute(
            "SELECT * FROM risk_events ORDER BY id DESC LIMIT " + _ph(self.dialect),
            (limit,)))

    # ---------- runtime settings（配置页持久化，db 覆盖配置文件） ----------

    def save_setting(self, key: str, value: dict):
        self._execute(_upsert_sql(self.dialect, "runtime_settings",
                                  ["key", "value", "updated_at"], "key"),
                      (key, json.dumps(value), _now()))
        self.conn.commit()

    def load_settings(self) -> dict:
        """返回 {key: dict}，来自 runtime_settings 表的全部覆盖项。"""
        out = {}
        for r in self._rows(self._execute("SELECT key, value FROM runtime_settings")):
            try:
                out[r["key"]] = _json_loads(r["value"])
            except json.JSONDecodeError:
                continue
        return out

    def clear_setting(self, key: str):
        self._execute("DELETE FROM runtime_settings WHERE key=" + _ph(self.dialect),
                      (key,))
        self.conn.commit()


class Store(RelationalStore):
    """SQLite 关系存储（默认，零依赖；兼容历史接口 Store(path)）。"""

    dialect = "sqlite"

    def __init__(self, path: str = ":memory:"):
        conn = sqlite3.connect(path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        super().__init__(conn, path=path)


class PostgresStore(RelationalStore):
    """PostgreSQL 关系存储（生产，QUANTAGENT_DB_DSN=postgres://...）。"""

    dialect = "postgres"

    def __init__(self, dsn: str):
        try:
            import psycopg2
            import psycopg2.extras
        except ImportError as e:  # pragma: no cover
            raise StorageError(
                "PostgreSQL 需要 psycopg2: pip install psycopg2-binary") from e
        if not (dsn.startswith("postgres://") or dsn.startswith("postgresql://")):
            raise StorageError(f"非法 DSN（需 postgres:// 前缀）: {dsn[:40]}...")
        try:
            conn = psycopg2.connect(dsn, connect_timeout=5)
        except Exception as e:  # pragma: no cover
            raise StorageError(f"PostgreSQL 连接失败: {e}") from e
        conn.cursor_factory = psycopg2.extras.RealDictCursor
        conn.autocommit = True
        super().__init__(conn, path=dsn)


def create_store(env: dict | None = None) -> RelationalStore:
    """按环境选择关系存储：QUANTAGENT_DB_DSN(postgres) > QUANTAGENT_DB(sqlite)。"""
    env = env if env is not None else os.environ
    dsn = env.get("QUANTAGENT_DB_DSN", "")
    if dsn.startswith("postgres://") or dsn.startswith("postgresql://"):
        return PostgresStore(dsn)
    return Store(env.get("QUANTAGENT_DB", ":memory:"))
