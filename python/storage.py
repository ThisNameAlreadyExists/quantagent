"""Production storage adapters — MongoDB & InfluxDB (生产迁移清单②).

架构存储层（见架构文档 §1）:
- PostgreSQL: 关系数据（策略/订单/账户/风控事件）-> db.PostgresStore
- MongoDB:   政策原文/LLM解析/向量（全文+向量检索，供政策 NLP RAG 用）
- InfluxDB:  时序 K线/指标（行情网关落库）

驱动未安装或未配置时抛 StorageError（清晰报错，不静默降级）；
URI 就绪即用。测试用 mock 驱动覆盖序列化/查询构建，不依赖外部服务。
"""

from __future__ import annotations

import os

from db import StorageError


# ---------------------------------------------------------------- MongoDB

class MongoPolicyStore:
    """政策事件存储：MongoDB 全文索引（生产清单②④，政策 NLP RAG 底库）。

    - save_policy_event(policy): upsert（policy_id 唯一）
    - list_policy_events(limit): 按发布时间倒序
    - search(text, limit): $text 全文检索（关键词命中评分），供 RAG 相似政策召回
    - vector 检索：生产可在此集合挂 Atlas Vector Search / pgvector 索引
    """

    def __init__(self, uri: str, database: str = "quantagent"):
        try:
            from pymongo import MongoClient
        except ImportError as e:  # pragma: no cover
            raise StorageError("MongoDB 需要 pymongo: pip install pymongo") from e
        if not uri.startswith("mongodb://") and not uri.startswith("mongodb+srv://"):
            raise StorageError(f"非法 MongoDB URI: {uri[:40]}...")
        self.client = MongoClient(uri, serverSelectionTimeoutMS=3000)
        self.coll = self.client[database]["policy_events"]
        self.coll.create_index([("text", "text")])  # 全文索引（$text）
        self.coll.create_index([("published_at", -1)])

    def save_policy_event(self, policy) -> None:
        doc = {
            "policy_id": policy.policy_id,
            "source": policy.source,
            "text": policy.text,
            "sentiment_score": policy.sentiment_score,
            "direction": policy.direction,
            "confidence": policy.confidence,
            "sectors": list(policy.sectors),
            "keywords": list(policy.keywords),
            "needs_review": policy.needs_review,
            "published_at": policy.published_at.isoformat(timespec="seconds"),
        }
        self.coll.replace_one({"policy_id": policy.policy_id}, doc, upsert=True)

    def list_policy_events(self, limit: int = 50) -> list[dict]:
        docs = self.coll.find().sort("published_at", -1).limit(limit)
        return [{k: v for k, v in d.items() if k != "_id"} for d in docs]

    def search(self, text: str, limit: int = 5) -> list[dict]:
        """$text 全文检索：返回相似历史政策（供 LLM RAG snippets）。"""
        try:
            docs = self.coll.find(
                {"$text": {"$search": text}},
                {"score": {"$meta": "textScore"}},
            ).sort([("score", {"$meta": "textScore"})]).limit(limit)
        except Exception:
            # 无索引兜底：分词正则（生产必须建 $text/向量索引）
            terms = [t for t in text.replace("，", " ").replace("。", " ").split() if len(t) > 1]
            docs = self.coll.find(
                {"$or": [{"text": {"$regex": t, "$options": "i"}} for t in terms] or
                        [{"text": {"$exists": True}}]}
            ).sort("published_at", -1).limit(limit)
        return [{k: v for k, v in d.items() if k != "_id"} for d in docs]

    def close(self):
        self.client.close()


def create_policy_store(env: dict | None = None) -> MongoPolicyStore | None:
    """QUANTAGENT_MONGO_URI 配置时返回 MongoPolicyStore，否则 None（SQLite 兜底）。"""
    env = env if env is not None else os.environ
    uri = env.get("QUANTAGENT_MONGO_URI", "")
    if not uri:
        return None
    return MongoPolicyStore(uri, env.get("QUANTAGENT_MONGO_DB", "quantagent"))


# ---------------------------------------------------------------- InfluxDB

class InfluxTimeSeries:
    """时序存储：K线/指标 -> InfluxDB（生产清单②，行情网关落库层）。

    - write_klines(instrument, bars): batch 写入 {close,high,low,open,volume}
    - write_indicators(instrument, name, values): 指标序列（如 macd/kdj）
    - query_last_close(instrument): 最近收盘价（网关预热用）
    """

    def __init__(self, url: str, token: str, org: str, bucket: str):
        try:
            from influxdb_client import InfluxDBClient, Point, WritePrecision
        except ImportError as e:  # pragma: no cover
            raise StorageError("InfluxDB 需要 influxdb-client: pip install influxdb-client") from e
        self._Point, self._WritePrecision = Point, WritePrecision
        self.client = InfluxDBClient(url=url, token=token, org=org)
        self.org, self.bucket = org, bucket
        self.write_api = self.client.write_api()

    def _point(self, measurement: str, instrument: str, ts, fields: dict):
        return (self._Point(measurement)
                .tag("instrument", instrument)
                .time(ts, write_precision=self._WritePrecision.S)
                .fields(fields))

    def write_klines(self, instrument: str, bars: list[dict]) -> int:
        points = []
        for b in bars:
            points.append(self._point("klines", instrument, b.get("ts") or b.get("date"),
                                      {"close": float(b["close"]),
                                       "high": float(b["high"]),
                                       "low": float(b["low"]),
                                       "open": float(b["open"]),
                                       "volume": float(b["volume"])}))
        if points:
            self.write_api.write(bucket=self.bucket, org=self.org, record=points)
        return len(points)

    def write_indicators(self, instrument: str, name: str, values: list[dict]) -> int:
        """values: [{ts, value}] 指标序列（如 macd_line / kdj_k）。"""
        points = [self._point("indicators", instrument, v.get("ts") or v.get("date"),
                              {name: float(v["value"])}) for v in values]
        if points:
            self.write_api.write(bucket=self.bucket, org=self.org, record=points)
        return len(points)

    def query_last_close(self, instrument: str) -> float | None:
        q = (f'from(bucket:"{self.bucket}") |> range(start: -30d) '
             f'|> filter(fn:(r) => r._measurement == "klines" '
             f'and r.instrument == "{instrument}" and r._field == "close") '
             f'|> last()')
        tables = self.client.query_api().query(q, org=self.org)
        for table in tables:
            for record in table.records:
                return float(record.get_value())
        return None

    def close(self):
        self.client.close()


def create_ts_store(env: dict | None = None) -> InfluxTimeSeries | None:
    """QUANTAGENT_INFLUX_URL/TOKEN/ORG/BUCKET 配置时返回时序存储，否则 None。"""
    env = env if env is not None else os.environ
    url = env.get("QUANTAGENT_INFLUX_URL", "")
    if not url:
        return None
    return InfluxTimeSeries(url, env.get("QUANTAGENT_INFLUX_TOKEN", ""),
                            env.get("QUANTAGENT_INFLUX_ORG", "quantagent"),
                            env.get("QUANTAGENT_INFLUX_BUCKET", "market"))
