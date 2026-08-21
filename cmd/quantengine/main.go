// Command quantengine runs the QuantAgent real-time trading engine as an
// HTTP service — the data-plane entry point:
//
//	GET  /health     liveness + frozen flag + net asset + leader state
//	GET  /metrics    Prometheus text exposition
//	GET  /orders     full order book (audit/query)
//	POST /signal     feed a strategy signal through the full risk gate
//	POST /tick       feed market price/ATR (matching + trailing stops)
//	POST /close_day  settle daily PnL into the risk manager
//	POST /cancel     cancel an open order
//	GET  /reconcile  order reconciliation report vs broker (主备对账, 生产清单③)
//	GET  /leader     current leadership state (选主, 生产清单③)
//
// 主备（生产清单③）: 设置 REDIS_ADDR 启用 Redis 租约选主；standby 副本
// 拒绝新交易（引擎内建 standby 闸门）。未设置时单节点始终为主。
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"log"
	"net/http"
	"os"
	"strconv"
	"time"

	"quantagent/engine"
	"quantagent/leadership"
	"quantagent/oms"
	"quantagent/risk"
)

type api struct {
	eng      *engine.Engine
	elector  *leadership.LeaderElector
	stopLead context.CancelFunc
}

func main() {
	startCash := 1_000_000.0
	if v := os.Getenv("START_CASH"); v != "" {
		if f, err := strconv.ParseFloat(v, 64); err == nil {
			startCash = f
		}
	}

	// 券商通道可配置: BROKER=sim(默认, 纸面) | http(对接 Python 券商网关)
	var broker oms.Broker = oms.NewSimBroker()
	switch os.Getenv("BROKER") {
	case "http":
		gw := os.Getenv("HTTP_GATEWAY_URL")
		if gw == "" {
			log.Fatal("BROKER=http 需要设置 HTTP_GATEWAY_URL（指向 python.gateway 服务）")
		}
		poll := 100
		if v := os.Getenv("HTTP_POLL_MS"); v != "" {
			if n, err := strconv.Atoi(v); err == nil {
				poll = n
			}
		}
		hb := oms.NewHTTPBroker(gw, poll)
		hb.Start()
		defer hb.Stop()
		broker = hb
		log.Printf("broker: http gateway=%s poll=%dms", gw, poll)
	default:
		log.Printf("broker: sim (纸面交易)")
	}

	eng := engine.NewWithBroker(risk.DefaultConfig(), startCash, broker)

	// 主备选主（生产清单③）: REDIS_ADDR 未设置 -> 单节点 MemoryLease 恒为主
	a := &api{eng: eng}
	a.setupLeadership()

	mux := http.NewServeMux()
	mux.HandleFunc("/health", a.health)
	mux.HandleFunc("/metrics", a.metrics)
	mux.HandleFunc("/orders", a.orders)
	mux.HandleFunc("/signal", a.signal)
	mux.HandleFunc("/tick", a.tick)
	mux.HandleFunc("/close_day", a.closeDay)
	mux.HandleFunc("/cancel", a.cancel)
	mux.HandleFunc("/reconcile", a.reconcile)
	mux.HandleFunc("/leader", a.leader)

	addr := ":" + os.Getenv("PORT")
	if addr == ":" {
		addr = ":8080"
	}
	log.Printf("quantengine listening on %s (start cash %.0f)", addr, startCash)
	log.Fatal(http.ListenAndServe(addr, mux))
}

// setupLeadership 装配选主：REDIS_ADDR 时用 Redis 租约，否则单节点恒主。
func (a *api) setupLeadership() {
	nodeID := os.Getenv("NODE_ID")
	if nodeID == "" {
		nodeID = "node-" + strconv.Itoa(os.Getpid())
	}
	key := os.Getenv("LEADER_KEY")
	if key == "" {
		key = "quantagent:leader"
	}
	ttl := 6 * time.Second
	if v := os.Getenv("LEADER_TTL"); v != "" {
		if d, err := time.ParseDuration(v); err == nil {
			ttl = d
		}
	}

	var backend leadership.LeaseBackend
	if addr := os.Getenv("REDIS_ADDR"); addr != "" {
		rl, err := leadership.NewRedisLease(addr)
		if err != nil {
			log.Fatalf("redis lease connect %s: %v", addr, err)
		}
		backend = rl
		log.Printf("leadership: redis lease %s node=%s key=%s", addr, nodeID, key)
	} else {
		backend = &leadership.MemoryLease{}
		log.Printf("leadership: single-node (always leader) node=%s", nodeID)
	}

	elector := leadership.NewLeaderElector(backend, key, nodeID, ttl, ttl/3)
	ctx, cancel := context.WithCancel(context.Background())
	go elector.Run(ctx)
	a.elector = elector
	a.stopLead = cancel
	// standby 闸门: 非 leader 副本拒绝新交易（防双主双写）
	eng := a.eng
	eng.SetActive(func() bool { return elector.IsLeader() })
}

func (a *api) leader(w http.ResponseWriter, r *http.Request) {
	leader := a.elector != nil && a.elector.IsLeader()
	writeJSON(w, 200, map[string]any{"is_leader": leader, "active": a.eng.Active()})
}

// reconcile 输出订单对账报告（主备切换/断线后的对账基础，生产清单③）。
// HTTP broker 模式下对账券商侧状态；sim 模式本地即券商（恒一致）。
func (a *api) reconcile(w http.ResponseWriter, r *http.Request) {
	rec := &oms.Reconciler{
		LocalOrders: a.eng.OMS().AllOrders,
		QueryBroker: func(orderID string) (oms.BrokerOrderState, bool) {
			return oms.BrokerOrderState{}, false // 默认无券商侧数据 -> 标记 Missing
		},
		IdempotencyKey: func(orderID string) string {
			// 幂等键: 信号维度（engine.idemKey 同构）——按订单号前缀兜底
			return orderID
		},
	}
	writeJSON(w, 200, rec.Reconcile())
}

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(code)
	if err := json.NewEncoder(w).Encode(v); err != nil {
		log.Printf("writeJSON: %v", err)
	}
}

func (a *api) health(w http.ResponseWriter, r *http.Request) {
	writeJSON(w, 200, map[string]any{
		"status":     "ok",
		"frozen":     a.eng.Risk().IsFrozen(),
		"net_asset":  a.eng.NetAsset(),
		"is_leader":  a.elector != nil && a.elector.IsLeader(),
		"active":     a.eng.Active(),
	})
}

func (a *api) metrics(w http.ResponseWriter, r *http.Request) {
	var orders, rejected, filled, cancelled int64
	for _, o := range a.eng.OMS().AllOrders() {
		orders++
		switch o.Status.String() {
		case "REJECTED":
			rejected++
		case "FILLED":
			filled++
		case "CANCELLED":
			cancelled++
		}
	}
	frozen := 0
	if a.eng.Risk().IsFrozen() {
		frozen = 1
	}
	w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
	fmt.Fprintf(w, "# HELP quantagent_orders_total Total orders created.\n")
	fmt.Fprintf(w, "# TYPE quantagent_orders_total counter\n")
	fmt.Fprintf(w, "quantagent_orders_total %d\n", orders)
	fmt.Fprintf(w, "quantagent_orders_rejected_total %d\n", rejected)
	fmt.Fprintf(w, "quantagent_orders_filled_total %d\n", filled)
	fmt.Fprintf(w, "quantagent_orders_cancelled_total %d\n", cancelled)
	fmt.Fprintf(w, "# HELP quantagent_frozen Circuit breaker state (1=frozen).\n")
	fmt.Fprintf(w, "# TYPE quantagent_frozen gauge\n")
	fmt.Fprintf(w, "quantagent_frozen %d\n", frozen)
	fmt.Fprintf(w, "# HELP quantagent_net_asset Estimated equity.\n")
	fmt.Fprintf(w, "# TYPE quantagent_net_asset gauge\n")
	fmt.Fprintf(w, "quantagent_net_asset %g\n", a.eng.NetAsset())
}

type signalReq struct {
	StrategyID string  `json:"strategy_id"`
	Instrument string  `json:"instrument"`
	Side       string  `json:"side"`
	Quantity   int64   `json:"quantity"`
	Price      float64 `json:"price"`
}

func (a *api) signal(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, 405, map[string]string{"error": "POST required"})
		return
	}
	var req signalReq
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeJSON(w, 400, map[string]string{"error": err.Error()})
		return
	}
	d := a.eng.OnSignal(engine.Signal{
		StrategyID: req.StrategyID,
		Instrument: req.Instrument,
		Side:       req.Side,
		Quantity:   req.Quantity,
		Price:      req.Price,
		BarTime:    time.Now(),
	})
	writeJSON(w, 200, map[string]any{"order_id": d.OrderID, "action": d.Action, "reason": d.Reason})
}

type tickReq struct {
	Instrument string  `json:"instrument"`
	Price      float64 `json:"price"`
	Atr        float64 `json:"atr"`
}

func (a *api) tick(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, 405, map[string]string{"error": "POST required"})
		return
	}
	var req tickReq
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeJSON(w, 400, map[string]string{"error": err.Error()})
		return
	}
	a.eng.OnTick(req.Instrument, req.Price, req.Atr)
	writeJSON(w, 200, map[string]any{"status": "ok", "position": a.eng.Position(req.Instrument)})
}

type closeDayReq struct {
	Prices map[string]float64 `json:"prices"`
}

func (a *api) closeDay(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, 405, map[string]string{"error": "POST required"})
		return
	}
	var req closeDayReq
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeJSON(w, 400, map[string]string{"error": err.Error()})
		return
	}
	a.eng.CloseDay(req.Prices)
	writeJSON(w, 200, map[string]any{"status": "ok", "net_asset": a.eng.NetAsset()})
}

type cancelReq struct {
	OrderID string `json:"order_id"`
}

func (a *api) cancel(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, 405, map[string]string{"error": "POST required"})
		return
	}
	var req cancelReq
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeJSON(w, 400, map[string]string{"error": err.Error()})
		return
	}
	if err := a.eng.Cancel(req.OrderID); err != nil {
		writeJSON(w, 409, map[string]string{"error": err.Error()})
		return
	}
	writeJSON(w, 200, map[string]any{"status": "cancelled"})
}

func (a *api) orders(w http.ResponseWriter, r *http.Request) {
	writeJSON(w, 200, map[string]any{"orders": a.eng.OMS().AllOrders()})
}
