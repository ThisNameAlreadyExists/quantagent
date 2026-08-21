# 部署说明
# 本地:  docker compose up --build
# K8s:   kubectl apply -f k8s/
# 监控:  quantengine 暴露 /metrics (Prometheus 文本格式);
#        安装 ServiceMonitor 需 prometheus-operator。
#
# 生产迁移项 (从本清单到生产):
# 1. SQLite -> PostgreSQL (关系型) + MongoDB (政策原文/向量) + InfluxDB (时序)
# 2. SimBroker -> 券商适配器 (CTP/XTP/恒生), 密钥经 HSM/AES-256
# 3. 双副本选主: Redis/etcd 租约 + 切主后订单对账 (架构文档 §1.3)
# 4. 政策 NLP: 接入 LLM+RAG 后端 + 1000+ 标注评测集, 置信度门禁
