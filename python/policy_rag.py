"""政策 RAG 检索（生产清单④：LLM+RAG 政策解析的检索层）。

- 底库: 已入库 policy_events（SQLite 关系表）或 MongoDB（QUANTAGENT_MONGO_URI）
- 召回: 关键词共现打分（BM25 轻量版，零依赖、可解释）-> top-k 相似历史政策
- 用途: 把相似历史政策及板块表现注入 LLMPolicyAnalyzer 的 prompt（rag_snippets），
  提升情绪评分准确率；生产可替换为向量检索（Mongo Atlas / pgvector / bge 模型）。

得分 = 命中关键词数（idf 加权），供 CrossCheckedPolicyAnalyzer 的 LLM 通道使用。
"""

from __future__ import annotations

import math
import re
import time
from collections import Counter

_CHINESE_RE = re.compile(r"[\u4e00-\u9fff]+")
_ALNUM_RE = re.compile(r"[A-Za-z0-9]{2,}")


def _monotonic() -> float:
    return time.monotonic()


def tokenize(text: str) -> list[str]:
    """中文按 2-gram（bigram）切分 + 英文/数字原样保留（BM25 轻量版）。

    bigram 保证子词（如"半导体"内的"半导/导体"）可跨文本匹配，无需分词器。
    """
    tokens: list[str] = []
    for seg in _CHINESE_RE.findall(text or ""):
        if len(seg) == 1:
            tokens.append(seg)
        else:
            tokens.extend(seg[i:i + 2] for i in range(len(seg) - 1))
    tokens.extend(_ALNUM_RE.findall(text or ""))
    return tokens


def _idf(total_docs: int, doc_freq: int) -> float:
    return math.log((1 + total_docs) / (1 + doc_freq)) + 1.0


def score(query_tokens: list[str], doc_tokens: list[str], idf: dict[str, float]) -> float:
    """BM25 轻量打分：query 词在文档中的出现次数 × idf。"""
    counts = Counter(doc_tokens)
    return sum(idf.get(t, 1.0) * counts.get(t, 0) for t in set(query_tokens))


class PolicyRAG:
    """基于已入库政策事件的相似检索。

    source: 任意提供 list_policy_events(limit) 的对象
            （SQLite Store / MongoPolicyStore 均可）。
    """

    def __init__(self, source, corpus_limit: int = 500, ttl_seconds: float = 5.0):
        self.source = source
        self.corpus_limit = corpus_limit
        self._corpus: list[dict] | None = None
        self._refreshed_at = 0.0
        self._ttl = ttl_seconds

    def _refresh(self) -> list[dict]:
        """拉取底库并构建 idf。"""
        docs = self.source.list_policy_events(self.corpus_limit)
        self._corpus = docs
        self._refreshed_at = _monotonic()
        df: Counter = Counter()
        for d in docs:
            for t in set(tokenize(d["text"])):
                df[t] += 1
        self._idf = {t: _idf(len(docs), f) for t, f in df.items()}
        return docs

    def _ensure_fresh(self) -> None:
        """TTL 内复用缓存；超时或底库为空时重建（长驻服务新入库可被检索）。"""
        if self._corpus is None or _monotonic() - self._refreshed_at > self._ttl:
            self._refresh()

    def retrieve(self, query: str, limit: int = 3,
                 exclude_policy_id: str | None = None) -> list[dict]:
        """返回最相似历史政策（按 BM25 降序），每条含原文与板块。"""
        self._ensure_fresh()
        q_tokens = tokenize(query)
        if not q_tokens:
            return []
        scored = []
        for d in self._corpus:
            if exclude_policy_id and d.get("policy_id") == exclude_policy_id:
                continue
            s = score(q_tokens, tokenize(d["text"]), self._idf)
            if s > 0:
                scored.append((s, d))
        scored.sort(key=lambda x: -x[0])
        return [d for _, d in scored[:limit]]

    def snippets(self, query: str, limit: int = 3) -> list[str]:
        """LLM prompt 用的格式化片段。"""
        return [
            f"[{d.get('published_at', '')}] {d.get('text', '')} "
            f"-> 板块: {','.join(d.get('sectors', [])) or '-'}"
            for d in self.retrieve(query, limit)
        ]


def build_rag(store, mongo_store=None) -> PolicyRAG:
    """Mongo 配置时优先用 Mongo 全文检索（$text），否则 SQLite 底库。"""
    if mongo_store is not None:
        return MongoPolicyRAG(mongo_store)
    return PolicyRAG(store)


class MongoPolicyRAG(PolicyRAG):
    """MongoDB $text 全文检索版本（生产底库）。"""

    def __init__(self, mongo_store):
        self.mongo_store = mongo_store

    def retrieve(self, query: str, limit: int = 3,
                 exclude_policy_id: str | None = None) -> list[dict]:
        docs = self.mongo_store.search(query, limit)
        if exclude_policy_id:
            docs = [d for d in docs if d.get("policy_id") != exclude_policy_id]
        return docs

    def snippets(self, query: str, limit: int = 3) -> list[str]:
        return [
            f"[{d.get('published_at', '')}] {d.get('text', '')} "
            f"-> 板块: {','.join(d.get('sectors', [])) or '-'}"
            for d in self.retrieve(query, limit)
        ]
