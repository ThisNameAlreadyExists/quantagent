"""Strategy factory + 大佬策略解析 (guru strategy parsing).

Pipeline: 非结构化文本（语录/交割单/研报标题）
  -> 规则抽取（确定性基线，LLM 可插拔）
  -> 生成可回测 Python 策略代码（Backtrader 风格，此处用内置轻量引擎）
  -> 沙箱回测（受限 builtins，无网络/无文件 IO）
  -> 指标门禁（年化>0 且 最大回撤<40% 才允许激活）
  -> 存入 Store（策略 + 回测 + 净值/回撤曲线）

生产环境同一管线接 LLM 后端（见架构文档第 4 节 few-shot Prompt），
并强制"人工 code review -> 模拟盘 >=5 日 -> 实盘"三级门禁。
"""

from __future__ import annotations

import builtins as _builtins
import re
from dataclasses import dataclass
from datetime import datetime

import indicators
from backtest import BacktestConfig, BacktestResult, Strategy, run_backtest
from llm_client import LLMClient, LLMError


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")

# ---------- LLM 规则补全（可选；未配置时仅用确定性规则抽取） ----------

GURU_LLM_SYSTEM = (
    "你是资深量化研究员，擅长把操盘手语录/交割单/研报标题转译为结构化交易规则。"
    "输出严格JSON（不要任何多余文字）："
    '{"stop_loss_pct": 数字或null, "take_profit_pct": 数字或null, '
    '"trail_ma": 整数或null, "break_ma": 整数或null, '
    '"require_volume": 布尔, "min_turnover_pct": 数字或null, '
    '"position_pct": 0到1或null, "hold_days": [最小,最大]或null, '
    '"notes": ["未量化表述的补充说明", ...]}'
)


def extract_rules_with_llm(text: str, client: LLMClient) -> dict:
    """LLM 补全规则；确定性正则抽取优先（setdefault），LLM 只填空缺。"""
    obj = client.chat_json(GURU_LLM_SYSTEM, f"操盘手语录/交割单/研报标题:\n{text}")
    out: dict = {}
    for k in ("stop_loss_pct", "take_profit_pct", "min_turnover_pct"):
        v = obj.get(k)
        if isinstance(v, (int, float)) and v is not None:
            out[k] = float(v)
    v = obj.get("position_pct")
    if isinstance(v, (int, float)) and v is not None:
        out["position_pct"] = float(v)
    for k in ("trail_ma", "break_ma"):
        v = obj.get(k)
        if isinstance(v, int) and v is not None:
            out[k] = int(v)
    v = obj.get("require_volume")
    if isinstance(v, bool):
        out["require_volume"] = v
    hd = obj.get("hold_days")
    if isinstance(hd, list) and len(hd) == 2 and all(isinstance(x, int) for x in hd):
        out["hold_days"] = (hd[0], hd[1])
    notes = obj.get("notes")
    if isinstance(notes, list):
        out["llm_notes"] = [str(n) for n in notes if str(n)]
    return out

# ---------- 规则抽取 ----------

_STOP_LOSS_RE = re.compile(r"止损[^\d]*(\d+(?:\.\d+)?)\s*%?")
_TAKE_PROFIT_RE = re.compile(r"止盈[^\d]*(\d+(?:\.\d+)?)\s*%?")
_PATTERNS_STOP_LOSS = [
    re.compile(r"止损\s*(\d+(?:\.\d+)?)\s*%"),                 # 止损3%
    re.compile(r"止损\s*(\d+(?:\.\d+)?)\s*个?点"),             # 止损3个点
    re.compile(r"(\d+(?:\.\d+)?)\s*%?\s*止损"),                # 3%止损
    re.compile(r"亏损[^0-9，。；]{0,8}超过\s*(\d+(?:\.\d+)?)\s*个?点"),  # 亏损超过3个点
    re.compile(r"亏损\s*(\d+(?:\.\d+)?)\s*%"),                 # 亏损3%
]


def _extract_stop_loss(text: str) -> float | None:
    for pat in _PATTERNS_STOP_LOSS:
        if m := pat.search(text):
            return float(m.group(1))
    return None


_TRAIL_MA_RE = re.compile(r"跌破(?:(\d+)\s*日线|年线|半年线|季线|月线)")
_BREAK_MA_RE = re.compile(r"突破(?:(\d+)\s*日线|年线|半年线|季线|月线)")
_VOLUME_RE = re.compile(r"放量|量能放大")
_TURNOVER_RE = re.compile(r"换手率\s*[>大于等于≥]*\s*(\d+(?:\.\d+)?)\s*%")
_POSITION_RE = re.compile(r"仓位[^\d]*(\d+(?:\.\d+)?)\s*%")
_HOLD_DAYS_RE = re.compile(r"持有\s*(\d+)\s*[-\u2013至~]\s*(\d+)\s*个?交易日")

_MA_TERMS = {"年线": 250, "半年线": 120, "季线": 60, "月线": 20}


def _extract_ma(pattern: re.Pattern, text: str, default=None):
    m = pattern.search(text)
    if not m:
        return default
    if m.group(1):
        return int(m.group(1))
    for kw, v in _MA_TERMS.items():
        if kw in m.group(0):
            return v
    return default


def parse_guru_text(text: str) -> dict:
    """抽取结构化规则；未匹配的观察放入 notes（生产由 LLM 补全）。"""
    rules: dict = {}
    if (sl := _extract_stop_loss(text)) is not None:
        rules["stop_loss_pct"] = sl
    if m := _TAKE_PROFIT_RE.search(text):
        rules["take_profit_pct"] = float(m.group(1))
    if v := _extract_ma(_TRAIL_MA_RE, text):
        rules["trail_ma"] = v
    if v := _extract_ma(_BREAK_MA_RE, text):
        rules["break_ma"] = v
    rules["require_volume"] = bool(_VOLUME_RE.search(text))
    if m := _TURNOVER_RE.search(text):
        rules["min_turnover_pct"] = float(m.group(1))
    if m := _POSITION_RE.search(text):
        rules["position_pct"] = float(m.group(1)) / 100.0
    if m := _HOLD_DAYS_RE.search(text):
        rules["hold_days"] = (int(m.group(1)), int(m.group(2)))
    rules["notes"] = ["LLM 未接入: 未匹配规则需人工/LLM 补全"]
    return rules


# ---------- 代码生成 ----------

def _safe_class_name(name: str) -> str:
    base = re.sub(r"\W+", "_", name or "")
    base = re.sub(r"^[0-9_]+", "", base) or "Guru"
    return f"Guru{base}"


def generate_strategy_code(name: str, rules: dict) -> str:
    cls = _safe_class_name(name)
    break_ma = int(rules.get("break_ma", 60))
    trail_ma = int(rules.get("trail_ma", 5))
    stop = float(rules.get("stop_loss_pct", 3.0))
    pos = float(rules.get("position_pct", 0.10))
    take = rules.get("take_profit_pct")
    vol = bool(rules.get("require_volume", False))
    lines = [
        "from indicators import sma, golden_cross",
        f"class {cls}(Strategy):",
        f"    params = {{'break_ma': {break_ma}, 'trail_ma': {trail_ma},",
        f"                'stop_loss': {stop}, 'position_pct': {pos},",
        f"                'take_profit': {take if take is not None else 'None'},",
        f"                'require_volume': {vol!r}}}",
        "    def next(self, ctx):",
        "        inst = ctx.symbols[0]",
        "        closes = ctx.closes(inst)",
        f"        if len(closes) < self.p['break_ma'] + 2:",
        "            return",
        "        base = sma(closes, self.p['break_ma'])",
        "        if ctx.position(inst) == 0:",
        "            if golden_cross(closes, base):",
        "                if self.p['require_volume'] and ctx.volume_ratio(inst) < 1.5:",
        "                    return",
        "                cash = ctx.cash * self.p['position_pct']",
        "                qty = int(cash // (ctx.close(inst) * 100)) * 100",
        "                if qty > 0:",
        "                    ctx.order(inst, qty, tag='guru_breakout')",
        "        else:",
        "            exit_ma = sma(closes, self.p['trail_ma'])",
        "            cost = ctx.avg_cost(inst) or ctx.close(inst)",
        "            pnl_pct = (ctx.close(inst) - cost) / cost",
        "            if ctx.close(inst) < exit_ma[-1] or pnl_pct <= -self.p['stop_loss'] / 100.0:",
        "                ctx.order(inst, -ctx.position(inst), tag='guru_exit')",
        "            elif self.p['take_profit'] and pnl_pct >= self.p['take_profit'] / 100.0:",
        "                ctx.order(inst, -ctx.position(inst), tag='guru_take_profit')",
    ]
    return "\n".join(lines)


# ---------- 沙箱回测 ----------

SAFE_BUILTINS = {
    k: getattr(_builtins, k)
    for k in ("abs", "min", "max", "round", "len", "range", "sum", "float",
              "int", "bool", "list", "dict", "tuple", "str", "enumerate",
              "zip", "sorted", "isinstance", "any", "all", "__build_class__")
}
_ALLOWED_IMPORTS = {"indicators", "backtest"}


def _safe_import(name, *args, **kwargs):
    """白名单导入：生成代码只能 import indicators/backtest。"""
    if name not in _ALLOWED_IMPORTS:
        raise ImportError(f"import of {name!r} blocked by sandbox")
    return _builtins.__import__(name, *args, **kwargs)


SAFE_BUILTINS["__import__"] = _safe_import


def run_sandbox_backtest(code: str, data: dict, cfg: BacktestConfig | None = None) -> BacktestResult:
    """exec 生成代码（受限 builtins，仅暴露 indicators/Strategy），跑回测。"""
    ns = {"__name__": "guru_sandbox",
          "indicators": indicators, "Strategy": Strategy,
          "__builtins__": SAFE_BUILTINS}
    exec(compile(code, "<guru>", "exec"), ns)
    cls = next(v for k, v in ns.items() if isinstance(v, type) and issubclass(v, Strategy)
               and v is not Strategy)
    return run_backtest(cls(), data, cfg)


# ---------- 门禁与注册 ----------

@dataclass
class FactoryConfig:
    min_annual_return: float = 0.0
    max_drawdown: float = 0.40
    min_paper_days: int = 5  # 生产清单⑤: 模拟盘最低观察天数


class StrategyFactory:
    """解析 -> 生成 -> 沙箱回测 -> 门禁 -> 入库。

    三级门禁（生产清单⑤）：沙箱回测通过 -> draft（待人工 code review）
    -> 人工批准 -> paper（模拟盘，>=min_paper_days 天）-> 人工提升 -> live。
    沙箱回测不通过 -> rejected（永不进入人工环节）。

    llm_client 可选：配置后先用 LLM 补全规则（正则抽取仍优先），
    未配置时完全离线可用（规则基线）。
    """

    def __init__(self, store, cfg: FactoryConfig | None = None, llm_client: LLMClient | None = None):
        self.store = store
        self.cfg = cfg or FactoryConfig()
        self.llm_client = llm_client

    def create_from_text(self, text: str, data: dict, name: str | None = None,
                         source_type: str = "语录") -> dict:
        rules = parse_guru_text(text)
        if self.llm_client is not None:
            try:
                llm_rules = extract_rules_with_llm(text, self.llm_client)
                for k, v in llm_rules.items():
                    rules.setdefault(k, v)  # 正则抽取优先，LLM 填空缺
            except LLMError:
                pass  # LLM 不可用 -> 纯规则基线（可审计）
        code = generate_strategy_code(name or "guru", rules)
        result = run_sandbox_backtest(code, data)
        m = result.metrics
        # 沙箱门禁: 年化>=0 且 最大回撤<40% 且 至少有交易（空转策略不激活）
        passed = (m["annual_return"] >= self.cfg.min_annual_return
                  and m["max_drawdown"] < self.cfg.max_drawdown
                  and m["trade_count"] > 0)
        stage = "draft" if passed else "rejected"
        sid = self.store.save_strategy(name or f"guru_{source_type}", text, code, stage)
        self.store.save_backtest(sid, m, result.equity_curve, result.drawdown_series)
        return {
            "id": sid, "rules": rules, "code": code,
            "metrics": m, "status": stage,
            "gate": "PASS" if passed else "FAIL",
            "gate_stage": stage,
            "gate_reason": ("sandbox passed; awaiting human code review" if passed
                            else f"annual={m['annual_return']:.2%} maxdd={m['max_drawdown']:.2%} "
                                 f"trades={m['trade_count']}"),
            "next_step": "人工 code review -> 批准后进入模拟盘(>=5日) -> 实盘" if passed
                         else "回测门禁未通过，拒绝激活",
        }


class StrategyGate:
    """三级门禁状态机：draft -> paper(模拟盘) -> live；任意环节可 -> rejected。

    - review(approved=True): draft -> paper，记录 paper_started_at（模拟盘起点）
    - review(approved=False): draft -> rejected（人工 code review 不通过）
    - promote(): paper 且模拟盘天数 >= min_paper_days -> live（实盘）
    - 状态机之外的非法迁移直接拒绝（如 rejected 复活、live 回退）
    """

    STAGES = ("draft", "paper", "live", "rejected")

    def __init__(self, store, cfg: FactoryConfig | None = None):
        self.store = store
        self.cfg = cfg or FactoryConfig()

    @staticmethod
    def _paper_days(paper_started_at: str, now: datetime) -> float:
        started = datetime.fromisoformat(paper_started_at)
        return (now - started).total_seconds() / 86400.0

    def gate_info(self, sid: int) -> dict:
        s = self.store.get_strategy(sid)
        if not s:
            raise KeyError(f"strategy {sid} not found")
        info = {
            "strategy_id": sid, "name": s["name"], "gate_stage": s["gate_stage"],
            "status": s["status"], "reviewer": s.get("reviewer"),
            "review_note": s.get("review_note"),
            "paper_started_at": s.get("paper_started_at"),
            "promoted_at": s.get("promoted_at"),
        }
        if s.get("paper_started_at"):
            info["paper_days"] = round(
                self._paper_days(s["paper_started_at"], datetime.now()), 2)
            info["min_paper_days"] = self.cfg.min_paper_days
            info["promotable"] = (
                s["gate_stage"] == "paper"
                and self._paper_days(s["paper_started_at"], datetime.now())
                >= self.cfg.min_paper_days)
        return info

    def review(self, sid: int, approved: bool, reviewer: str = "manual",
               note: str = "") -> dict:
        """人工 code review：批准 -> 模拟盘；驳回 -> rejected。"""
        s = self.store.get_strategy(sid)
        if not s:
            raise KeyError(f"strategy {sid} not found")
        if s["gate_stage"] != "draft":
            raise ValueError(f"only 'draft' can be reviewed, current={s['gate_stage']}")
        if approved:
            stage, note_ = "paper", (note or "code review 通过，进入模拟盘")
            paper_at = _now()
            promoted_at = None
        else:
            stage, note_, paper_at, promoted_at = "rejected", (note or "code review 不通过"), None, None
        self.store.update_gate(sid, stage, reviewer=reviewer, note=note_,
                               paper_started_at=paper_at, promoted_at=promoted_at)
        return self.gate_info(sid)

    def promote(self, sid: int, force: bool = False, reviewer: str = "manual",
                note: str = "") -> dict:
        """模拟盘 >= min_paper_days 天 -> 实盘；force 仅供双人复核后的手工兜底。"""
        s = self.store.get_strategy(sid)
        if not s:
            raise KeyError(f"strategy {sid} not found")
        if s["gate_stage"] != "paper":
            raise ValueError(f"only 'paper' can be promoted, current={s['gate_stage']}")
        started = s["paper_started_at"]
        if not started:
            raise ValueError("paper strategy missing paper_started_at")
        days = self._paper_days(started, datetime.now())
        if days < self.cfg.min_paper_days and not force:
            raise ValueError(
                f"paper observation {days:.1f}d < min {self.cfg.min_paper_days}d; "
                f"remaining {self.cfg.min_paper_days - days:.1f}d")
        self.store.update_gate(sid, "live", reviewer=reviewer,
                               note=note or f"模拟盘{self.cfg.min_paper_days}日观察通过，转实盘",
                               promoted_at=_now())
        return self.gate_info(sid)
