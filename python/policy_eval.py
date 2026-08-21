"""政策 NLP 评测集与准确率门禁（生产清单④：>85% 准确率必须有标注集背书）。

- load_samples(path): 读取 data/policy_eval_samples.json（生产扩至 ≥1000 条）
- evaluate(analyzer, samples): 逐条预测方向，输出总体/分方向准确率
- gate(accuracy, threshold=0.85): 准确率门禁——低于阈值该 NLP 通道不得驱动决策
- 产出报告含错误样例（供人工复核与提示词迭代）

规则基线（RuleBasedPolicyAnalyzer）在种子样本上的准确率通常不足 85%，
这正是设计意图：低准确率会被门禁拦截，强制接 LLM+RAG 并在评测集上重测。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from policy import PolicyAnalyzer

DEFAULT_THRESHOLD = 0.85
DEFAULT_SAMPLES = Path(__file__).resolve().parent.parent / "data" / "policy_eval_samples.json"


@dataclass
class EvalReport:
    total: int
    correct: int
    accuracy: float
    passed: bool
    by_direction: dict = field(default_factory=dict)
    errors: list[dict] = field(default_factory=list)


def load_samples(path: str | Path | None = None) -> list[dict]:
    path = Path(path) if path else DEFAULT_SAMPLES
    if not path.exists():
        raise FileNotFoundError(f"评测集不存在: {path}")
    data = json.loads(path.read_text())
    samples = data.get("samples", data if isinstance(data, list) else [])
    if len(samples) < 10:
        raise ValueError(f"评测集过小（{len(samples)} 条）：生产要求 ≥1000 条标注样本")
    return samples


def evaluate(analyzer: PolicyAnalyzer, samples: list[dict]) -> EvalReport:
    correct = 0
    by_dir = {d: {"correct": 0, "total": 0} for d in ("利好", "利空", "中性")}
    errors: list[dict] = []
    for s in samples:
        expected = s["direction"]
        try:
            pred = analyzer.analyze(s["text"], source="eval").direction
        except Exception as e:  # 通道故障按错误计，不中断评测
            pred = f"<error:{e}>"
        by_dir.setdefault(expected, {"correct": 0, "total": 0})
        by_dir[expected]["total"] += 1
        if pred == expected:
            correct += 1
            by_dir[expected]["correct"] += 1
        else:
            errors.append({"text": s["text"][:60], "expected": expected,
                           "predicted": pred})
    total = len(samples)
    accuracy = correct / total if total else 0.0
    return EvalReport(
        total=total, correct=correct, accuracy=round(accuracy, 4),
        passed=accuracy >= DEFAULT_THRESHOLD,
        by_direction={d: dict(v) for d, v in by_dir.items()},
        errors=errors[:20],
    )


def gate(accuracy: float, threshold: float = DEFAULT_THRESHOLD) -> dict:
    """准确率门禁：低于阈值 -> 该通道不得直接驱动决策。"""
    ok = accuracy >= threshold
    return {
        "passed": ok,
        "accuracy": round(accuracy, 4),
        "threshold": threshold,
        "gap": round(max(0.0, threshold - accuracy), 4),
        "action": ("可用" if ok
                   else f"未达标：需 LLM+RAG 提升或扩充评测集，差 {max(0.0, threshold - accuracy):.1%}"),
    }


def run_eval_report(analyzer: PolicyAnalyzer,
                    samples_path: str | Path | None = None,
                    threshold: float = DEFAULT_THRESHOLD) -> dict:
    """一键评测入口（API / 命令行复用）。"""
    samples = load_samples(samples_path)
    report = evaluate(analyzer, samples)
    g = gate(report.accuracy, threshold)
    return {
        "samples": report.total, "correct": report.correct,
        "accuracy": report.accuracy, "passed": report.passed,
        "threshold": threshold,
        "by_direction": report.by_direction,
        "errors": report.errors,
        "gate": g,
    }
