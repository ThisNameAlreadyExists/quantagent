/* 智盈·QuantAgent 控制台 */
"use strict";

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, opts = {}) {
  const r = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data = null;
  try { data = await r.json(); } catch (_) { /* 非JSON */ }
  if (!r.ok) throw new Error((data && (data.detail || data.error)) || `HTTP ${r.status}`);
  return data;
}

function badge(ok, text) {
  return `<span class="badge ${ok ? "ok" : "bad"}">${esc(text)}</span>`;
}
function modeBadge(mode) {
  return mode.includes("sim") ? badge(false, "模拟数据") : badge(true, "真实数据");
}
/* 三级门禁阶段徽标 (生产清单⑤) */
function gateBadge(stage) {
  const ok = stage === "live" || stage === "paper";
  const map = { draft: "待人工review", paper: "模拟盘", live: "实盘", rejected: "已拒绝" };
  return badge(ok, map[stage] || esc(stage || "?"));
}
function gateActions(s) {
  const stage = s.gate_stage || s.status;
  if (stage === "draft") {
    return `<div class="mono" style="margin-top:6px">
      <button onclick="gateReview(${s.id}, true)">批准进模拟盘</button>
      <button onclick="gateReview(${s.id}, false)">驳回</button>
    </div>`;
  }
  if (stage === "paper") {
    return `<div class="mono" style="margin-top:6px">
      <button onclick="gatePromote(${s.id})">提升为实盘</button>
    </div>`;
  }
  return "";
}
async function gateReview(sid, approved) {
  try {
    await api(`/api/strategies/${sid}/review`, { method: "POST", body: { approved, reviewer: "web_console" } });
    loadStrategies();
  } catch (e) { alert("门禁操作失败: " + e.message); }
}
async function gatePromote(sid) {
  try {
    await api(`/api/strategies/${sid}/promote`, { method: "POST", body: { reviewer: "web_console" } });
    loadStrategies();
  } catch (e) { alert("提升失败: " + e.message); }
}

/* ---------- 顶部状态 ---------- */
async function loadStatus() {
  try {
    const eng = await api("/api/engine/status");
    $("#card-engine").innerHTML = eng.reachable
      ? `状态: ${badge(true, "在线")}\n冻结: ${eng.frozen ? badge(true, "是") : badge(false, "否")}\n主备: ${eng.is_leader ? badge(true, "主") : badge(false, "备")}\n净资产: ¥${Number(eng.net_asset).toLocaleString()}`
      : `状态: ${badge(false, "离线")}\n${esc(eng.error || "")}`;
  } catch (e) { $("#card-engine").textContent = e.message; }
  try {
    const gw = await api("/api/gateway/status");
    $("#card-gateway").innerHTML = `券商通道: ${badge(true, gw.broker)} (${esc(gw.provider)})`;
  } catch (e) { $("#card-gateway").innerHTML = `券商网关: ${badge(false, "离线")}`; }
  try {
    const cfg = await api("/api/config/status");
    $("#card-config").innerHTML =
      `券商: ${esc(cfg.broker.provider)}\n数据源: ${esc(cfg.datasource.provider)}` +
      `\nLLM: ${cfg.llm.enabled ? badge(true, "已启用") + " (" + esc(cfg.llm.provider) + ")" : badge(false, "未配置")}` +
      `\n新闻源RSS: ${cfg.newsfeeds.rss_count} 个\n告警webhook: ${cfg.alert_webhook_configured ? badge(true, "已配置") : badge(false, "未配置")}`;
  } catch (e) { $("#card-config").textContent = e.message; }
}

/* ---------- 订单簿 ---------- */
async function loadOrders() {
  try {
    const d = await api("/api/engine/orders");
    const rows = (d.orders || []).map(o => `
      <tr>
        <td>${esc(o.id)}</td><td>${esc(o.strategy_id)}</td>
        <td>${o.side === "BUY" ? badge(true, "买") : badge(false, "卖")}</td>
        <td>${o.quantity}</td><td>${o.price}</td>
        <td>${badge(o.status === "FILLED", o.status)}</td>
        <td>${o.filled_qty}</td><td>${o.avg_fill_px || "-"}</td>
      </tr>`).join("");
    $("#orders-table tbody").innerHTML = rows || `<tr><td colspan="8" class="empty">暂无订单</td></tr>`;
  } catch (e) {
    $("#orders-table tbody").innerHTML = `<tr><td colspan="8" class="empty">引擎离线: ${esc(e.message)}</td></tr>`;
  }
}

/* ---------- canvas 折线图 ---------- */
function drawChart(canvas, labels, values, color = "#2f81f7") {
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 600, h = canvas.height || 160;
  canvas.width = w * dpr; canvas.height = h * dpr;
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);
  if (!values || values.length < 2) {
    ctx.fillStyle = "#8b949e"; ctx.font = "12px monospace";
    ctx.fillText("暂无数据", 12, 20); return;
  }
  const lo = Math.min(...values), hi = Math.max(...values), span = (hi - lo) || 1;
  ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.beginPath();
  values.forEach((v, i) => {
    const x = 8 + (i / (values.length - 1)) * (w - 16);
    const y = h - 10 - ((v - lo) / span) * (h - 24);
    i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
  });
  ctx.stroke();
  ctx.fillStyle = "#8b949e"; ctx.font = "11px monospace";
  if (labels && labels.length) {
    ctx.fillText(String(labels[0]), 8, h - 2);
    ctx.fillText(String(labels[labels.length - 1]), w - 70, h - 2);
  }
  ctx.fillText(`区间 ${lo.toFixed(2)} ~ ${hi.toFixed(2)}`, 8, 12);
}

/* ---------- Tab 切换 ---------- */
$("#tabs").addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (!btn) return;
  document.querySelectorAll(".tabs button").forEach(b => b.classList.remove("active"));
  document.querySelectorAll(".tab").forEach(t => t.classList.remove("active"));
  btn.classList.add("active");
  $(`#tab-${btn.dataset.tab}`).classList.add("active");
  if (btn.dataset.tab === "overview") loadOrders();
  if (btn.dataset.tab === "settings") loadSettings();
});

/* ---------- 总览：下单 / 喂价 ---------- */
$("#signal-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    const d = await api("/api/engine/signal", { method: "POST", body: {
      strategy_id: "web_console", instrument: f.get("instrument"), side: f.get("side"),
      quantity: Number(f.get("quantity")), price: Number(f.get("price")) } });
    $("#signal-result").textContent = `[${d.action}] ${d.order_id || ""} ${d.reason}`;
    loadOrders();
  } catch (err) { $("#signal-result").textContent = "失败: " + err.message; }
});

$("#tick-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    const d = await api("/api/engine/tick", { method: "POST", body: {
      instrument: f.get("instrument"), price: Number(f.get("price")), atr: Number(f.get("atr")) } });
    $("#tick-result").textContent = `喂价完成, 当前持仓 ${d.position}`;
    loadOrders();
  } catch (err) { $("#tick-result").textContent = "失败: " + err.message; }
});
$("#btn-refresh-orders").addEventListener("click", loadOrders);

/* ---------- 策略工厂 ---------- */
$("#btn-guru").addEventListener("click", async () => {
  const box = $("#guru-result");
  box.innerHTML = '<div class="empty">回测中…（真实数据源优先）</div>';
  try {
    const d = await api("/api/strategies/guru", { method: "POST", body: {
      text: $("#guru-text").value, name: $("#guru-name").value || undefined } });
    const m = d.metrics;
    const rules = Object.entries(d.rules || {})
      .filter(([k]) => k !== "notes").map(([k, v]) => `${k}=${JSON.stringify(v)}`).join("  ");
    box.innerHTML = `
      <div class="guru-card">
        <div class="head">${badge(d.gate === "PASS", "门禁 " + d.gate)} ${gateBadge(d.gate_stage || d.status)} ${modeBadge(d.data_mode || "")}</div>
        <div class="mono" style="color:var(--dim)">${esc(d.next_step || d.gate_reason || "")}</div>
        <div class="mono">规则: ${esc(rules || "(无)")}</div>
        <div class="mono" style="margin-top:6px">
          年化 ${(m.annual_return * 100).toFixed(2)}% | 夏普 ${m.sharpe.toFixed(2)} | 最大回撤 ${(m.max_drawdown * 100).toFixed(2)}% |
          胜率 ${(m.win_rate * 100).toFixed(0)}% | 交易 ${m.trade_count} 笔
        </div>
        <pre class="code">${esc(d.code)}</pre>
      </div>`;
    loadStrategies();
  } catch (err) { box.innerHTML = `<div class="empty">失败: ${esc(err.message)}</div>`; }
});

async function loadStrategies() {
  try {
    const d = await api("/api/strategies");
    $("#strategy-list").innerHTML = (d.strategies || []).map(s => `
      <div class="guru-card">
        <div class="head"><b>${esc(s.name)}</b> ${gateBadge(s.gate_stage || s.status)} ${esc(s.source || "")}</div>
        <div class="mono">${s.latest_metrics ? `夏普 ${s.latest_metrics.sharpe?.toFixed(2)} | 回撤 ${(s.latest_metrics.max_drawdown * 100).toFixed(1)}% | 交易 ${s.latest_metrics.trade_count} 笔` : "无回测"}</div>
        ${gateActions(s)}
      </div>`).join("") || '<div class="empty">暂无策略</div>';
  } catch (e) { $("#strategy-list").innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}

$("#btn-top").addEventListener("click", async () => {
  const q = $("#nl-query").value;
  const metric = q.includes("回撤") ? "max_drawdown" : q.includes("收益") ? "annual_return" : "sharpe";
  const months = q.includes("半年") ? 6 : 3;
  const box = $("#top-result");
  try {
    const d = await api(`/api/strategies/top?metric=${metric}&months=${months}`);
    const m = d.metrics;
    box.innerHTML = `
      <div class="guru-card">
        <div class="head"><b>${esc(d.name)}</b>（id=${d.strategy_id}）</div>
        <div class="mono">夏普 ${m.sharpe?.toFixed(2)} | 年化 ${(m.annual_return * 100).toFixed(2)}% | 最大回撤 ${(m.max_drawdown * 100).toFixed(2)}% | 交易 ${m.trade_count} 笔</div>
        <div class="mono">当前持仓: ${d.current_positions.length ? d.current_positions.map(p => `${p.instrument}×${p.quantity}`).join(", ") : "空仓"}</div>
      </div>`;
    drawChart($("#top-chart"), d.drawdown.map(p => p[0]), d.drawdown.map(p => p[1] * 100), "#f85149");
  } catch (err) { box.innerHTML = `<div class="empty">${esc(err.message)}</div>`; }
});

/* ---------- 政策解析 ---------- */
$("#btn-policy").addEventListener("click", async () => {
  const box = $("#policy-result");
  try {
    const d = await api("/api/policies", { method: "POST", body: {
      text: $("#policy-text").value, source: $("#policy-source").value } });
    box.innerHTML = `
      <div class="guru-card">
        <div class="head">情绪 <b>${esc(d.direction)}</b> 评分 <b>${d.sentiment_score}</b>
          ${badge(!d.needs_review, d.needs_review ? "需人工复核" : "可直接使用")}</div>
        <div class="mono">置信度 ${d.confidence} | 板块: ${esc(d.sectors.join(", ") || "-")} | 命中词: ${esc(d.keywords.join(", ") || "-")}</div>
      </div>`;
    loadPolicies();
  } catch (err) { box.innerHTML = `<div class="empty">${esc(err.message)}</div>`; }
});

async function loadPolicies() {
  try {
    const d = await api("/api/policies?limit=10");
    $("#policy-list").innerHTML = (d.policies || []).map(p => `
      <div class="guru-card">
        <div class="head">${badge(p.sentiment > 0, p.direction)} 评分 ${p.sentiment} 置信 ${p.confidence}</div>
        <div class="mono">[${esc(p.source)}] ${esc(p.text.slice(0, 60))}…</div>
        <div class="mono" style="color:var(--dim)">板块: ${esc((p.sectors || []).join(", ") || "-")}</div>
      </div>`).join("") || '<div class="empty">政策库为空</div>';
  } catch (e) { $("#policy-list").innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}

/* ---------- 趋势推荐 ---------- */
$("#btn-recommend").addEventListener("click", async () => {
  const box = $("#recommend-list");
  box.innerHTML = '<div class="empty">计算中…（技术面用当前数据源真实行情）</div>';
  const policies = $("#rec-policies").value.split("\n").map(l => l.trim()).filter(Boolean)
    .map(l => { const [text, source] = l.split("|"); return { text: text.trim(), source: (source || "manual").trim() }; });
  try {
    const d = await api("/api/recommendations", { method: "POST", body: {
      policies, flows: {}, techs: {}, top_k: Number($("#rec-topk").value) || 5 } });
    box.innerHTML = `<div class="mono" style="margin-bottom:8px;color:var(--dim)">数据来源: ${esc(d.data_mode || "")}</div>` +
      (d.top || []).map((r, i) => `
      <div class="rec-card">
        <h4>#${i + 1} ${esc(r.name)}（${esc(r.instrument)}） score=${r.score}</h4>
        <div class="mono">政策 ${r.policy_score} | 资金 ${r.funds_score} | 技术 ${r.tech_score}</div>
        <div class="cot">${esc(r.cot)}</div>
      </div>`).join("") || '<div class="empty">无候选</div>';
  } catch (err) { box.innerHTML = `<div class="empty">${esc(err.message)}</div>`; }
});

/* ---------- 自动打新（新股信息表单化，录入真实数据） ---------- */
function issueRow(issue = {}) {
  return `<tr>
    <td><input value="${esc(issue.code || "")}" placeholder="600000.SH"></td>
    <td><input value="${esc(issue.name || "")}" placeholder="名称"></td>
    <td><select><option ${issue.market === "SH" ? "selected" : ""}>SH</option><option ${issue.market === "SZ" ? "selected" : ""}>SZ</option><option ${issue.market === "BJ" ? "selected" : ""}>BJ</option></select></td>
    <td><input type="number" step="0.01" value="${issue.price || ""}" placeholder="发行价"></td>
    <td><input type="number" value="${issue.top_limit_shares || ""}" placeholder="顶格上限"></td>
    <td><input value="${issue.subscribe_date || ""}" placeholder="2025-06-03"></td>
    <td><input value="${issue.result_date || ""}" placeholder="2025-06-05"></td>
    <td><button class="mini del">删</button></td>
  </tr>`;
}
function initIssuesTable() {
  const tb = $("#issues-table tbody");
  tb.innerHTML = issueRow() + issueRow();
  tb.addEventListener("click", (e) => {
    if (e.target.classList.contains("del")) e.target.closest("tr").remove();
  });
}
function issuesFromTable() {
  return [...document.querySelectorAll("#issues-table tbody tr")].map(tr => {
    const [code, name, market, price, top, sd, rd] = tr.querySelectorAll("input, select");
    return { code: code.value, name: name.value, market: market.value,
             price: Number(price.value), top_limit_shares: Number(top.value),
             subscribe_date: sd.value, result_date: rd.value };
  }).filter(i => i.code && i.name && i.price > 0);
}
$("#btn-issue-add").addEventListener("click", () =>
  $("#issues-table tbody").insertAdjacentHTML("beforeend", issueRow()));
$("#btn-issue-sample").addEventListener("click", () => {
  $("#issues-table tbody").innerHTML =
    issueRow({ code: "688001.SH", name: "示例科技", market: "SH", price: 23.5, top_limit_shares: 20000, subscribe_date: "2025-06-03", result_date: "2025-06-05" }) +
    issueRow({ code: "301001.SZ", name: "示例医药", market: "SZ", price: 18.0, top_limit_shares: 15000, subscribe_date: "2025-06-03", result_date: "2025-06-05" });
});

$("#btn-ipo-quota").addEventListener("click", async () => {
  const issues = issuesFromTable();
  if (!issues.length) { $("#ipo-quota").innerHTML = '<div class="empty">请先录入新股信息</div>'; return; }
  try {
    const d = await api("/api/ipo/quota", { method: "POST", body: {
      avg_mv_sh: Number($("#ipo-mv-sh").value), avg_mv_sz: Number($("#ipo-mv-sz").value), issues } });
    $("#ipo-quota").innerHTML = `<table><thead><tr><th>新股</th><th>市场</th><th>价格</th><th>顶格上限</th><th>可申购额度</th><th>冻结资金</th></tr></thead><tbody>
      ${d.quotas.map(q => `<tr><td>${esc(q.issue_name)}</td><td>${q.market}</td><td>${q.price}</td><td>${q.top_limit_shares}</td><td><b>${q.quota_shares}</b></td><td>¥${(q.quota_shares * q.price).toLocaleString()}</td></tr>`).join("")}
      </tbody></table>`;
  } catch (err) { $("#ipo-quota").innerHTML = `<div class="empty">${esc(err.message)}</div>`; }
});

$("#btn-ipo-subscribe").addEventListener("click", async () => {
  const issues = issuesFromTable();
  if (!issues.length) { $("#ipo-result").textContent = "请先录入新股信息"; return; }
  try {
    const d = await api("/api/ipo/subscribe", { method: "POST", body: {
      date: issues[0].subscribe_date, avg_mv_sh: Number($("#ipo-mv-sh").value),
      avg_mv_sz: Number($("#ipo-mv-sz").value), issues,
      mode: "remind", available_cash: 500000 } });
    $("#ipo-result").textContent = `已提交 ${d.subscriptions.length} 笔顶格申购`;
    loadSubscriptions();
  } catch (err) { $("#ipo-result").textContent = "失败: " + err.message; }
});

$("#btn-ipo-payment").addEventListener("click", async () => {
  try {
    const d = await api("/api/ipo/payment", { method: "POST", body: {
      date: "2025-06-05", available_cash: 500000 } });
    $("#ipo-result").innerHTML = (d.alerts || []).map(a => `<div class="mono">${esc(a.message)}</div>`).join("") || "暂无到期缴款";
  } catch (err) { $("#ipo-result").textContent = "失败: " + err.message; }
});

async function loadSubscriptions() {
  try {
    const d = await api("/api/ipo/subscriptions");
    $("#ipo-list").innerHTML = (d.subscriptions || []).map(s => `
      <div class="guru-card"><div class="head">${esc(s.issue_name)} ${badge(s.status !== "MISSED", s.status)}</div>
      <div class="mono">${s.requested_shares} 股 @ ${s.price} | T:${esc(s.subscribe_date)} T+2:${esc(s.result_date)}</div></div>`).join("")
      || '<div class="empty">暂无申购记录</div>';
  } catch (e) { $("#ipo-list").innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}

/* ---------- 告警 ---------- */
$("#btn-alert").addEventListener("click", async () => {
  try {
    const d = await api("/api/alerts/test", { method: "POST", body: {
      title: $("#alert-title").value,
      markdown: `**${esc($("#alert-title").value)}**\n标的：长电科技（600584.SH）  涨跌：+6.8%\n\`\`\`▁▂▃▄▅▆▇█\`\`\`` } });
    $("#alert-result").textContent = d.sent ? "已发送（控制台输出 + webhook）" : "发送结果: " + JSON.stringify(d.results);
  } catch (err) { $("#alert-result").textContent = "失败: " + err.message; }
});

/* ---------- 系统配置（LLM / 券商 / 数据源） ---------- */
const BROKER_PARAM_FIELDS = {
  sim: [],
  qmt: [["path", "QMT 安装路径"], ["account_id", "资金账号"]],
  ptrade: [["host", "网关地址"], ["port", "端口"], ["username", "用户名"], ["password_env", "密码环境变量"]],
  xtp: [["api_env", "凭据环境变量"], ["ip", "柜台IP"], ["port", "端口"]],
};
const DS_PARAM_FIELDS = {
  sim: [],
  tushare: [["token", "Tushare Token（tushare.pro 注册获取）"]],
  akshare: [],
  wind: [["api_env", "授权环境变量(默认 WIND_KEY)"]],
  ifind: [["api_env", "授权环境变量(默认 IFIND_KEY)"]],
  qmt: [["path", "QMT 安装路径"]],
};

function fillSelect(sel, values, current) {
  sel.innerHTML = values.map(v => `<option ${v === current ? "selected" : ""}>${esc(v)}</option>`).join("");
}

function renderParams(container, fields, values) {
  container.innerHTML = fields.map(([k, label]) => `
    <div class="row"><label>${esc(label)} <input data-key="${k}" value="${esc(values[k] ?? "")}" style="flex:2"></label></div>`
  ).join("") || '<div class="empty">该通道无需额外参数</div>';
}
function collectParams(container) {
  const out = {};
  container.querySelectorAll("input[data-key]").forEach(i => { out[i.dataset.key] = i.value; });
  return out;
}

async function loadSettings() {
  try {
    const s = await api("/api/settings");
    // 状态卡
    $("#cfg-llm-card").innerHTML = s.llm.enabled ? `已启用 ${badge(true, s.llm.provider || "")}\n${esc(s.llm.base_url)} / ${esc(s.llm.model)}` : `未启用 ${badge(false, "")}`;
    $("#cfg-broker-card").innerHTML = `当前: ${esc(s.broker.provider)} ${s.broker.ready ? badge(true, "就绪") : badge(false, "未就绪")}\n${esc(s.broker.error || "")}`;
    $("#cfg-ds-card").innerHTML = `当前: ${esc(s.datasource.provider)} ${s.datasource.mode.includes("真实") ? badge(true, "真实数据") : badge(false, "模拟数据")}`;
    // LLM 表单
    $("#set-llm-url").value = s.llm.base_url;
    $("#set-llm-model").value = s.llm.model;
    $("#llm-status").textContent = s.llm.enabled ? `已启用 (${s.llm.provider})，密钥已设置` : "未启用（配置后启用双通道政策解析）";
    // 券商表单
    fillSelect($("#set-broker-provider"), s.broker.supported, s.broker.provider);
    renderParams($("#broker-params"), BROKER_PARAM_FIELDS[s.broker.provider] || [], s.broker.params);
    $("#broker-status").textContent = s.broker.ready ? `就绪 (${s.broker.provider})` : `未就绪: ${s.broker.error || "凭据缺失"}`;
    // 数据源表单
    fillSelect($("#set-ds-provider"), s.datasource.supported, s.datasource.provider);
    renderParams($("#ds-params"), DS_PARAM_FIELDS[s.datasource.provider] || [], s.datasource.params);
    $("#ds-status").textContent = s.datasource.mode;
  } catch (e) { /* 静默 */ }
}

$("#set-broker-provider").addEventListener("change", (e) => {
  renderParams($("#broker-params"), BROKER_PARAM_FIELDS[e.target.value] || [], {});
});
$("#set-ds-provider").addEventListener("change", (e) => {
  renderParams($("#ds-params"), DS_PARAM_FIELDS[e.target.value] || [], {});
});

$("#btn-llm-save").addEventListener("click", async () => {
  try {
    const d = await api("/api/settings/llm", { method: "PUT", body: {
      base_url: $("#set-llm-url").value.trim(), model: $("#set-llm-model").value.trim(),
      api_key: $("#set-llm-key").value.trim() } });
    $("#llm-status").textContent = d.enabled ? `已保存并启用 (${d.model})` : "已保存（未设密钥，保持规则基线）";
    loadStatus();
  } catch (err) { $("#llm-status").textContent = "失败: " + err.message; }
});

$("#btn-llm-test").addEventListener("click", async () => {
  $("#llm-status").textContent = "测试中…";
  try {
    const d = await api("/api/settings/test/llm", { method: "POST", body: {
      base_url: $("#set-llm-url").value.trim(), model: $("#set-llm-model").value.trim(),
      api_key: $("#set-llm-key").value.trim() } });
    $("#llm-status").textContent = d.ok ? `连通 OK (${d.provider})` : `失败: ${d.error}`;
  } catch (err) { $("#llm-status").textContent = "失败: " + err.message; }
});

$("#btn-broker-save").addEventListener("click", async () => {
  try {
    const d = await api("/api/settings/broker", { method: "PUT", body: {
      provider: $("#set-broker-provider").value, params: collectParams($("#broker-params")) } });
    let msg = `已保存 (${d.provider})，就绪: ${d.ready ? "是" : "否"}`;
    if (d.error) msg += `\n${d.error}`;
    // 通知网关热重载
    try { await api("/api/gateway/reload", { method: "POST" }); msg += "\n网关已热重载"; }
    catch (e2) { msg += `\n网关重载失败: ${e2.message}`; }
    $("#broker-status").textContent = msg;
    loadStatus();
  } catch (err) { $("#broker-status").textContent = "失败: " + err.message; }
});

$("#btn-ds-save").addEventListener("click", async () => {
  try {
    const d = await api("/api/settings/datasource", { method: "PUT", body: {
      provider: $("#set-ds-provider").value, params: collectParams($("#ds-params")) } });
    $("#ds-status").textContent = `已保存并生效 (${d.provider}) ${d.mode}`;
    loadStatus();
  } catch (err) { $("#ds-status").textContent = "失败: " + err.message; }
});

$("#btn-ds-preview").addEventListener("click", async () => {
  const inst = $("#ds-preview-inst").value.trim() || "600519.SH";
  const days = Number($("#ds-preview-days").value) || 60;
  $("#ds-preview-info").textContent = "拉取中…";
  try {
    const d = await api(`/api/datasource/preview?instrument=${encodeURIComponent(inst)}&days=${days}`);
    const closes = d.bars.map(b => b.close);
    drawChart($("#ds-chart"), d.bars.map(b => b.date), closes, d.mode.includes("真实") ? "#3fb950" : "#d29922");
    const s = d.summary;
    $("#ds-preview-info").textContent =
      `数据源: ${d.provider} | ${d.mode} | ${inst} | ${s.days} 日 | 最新 ${s.latest_close} | 区间 ${s.range}`;
  } catch (err) { $("#ds-preview-info").textContent = "失败: " + err.message; }
});

/* ---------- 初始化 ---------- */
initIssuesTable();
loadStatus();
loadOrders();
loadStrategies();
loadPolicies();
loadSubscriptions();
loadSettings();
setInterval(loadStatus, 10000);
setInterval(loadOrders, 10000);
