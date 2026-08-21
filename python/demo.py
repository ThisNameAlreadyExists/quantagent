"""智盈·QuantAgent 端到端演示 (demo)：
合成行情 -> 政策NLP解析 -> 趋势推荐Top5(CoT) -> 自动打新 -> 大佬策略解析+回测
-> 告警卡片。纯本地运行，无外部服务依赖。

运行: python3 python/demo.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from datetime import datetime, timedelta

from alerts import AlertBus, ConsoleSink, WebhookSink, kline_card
from db import Store
from indicators import golden_cross, kdj, macd
from ipo import IPOEngine, NewIssue
from marketdata import generate_universe
from policy import RuleBasedPolicyAnalyzer
from recommender import FundFlow, Recommender, TechnicalSignal
from strategy_factory import StrategyFactory
from universe import SECTOR_MAP, all_instruments, name_of


def main():
    print("=" * 62)
    print("  智盈·QuantAgent 端到端演示（合成数据，纯本地）")
    print("=" * 62)

    db_path = os.environ.get("QUANTAGENT_DB", "data/demo.db")
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    store = Store(db_path)
    now = datetime(2025, 6, 2, 9, 0)

    # ---------- 1. 合成行情 ----------
    print("\n[1/6] 合成行情数据 …")
    data = generate_universe(SECTOR_MAP, n_days=300)
    print(f"       {len(all_instruments())} 只股票 x 300 日 K线")

    # ---------- 2. 政策 NLP ----------
    print("\n[2/6] 政策 NLP 解析（规则基线）…")
    analyzer = RuleBasedPolicyAnalyzer()
    texts = [
        ("财联社", "工信部等三部门发文支持集成电路产业发展，加大半导体设备研发投入，补贴先进制程项目"),
        ("证券时报", "证监会发布程序化交易管理实施细则，收紧高频交易监管，限制高频申报与撤单"),
        ("发改委", "推动新能源汽车下乡，鼓励充电桩基础设施建设，扩大消费补贴范围"),
    ]
    policies = []
    for i, (src, t) in enumerate(texts):
        p = analyzer.analyze(t, source=src, published_at=now - timedelta(hours=20 - i * 6))
        store.save_policy_event(p)
        policies.append(p)
        print(f"       {p.source}: 情绪 {p.sentiment_score:+.2f} {p.direction} "
              f"置信 {p.confidence:.2f} 板块 {p.sectors} 命中词 {p.keywords}")

    # ---------- 3/4. 技术面 + 资金面 ----------
    techs: dict[str, TechnicalSignal] = {}
    for inst in all_instruments():
        bars = data[inst]
        closes = [b["close"] for b in bars]
        highs = [b["high"] for b in bars]
        lows = [b["low"] for b in bars]
        macd_line, sig, _ = macd(closes)
        k, d, _ = kdj(highs, lows, closes)
        techs[inst] = TechnicalSignal(
            instrument=inst,
            macd_golden=golden_cross(macd_line, sig),
            kdj_golden=golden_cross(k, d),
            volume_ratio=1.8,
        )
    flows = {
        inst: FundFlow(instrument=inst, net_inflow=(i % 5) * 3e6 - 1e6,
                       northbound=(i % 3 - 1) * 2e5, days=(i % 4) + 1)
        for i, inst in enumerate(all_instruments())
    }

    # ---------- 5. 趋势推荐 Top5 ----------
    print("\n[3/6] 趋势推荐 Top5 金股池（政策0.4 + 资金0.35 + 技术0.25）…")
    rec = Recommender(SECTOR_MAP)
    top = rec.recommend(all_instruments(), policies, flows, techs, now, top_k=5)
    for rank, r in enumerate(top, 1):
        print(f"       #{rank} {r.name}({r.instrument}) score={r.score:.3f} "
              f"[政策{r.policy_score:+.2f} 资金{r.funds_score:+.2f} 技术{r.tech_score:.2f}]")
        print(f"          {r.cot.splitlines()[1] if len(r.cot.splitlines())>1 else r.cot}")

    # ---------- 6. 自动打新 ----------
    print("\n[4/6] 自动打新（T-2 市值配售）…")
    ipo = IPOEngine(store)
    issues = [
        NewIssue("688001.SH", "示例科技", "SH", 23.5, 20_000, "2025-06-03", "2025-06-05"),
        NewIssue("301001.SZ", "示例医药", "SZ", 18.0, 15_000, "2025-06-03", "2025-06-05"),
    ]
    quota = ipo.quota_snapshot(avg_mv_sh=850_000, avg_mv_sz=620_000, issues=issues)
    for q in quota:
        print(f"       {q['issue_name']}({q['market']}) 顶格额度 {q['quota_shares']} 股 "
              f"(市值 {q['quota_shares']*q['price']:.0f} 元)")
    subs = ipo.subscribe("2025-06-03", issues, 850_000, 620_000,
                         mode="remind", available_cash=300_000)
    print(f"       09:30 提交 {len(subs)} 笔顶格申购")
    pay = ipo.check_payment("2025-06-05", available_cash=500_000)
    for a in pay:
        print(f"       T+2 缴款: {a['issue_name']} {a['message']}")

    # ---------- 7. 大佬策略解析 ----------
    print("\n[5/6] 大佬策略解析 -> 沙箱回测 -> 门禁 …")
    factory = StrategyFactory(store)
    guru = factory.create_from_text(
        "只做放量突破60日线的票，突破当天换手率大于5%，第二天不涨我就走，"
        "亏损超过3个点无条件止损，赚钱的票跌破5日线才卖",
        data, name="游资A_突破", source_type="语录")
    m = guru["metrics"]
    print(f"       规则: {guru['rules']}")
    print(f"       年化 {m['annual_return']:.2%} 夏普 {m['sharpe']:.2f} "
          f"最大回撤 {m['max_drawdown']:.2%} 胜率 {m['win_rate']:.0%} "
          f"交易 {m['trade_count']} 笔 -> 门禁 {guru['gate']} ({guru['status']})")

    # ---------- 8. 告警卡片 ----------
    print("\n[6/6] 告警推送（企微/飞书 webhook + 控制台）…")
    bus = AlertBus([ConsoleSink(), WebhookSink(os.environ.get("ALERT_WEBHOOK_URL", ""))])
    for rank, r in enumerate(top, 1):
        closes = [b["close"] for b in data[r.instrument]]
        bus.send(f"金股池 #{rank} {r.name}",
                 kline_card(r.instrument, r.name, closes,
                            f"金股池 #{rank} {r.name}（{r.instrument}）", extra=r.cot))
    # 异动预警示例
    inst = top[0].instrument
    closes = [b["close"] for b in data[inst]]
    bus.send("股价异动预警", kline_card(inst, name_of(inst), closes,
                                        f"异动预警 {name_of(inst)}（{inst}）",
                                        extra="瞬时单笔大单>1000手，涨跌幅>7%"))

    print("\n" + "=" * 62)
    print("  演示完成。数据已写入:", db_path)
    print("  控制面 API:  cd quantagent && .venv/bin/uvicorn python.api:app --reload")
    print("  实时引擎:    go run ./cmd/quantengine (Go 数据面, <500ms 链路)")
    print("=" * 62)


if __name__ == "__main__":
    main()
