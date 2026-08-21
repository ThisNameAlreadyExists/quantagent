"""Trend recommendation engine: 政策面 + 资金面 + 技术面 -> Top-N 金股池
with a chain-of-thought (CoT) evidence string per pick.

score = 0.40 * policy + 0.35 * funds + 0.25 * technical

Policy evidence is propagated sector -> instrument with time decay
(exp(-dt/tau), tau = 3 days) as designed in the architecture ER section.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from policy import PolicyParse, decay
from universe import instrument_sector, name_of


@dataclass
class FundFlow:
    instrument: str
    net_inflow: float  # 主力净流入（元）
    northbound: float  # 北向净买（元），盘后披露
    days: int = 1      # 连续净流入天数


@dataclass
class TechnicalSignal:
    instrument: str
    macd_golden: bool
    kdj_golden: bool
    volume_ratio: float


@dataclass
class Recommendation:
    instrument: str
    name: str
    score: float
    policy_score: float
    funds_score: float
    tech_score: float
    cot: str
    stop_loss_pct: float = 5.0


DEFAULT_WEIGHTS = {"policy": 0.40, "funds": 0.35, "technical": 0.25}


class Recommender:
    def __init__(self, sector_map: dict[str, list[str]], tau_days: float = 3.0,
                 weights: dict | None = None):
        self.sector_map = sector_map
        self.tau_days = tau_days
        self.weights = weights or DEFAULT_WEIGHTS

    def recommend(self, universe: list[str], policies: list[PolicyParse],
                  flows: dict[str, FundFlow], techs: dict[str, TechnicalSignal],
                  now: datetime, top_k: int = 5) -> list[Recommendation]:
        scored: list[Recommendation] = []
        for inst in universe:
            pol = self._policy_score(inst, policies, now)
            funds = self._funds_score(flows.get(inst))
            tech = self._tech_score(techs.get(inst))
            score = (self.weights["policy"] * pol
                     + self.weights["funds"] * funds
                     + self.weights["technical"] * tech)
            scored.append(Recommendation(
                instrument=inst, name=name_of(inst), score=round(score, 4),
                policy_score=round(pol, 3), funds_score=round(funds, 3),
                tech_score=round(tech, 3),
                cot=self._build_cot(inst, pol, funds, tech, policies, flows.get(inst),
                                    techs.get(inst), now),
            ))
        scored.sort(key=lambda r: r.score, reverse=True)
        return scored[:top_k]

    # ---------- evidence ----------

    def _policy_score(self, inst: str, policies: list[PolicyParse], now: datetime) -> float:
        """Decayed policy evidence: 分子带时间衰减，分母用未衰减置信度和。

        这样单条政策也会随年龄衰减（旧政策贡献变小），而不是被归一化抵消。
        """
        sector = instrument_sector(inst)
        if sector is None:
            return 0.0
        total, w0 = 0.0, 0.0
        for p in policies:
            if sector not in p.sectors:
                continue
            d = decay(1.0, p.published_at, now, self.tau_days)
            total += p.sentiment_score * p.confidence * d
            w0 += p.confidence
        return total / w0 if w0 > 0 else 0.0

    @staticmethod
    def _funds_score(f: FundFlow | None) -> float:
        if f is None:
            return 0.0
        inflow = math.tanh(f.net_inflow / 2e6)          # [-1, 1]
        nb = 0.4 if f.northbound > 0 else (-0.3 if f.northbound < 0 else 0.0)
        days = min(f.days, 5) / 5.0 * 0.2
        return max(-1.0, min(1.0, inflow + nb + days))

    @staticmethod
    def _tech_score(t: TechnicalSignal | None) -> float:
        if t is None:
            return 0.0
        macd = 1.0 if t.macd_golden else 0.0
        kdj = 1.0 if t.kdj_golden else 0.0
        vol = max(0.0, min(1.0, (t.volume_ratio - 0.8) / 1.2))
        return (macd + kdj + vol) / 3.0

    def _build_cot(self, inst, pol, funds, tech, policies, flow, techsig, now) -> str:
        lines = [f"【综合】score={pol * self.weights['policy'] + funds * self.weights['funds'] + tech * self.weights['technical']:.2f}"]
        # policy evidence
        sector = instrument_sector(inst)
        hits = [p for p in policies if sector and sector in p.sectors]
        if hits:
            for p in hits[:2]:
                d = decay(p.sentiment_score, p.published_at, now, self.tau_days)
                lines.append(
                    f"【政策面】{p.source}({p.published_at:%m-%d %H:%M})「{p.text[:40]}…」"
                    f" → 评分{p.sentiment_score:+.2f}(置信{p.confidence:.2f},衰减后{d:+.2f})"
                    f" 关联板块:{sector}")
        else:
            lines.append("【政策面】无近期政策直接关联")
        # funds evidence
        if flow:
            lines.append(f"【资金面】主力净流入{flow.net_inflow / 1e4:.0f}万，"
                         f"北向{flow.northbound / 1e4:+.0f}万，连续{flow.days}日")
        else:
            lines.append("【资金面】无资金数据")
        # technical evidence
        if techsig:
            lines.append(f"【技术面】MACD金叉={'是' if techsig.macd_golden else '否'},"
                         f"KDJ金叉={'是' if techsig.kdj_golden else '否'},"
                         f"量比{techsig.volume_ratio:.2f}")
        else:
            lines.append("【技术面】无技术信号")
        lines.append("【风险】单票仓位≤10%，止损位建议买入价-5%移动止盈")
        return "\n".join(lines)
