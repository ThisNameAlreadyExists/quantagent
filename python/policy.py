"""Policy NLP engine.

Production architecture: LLM + RAG with a rule-based baseline for
cross-checking, and a labeled evaluation set (>=1000 samples) to hold
accuracy above 85%. This module ships the deterministic RULE BASELINE and
the PolicyAnalyzer interface; an LLM backend plugs in behind the same
interface (see LLMPolicyAnalyzer stub). Low-confidence results must never
drive orders directly — they are flagged for human review.
"""

from __future__ import annotations

import math
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from llm_client import LLMClient, LLMError


@dataclass
class PolicyParse:
    policy_id: str
    source: str
    text: str
    published_at: datetime
    sentiment_score: float  # [-1, +1]
    direction: str          # 利好 | 利空 | 中性
    confidence: float       # [0, 1]
    sectors: list[str]      # 关联板块
    keywords: list[str]     # 命中的关键词（可审计）
    needs_review: bool = False


class PolicyAnalyzer(ABC):
    @abstractmethod
    def analyze(self, text: str, source: str = "", published_at: datetime | None = None) -> PolicyParse:
        ...


def decay(score: float, published_at: datetime, now: datetime, tau_days: float = 3.0) -> float:
    """Time decay of a policy score: score * exp(-dt/tau)."""
    dt = (now - published_at).total_seconds() / 86400.0
    if dt < 0:
        dt = 0.0
    return score * math.exp(-dt / tau_days)


class RuleBasedPolicyAnalyzer(PolicyAnalyzer):
    """Deterministic, explainable baseline. The LLM path (LLMPolicyAnalyzer)
    must agree with this within ±0.3; disagreement downgrades confidence."""

    POSITIVE = [
        "支持", "鼓励", "推动", "利好", "促进", "补贴", "减免", "放宽",
        "扶持", "加大投入", "提振", "高质量发展", "加快建设", "增强", "扩大",
    ]
    NEGATIVE = [
        "限制", "打击", "处罚", "收紧", "减持", "加税", "征收", "严禁",
        "禁止", "暂停", "遏制", "整治", "降温", "立案调查", "问责",
    ]
    SECTOR_KEYWORDS: dict[str, list[str]] = {
        "半导体": ["半导体", "芯片", "集成电路", "晶圆", "光刻"],
        "新能源": ["新能源", "光伏", "锂电", "储能", "风电", "电池"],
        "人工智能": ["人工智能", "AI", "大模型", "算力", "智能驾驶", "机器人"],
        "医药": ["医药", "创新药", "医疗", "生物医药", "医保"],
        "军工": ["军工", "国防", "航空", "航天", "装备"],
        "银行": ["银行", "金融", "信贷", "降准", "利率"],
        "消费": ["消费", "零售", "家电", "白酒", "食品", "旅游"],
        "汽车": ["汽车", "整车", "新能源汽车", "充电桩"],
        "通信": ["5G", "6G", "通信", "卫星", "光通信"],
        "地产": ["房地产", "地产", "住房", "楼市"],
    }

    def analyze(self, text: str, source: str = "", published_at: datetime | None = None) -> PolicyParse:
        published_at = published_at or datetime.now()
        pos = [k for k in self.POSITIVE if k in text]
        neg = [k for k in self.NEGATIVE if k in text]
        hits = pos + neg
        if hits:
            score = (len(pos) - len(neg)) / len(hits)
        else:
            score = 0.0
        direction = "利好" if score > 0.05 else ("利空" if score < -0.05 else "中性")
        confidence = min(0.95, 0.30 + 0.15 * len(hits))
        sectors = [s for s, kws in self.SECTOR_KEYWORDS.items() if any(k in text for k in kws)]
        pid = f"POL{int(published_at.timestamp())}"
        return PolicyParse(
            policy_id=pid, source=source, text=text, published_at=published_at,
            sentiment_score=round(score, 3), direction=direction,
            confidence=round(confidence, 3), sectors=sectors, keywords=hits,
            needs_review=confidence < 0.5,
        )


class LLMPolicyAnalyzer(PolicyAnalyzer):
    """LLM+RAG 后端（OpenAI 兼容，任何 provider 可配）。

    严格 JSON 输出 {sentiment_score, direction, confidence, sectors, keywords}。
    与规则基线的交叉校验由 CrossCheckedPolicyAnalyzer 完成：
    分歧 > 0.3 或置信度低 -> needs_review=True，永不直接驱动下单。
    """

    SYSTEM = (
        "你是A股政策面分析师，精通宏观政策与板块映射。"
        "给定政策文本，输出严格JSON（不要任何多余文字）："
        '{"sentiment_score": -1到1的浮点数, "direction": "利好|利空|中性", '
        '"confidence": 0到1的浮点数, '
        '"sectors": ["关联板块名", ...], "keywords": ["命中关键词", ...]}'
    )

    def __init__(self, client: LLMClient, rag_snippets: list[str] | None = None):
        self.client = client
        self.rag_snippets = rag_snippets or []  # RAG: 历史相似政策及次日板块表现

    def analyze(self, text: str, source: str = "", published_at: datetime | None = None) -> PolicyParse:
        published_at = published_at or datetime.now()
        user = f"来源: {source}\n政策文本: {text}"
        if self.rag_snippets:
            user += "\n参考历史案例(政策原文及次日板块涨跌):\n" + "\n".join(self.rag_snippets)
        obj = self.client.chat_json(self.SYSTEM, user)

        def clamp(v: float, lo: float, hi: float) -> float:
            return max(lo, min(hi, v))

        score = clamp(float(obj.get("sentiment_score", 0.0)), -1.0, 1.0)
        direction = obj.get("direction", "中性")
        if direction not in ("利好", "利空", "中性"):
            direction = "利好" if score > 0.05 else ("利空" if score < -0.05 else "中性")
        confidence = clamp(float(obj.get("confidence", 0.5)), 0.0, 1.0)
        sectors = [s for s in obj.get("sectors", []) if isinstance(s, str) and s]
        keywords = [k for k in obj.get("keywords", []) if isinstance(k, str) and k]

        return PolicyParse(
            policy_id=f"POL{int(published_at.timestamp())}", source=source, text=text,
            published_at=published_at, sentiment_score=round(score, 3),
            direction=direction, confidence=round(confidence, 3),
            sectors=sectors, keywords=keywords, needs_review=confidence < 0.5,
        )


class CrossCheckedPolicyAnalyzer(PolicyAnalyzer):
    """双通道政策解析：可解释的规则基线 × LLM，取加权平均。

    - |规则分 - LLM分| > 0.3  -> 分歧过大，needs_review=True（人工复核）
    - 任一通道置信度低        -> needs_review=True
    - LLM 不可用（LLMError） -> 降级规则基线（可审计，不抛错）
    """

    def __init__(self, rules: RuleBasedPolicyAnalyzer, llm: LLMPolicyAnalyzer,
                 disagreement: float = 0.3):
        self.rules = rules
        self.llm = llm
        self.disagreement = disagreement

    def analyze(self, text: str, source: str = "", published_at: datetime | None = None) -> PolicyParse:
        r = self.rules.analyze(text, source, published_at)
        try:
            l = self.llm.analyze(text, source, published_at)
        except LLMError:
            return r  # LLM 降级：规则基线结果原样返回（含 needs_review 标记）

        diff = abs(r.sentiment_score - l.sentiment_score)
        combined = (r.sentiment_score + l.sentiment_score) / 2.0
        confidence = min(r.confidence, l.confidence)
        needs_review = r.needs_review or l.needs_review or diff > self.disagreement
        direction = "利好" if combined > 0.05 else ("利空" if combined < -0.05 else "中性")

        return PolicyParse(
            policy_id=r.policy_id, source=source, text=text, published_at=r.published_at,
            sentiment_score=round(combined, 3), direction=direction,
            confidence=round(confidence, 3),
            sectors=sorted(set(r.sectors + l.sectors)),
            keywords=r.keywords + l.keywords,
            needs_review=needs_review,
        )
