# 智盈·QuantAgent — 一体化量化投研交易系统

生产级量化交易系统的可运行实现。**风控第一**：所有交易必经风控闸门；
**管控分离**：Go 数据面（<500ms 实时链路）+ Python 管控面（策略/NLP/打新/查询）。

```
┌─────────────────────────── 管控面 Python/FastAPI ───────────────────────────┐
│ 策略工厂(大佬解析)  政策NLP(规则基线+LLM接口)  趋势推荐Top5  自动打新  告警   │
│ 回测引擎(夏普/回撤)  SQLite存储(生产→PostgreSQL)                              │
└───────────────┬──────────────────────────────────────────────────────────────┘
                │ HTTP
┌───────────────▼────────────────────── 数据面 Go ─────────────────────────────┐
│ quantengine: 信号 → 风控闸(熔断/仓位/撤单率) → OMS(幂等状态机) → 券商 → 成交  │
│ 动态止盈止损(硬止损/移动止盈/ATR)   /metrics Prometheus                       │
└───────────────────────────────────────────────────────────────────────────────┘
```

## 快速开始

```bash
# 依赖: Go 1.22+ (本机在 .tools/go), Python 3.11+ (本机 venv 在 .venv)

# 1) 全量测试（回归）
.tools/go/bin/go test ./...            # Go 30 个测试 (risk+oms+engine)
.venv/bin/python -m unittest discover -s python -v   # Python 87 个测试

# 2) 端到端演示（合成行情 -> 政策 -> 金股池 -> 打新 -> 大佬策略 -> 告警卡片）
.venv/bin/python python/demo.py

# 3) 实时引擎 (Go 数据面, HTTP 服务)
.tools/go/bin/go run ./cmd/quantengine   # :8080  /health /metrics /signal /tick ...

# 4) 控制面 API (FastAPI) + Web 控制台
.venv/bin/uvicorn --app-dir python api:app --reload --port 8000
#     Web 控制台: http://localhost:8000/  (总览/策略工厂/政策/推荐/打新/告警/系统配置)
#     Swagger:    http://localhost:8000/docs
#     系统配置页: LLM/券商/数据源可视化配置，保存后持久化(db)并热生效；
#                 数据源可"数据预览"验证真实K线（tushare 等配置 token 后即为真实数据）

# 4b) 券商网关（Go 引擎经 HTTP 对接真实券商适配器）
.venv/bin/uvicorn --app-dir python gateway:app --port 9000
#     然后 Go 引擎走网关: BROKER=http HTTP_GATEWAY_URL=http://127.0.0.1:9000 go run ./cmd/quantengine

# 5) LLM 服务（可选，OpenAI 兼容，见 docs/接入选型建议.md）
export LLM_BASE_URL=https://api.deepseek.com/v1 LLM_API_KEY=sk-xxx LLM_MODEL=deepseek-chat

# 6) 容器部署
docker compose up --build              # 本地一键
kubectl apply -f k8s/                  # K8s (namespace quantagent)
```

> Go 工具链与 venv 均已随仓库落地：`quantagent/.tools/go`、`quantagent/.venv`。
> 券商/数据源/LLM 选型详见 [`docs/接入选型建议.md`](docs/接入选型建议.md)。

## 目录结构

```
quantagent/
├── risk/               Go 实时风控闸: 熔断(-3%全局/-1.5%策略) 单票10% 行业30%
│                      撤单率5%红线 下单平滑(50ms+抖动) 动态止盈止损三层
├── oms/                Go 订单状态机: NEW→SUBMITTED→PARTIAL→FILLED/…
│                      幂等键防重复下单  SimBroker 确定性模拟成交
│                      reconcile.go: 主备订单对账（生产迁移清单③）
├── engine/             Go 交易循环: 信号→风控→OMS→成交→持仓/盈亏→日结
│                      SetActive: standby 闸门（非主副本拒绝交易）
├── leadership/         Go 主备选主（生产迁移清单③）: Redis 租约(原生RESP)/Memory
│                      心跳续约/故障接管 LeaderElector
├── marketdata/         Go Level-2 行情网关（生产迁移清单⑥）: Tick(逐笔/十档/快照)
│                      Feed 接口/Gateway 去重+乱序+延迟测量/SimFeed
├── cmd/quantengine/    Go HTTP 服务: /health /metrics /orders /signal /tick
│                      /leader /reconcile（主备与对账端点）
├── python/
│   ├── risk.py         风控闸 Python 同构版（回测/仿真用，与 Go 1:1）
│   ├── indicators.py   纯 Python MACD/KDJ/ATR/SMA/EMA（零依赖）
│   ├── backtest.py     事件驱动回测引擎 + 夏普/索提诺/回撤/胜率
│   ├── policy.py       政策NLP: 规则基线(可解释) + LLM 接口 + 时间衰减
│   ├── policy_rag.py   政策 RAG 检索（中文bigram+idf / Mongo $text）（清单④）
│   ├── policy_eval.py  标注评测集 + >85% 准确率门禁（清单④）
│   ├── recommender.py  趋势推荐: score=0.4政策+0.35资金+0.25技术 + CoT
│   ├── ipo.py          自动打新: T-2市值配售/顶格申购/T+2缴款/弃购惩罚
│   ├── strategy_factory.py  大佬策略解析 + StrategyGate 三级门禁（清单⑤）
│   ├── alerts.py       企微/飞书 webhook + ASCII K线卡片
│   ├── db.py           SQLite/PostgreSQL 双方言关系存储 + create_store（清单②）
│   ├── storage.py      MongoDB 政策全文 + InfluxDB 时序适配器（清单②）
│   ├── secrets_store.py AES-256-GCM 凭据密文库（清单①）
│   ├── brokers/        券商适配器: sim/qmt(迅投)/ptrade(恒生)/xtp(中泰/奇点)
│   │                  credentials.py: 凭据三级解析 params→密文库→env（清单①）
│   ├── datasources/    数据源适配器: sim/tushare/akshare/wind/ifind/qmt + 工厂
│   ├── newsfeeds.py    政策新闻源: RSS(三大报/政府官网) + 财联社API预留
│   ├── gateway.py      券商网关服务(REST): 供 Go 引擎经 HTTP 对接真实券商
│   ├── config.py       统一配置加载(config/system.json + 环境变量覆盖)
│   ├── api.py          FastAPI 控制面（含门禁/评测/搜索/密文库脱敏端点）
│   └── demo.py         端到端演示
├── config/system.json  券商/数据源/LLM/新闻源配置（可切换 provider）
├── data/policy_eval_samples.json  政策情绪标注评测集（种子24条，生产扩至≥1000）
├── k8s/                部署清单 (Deployment/Service/HPA/ServiceMonitor)
├── Dockerfile.engine   Go 数据面镜像 (多阶段)
├── Dockerfile.api      Python 管控面镜像
└── docker-compose.yml  本地一键部署
```

## 券商与数据源：可配置，支持主流

统一配置入口 [`config/system.json`](config/system.json)（环境变量覆盖，密钥走 env）。

| 类别 | provider | 说明 |
|---|---|---|
| 券商 | `sim` | 模拟/纸面（默认，离线可测） |
| | `qmt` | 迅投 QMT（xtquant，行情+交易一体） |
| | `ptrade` | 恒生 PTrade（券商托管平台） |
| | `xtp` | 中泰 XTP / 华鑫奇点类极速柜台 |
| | `http` | Go 引擎经 HTTP 对接 `python/gateway.py` 暴露的任意券商 |
| 数据源 | `sim` | 合成行情（默认，离线可测） |
| | `tushare` | Tushare Pro（真实 HTTP，需 TUSHARE_TOKEN） |
| | `akshare` | 免费（开发/原型用，接口不稳定） |
| | `wind` / `ifind` | 机构级（需采购授权 + WindPy/iFinDPy） |
| | `qmt` | xtquant 本地行情（Level-2 需订阅） |
| 政策新闻 | `rss` | 三大报/政府官网 RSS（免费）+ 财联社 API 预留 |

```bash
# 切换券商/数据源（改 config/system.json 或环境变量）
export BROKER_PROVIDER=qmt DATASOURCE_PROVIDER=tushare
# 真实券商: 起网关 -> Go 引擎走 HTTP
.venv/bin/uvicorn --app-dir python gateway:app --port 9000
BROKER=http HTTP_GATEWAY_URL=http://127.0.0.1:9000 go run ./cmd/quantengine
# 查看当前配置
curl http://127.0.0.1:8000/api/config/status
```

## 核心红线（`risk.DefaultConfig` / Python `Config`）

| 项 | 阈值 | 说明 |
|---|---|---|
| 全局熔断 | 当日亏损 ≤ -3% | 冻结全部交易，仅手动解锁（双人复核） |
| 策略熔断 | 单策略 ≤ -1.5% | 冻结该策略 |
| 单票仓位 | ≤ 10% 净资产 | 超限拒绝 |
| 行业集中度 | ≤ 30% 净资产 | 超限拒绝 |
| 撤单率 | 5% 红线（60s 滑窗） | 交易所高频认定线 50%，内部严 10 倍 |
| 下单平滑 | 最小间隔 50ms + ≤40% 抖动 | 强平单（risk.stop）绕过平滑立即执行 |
| 硬止损 | -5% 预警 / -8% 强平 | 强平连续失败 3 次 → 全局熔断 |
| 移动止盈 | 浮盈 ≥8% 启动，回撤 5% 离场，只上移 | |
| ATR 止损 | 3×ATR 跌破成本 | 防急跌滑点 |

## 需求落地对照（架构文档 → 实现）

| 架构需求 | 实现位置 | 状态 |
|---|---|---|
| 实时风控闸 / 动态止盈止损 | `risk/`（Go）+ `python/risk.py` | ✅ 测试通过 |
| 订单状态机 / 幂等 / 主备订单对账基础 | `oms/` | ✅ 测试通过 |
| 交易循环 / 日结 PnL 反馈风控 | `engine/` | ✅ 测试通过 |
| Prometheus 指标 | `cmd/quantengine` `/metrics` | ✅ 冒烟通过 |
| 政策 NLP（情绪评分/板块/置信度/衰减） | `python/policy.py` | ✅ 规则基线 + LLM 双通道（可配置） |
| 政策 NLP RAG 检索 + 标注评测集/85% 门禁 | `python/policy_rag.py` + `python/policy_eval.py` + `data/policy_eval_samples.json` | ✅ `/api/policy/eval/status`、`/api/policies` 返回 rag_snippets |
| LLM 服务自定义（OpenAI 兼容任何 provider） | `python/llm_client.py` + `python/config.py` | ✅ 分歧>0.3 自动人工复核；宕机降级 |
| 趋势推荐 Top5 + 思维链 | `python/recommender.py` | ✅ |
| 自动打新（额度/申购/缴款/弃购惩罚） | `python/ipo.py` | ✅ |
| 大佬策略解析 → 代码 → 沙箱回测 → 三级门禁 | `python/strategy_factory.py` + `python/test_gate.py` | ✅ 沙箱 → 人工review → 模拟盘≥5日 → 实盘 |
| 策略查询（夏普 Top + 回撤曲线 + 持仓） | `python/api.py` `/api/strategies/top` | ✅ |
| 企微/飞书告警卡片 | `python/alerts.py` | ✅（webhook 可配） |
| 券商可配置（sim/qmt/ptrade/xtp/http 网关） | `python/brokers/` + `python/gateway.py` + Go `oms.HTTPBroker` | ✅ 工厂+网关，实盘凭据就位即用 |
| 凭据 AES-256-GCM 加密存储（不落明文） | `python/secrets_store.py` + `python/brokers/credentials.py` | ✅ 三级解析 params→密文库→env；`/api/secrets/mask` 脱敏视图 |
| 数据源可配置（sim/tushare/akshare/wind/ifind/qmt） | `python/datasources/` | ✅ 工厂+真实 HTTP(Tushare)，其余凭据就位即用 |
| 政策新闻源（RSS/财联社预留） | `python/newsfeeds.py` | ✅ RSS 解析测试通过 |
| 统一配置（JSON + env 覆盖） | `config/system.json` + `python/config.py` | ✅ 环境变量 > 配置 > 默认 |
| 数据库（SQLite/PostgreSQL 双方言 + Mongo + Influx） | `python/db.py` + `python/storage.py` | ✅ `QUANTAGENT_DB_DSN`/`QUANTAGENT_MONGO_URI`/`QUANTAGENT_INFLUX_*` 就位即用 |
| 主备选主 + 订单对账 + standby 闸门 | `leadership/`（Go）+ `oms/reconcile.go` + engine `SetActive` | ✅ `GET /leader`、`GET /reconcile`；Redis 租约/Memory 双后端 |
| Level-2 行情网关（逐笔/十档/去重/延迟） | `marketdata/`（Go） | ✅ Feed 接口 + Gateway 去重+延迟测量 + SimFeed |
| Docker/K8s 部署 | `Dockerfile.*` `docker-compose.yml` `k8s/` | ✅ |

## 生产迁移清单（从可运行系统到生产）

> 状态：✅ = 已落地（含测试）；➖ = 需外部凭据/硬件就位即用。

1. **券商对接**：✅ 已落地——`oms.Broker` 契约不变；凭据走 AES-256-GCM 密文库
   （`python/secrets_store.py`，主密钥 env/文件 0600，篡改检测），
   适配器三级解析 params→密文库→`BROKER_*` 环境变量（`python/brokers/credentials.py`）；
   配置页保存密码自动加密入库不回显。XTP/QMT/PTrade SDK 凭据就位即用（➖ SDK 需申请）。
2. **数据库**：✅ 已落地——`db.py` 重构为双方言关系存储
   （SQLite 默认 / `QUANTAGENT_DB_DSN=postgres://` → PostgreSQL，ON CONFLICT/JSONB/`->>` 方言层）；
   MongoDB 政策全文存储 + InfluxDB 时序适配器（`python/storage.py`，
   `QUANTAGENT_MONGO_URI` / `QUANTAGENT_INFLUX_*` 就位即用，驱动缺失清晰报错）。
3. **主备切换**：✅ 已落地——`leadership/`（Go）：Redis 租约选主（原生 RESP，零依赖）
   + 心跳续约 + 故障接管；`oms.Reconciler` 订单对账（幂等键防重复下单，
   Missing/Foreign/Diverged/ADOPT_BROKER）；引擎 standby 闸门——非主副本拒绝新交易；
   端点 `GET /leader`、`GET /reconcile`。`REDIS_ADDR` 未设置时单节点恒主。
4. **LLM 政策解析**：✅ 已落地——RAG 检索（`python/policy_rag.py`，中文 bigram+idf，
   Mongo $text 优先）；标注评测集与准确率门禁（`python/policy_eval.py` + `data/policy_eval_samples.json`，
   >85% 门槛，`GET /api/policy/eval/status`）；`/api/policies` 返回 rag_snippets（可审计）。
   ⚠️ 生产须将标注集扩充至 ≥1000 条正负平衡样本（种子 24 条已随库落地），LLM 通道按季度重测。
5. **策略门禁**：✅ 已落地（`StrategyGate`，`POST /api/strategies/{id}/review|promote` + `GET .../gate`）：
   沙箱回测 → **人工 code review** → **模拟盘 ≥5 日** → **实盘**；draft/paper/live/rejected 状态机，
   非法迁移拒绝，`force` 提升仅限双人复核兜底；旧库自动迁移（active→live）。
6. **行情源**：✅ 已落地——`marketdata/`（Go）：逐笔/十档/快照 Tick 类型、
   Feed 接口（对齐 XTP XtQuant 形态）、Gateway 去重（按 instrument+seq）+ 乱序计数 +
   源→网关延迟测量（<500ms 预算观测点）；SimFeed 确定性合成流（离线测试/开发），
   生产实现只需替换 Feed（➖ Level-2 订阅权限需向券商申请）。
