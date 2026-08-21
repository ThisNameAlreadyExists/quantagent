package engine

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"quantagent/oms"
	"quantagent/risk"
)

// TestEngineWithHTTPBroker 验证: Go 引擎 -> HTTPBroker -> 网关(模拟) 全链路,
// 成交回报经轮询器回流引擎, 持仓/现金正确更新。
func TestEngineWithHTTPBroker(t *testing.T) {
	var mu sync.Mutex
	orders := map[string]map[string]any{}
	mux := http.NewServeMux()
	mux.HandleFunc("/orders", func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		var o struct {
			OrderID  string  `json:"order_id"`
			Quantity int64   `json:"quantity"`
			Price    float64 `json:"price"`
		}
		if err := json.NewDecoder(r.Body).Decode(&o); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		orders[o.OrderID] = map[string]any{
			"status": "FILLED", "filled_qty": o.Quantity, "avg_price": o.Price,
		}
		w.Write([]byte(`{"order_id":"` + o.OrderID + `"}`))
	})
	mux.HandleFunc("/orders/", func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		id := strings.TrimPrefix(r.URL.Path, "/orders/")
		rec, ok := orders[id]
		if !ok {
			http.NotFound(w, r)
			return
		}
		json.NewEncoder(w).Encode(rec)
	})
	srv := httptest.NewServer(mux)
	defer srv.Close()

	hb := oms.NewHTTPBroker(srv.URL, 5)
	hb.Start()
	defer hb.Stop()

	e := NewWithBroker(risk.DefaultConfig(), 1_000_000, hb)
	bar := time.Date(2025, 1, 2, 9, 30, 0, 0, time.UTC)
	d := e.OnSignal(sig("s1", "600000.SH", "BUY", 1000, 10.0, bar))
	if d.Action != "APPROVED" {
		t.Fatalf("want APPROVED, got %s (%s)", d.Action, d.Reason)
	}

	// 轮询器异步推送成交; 反复 OnTick 排水直至持仓到位
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		e.OnTick("600000.SH", 10.0, 0.2)
		if e.Position("600000.SH") == 1000 {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	if e.Position("600000.SH") != 1000 {
		t.Fatalf("position not filled via HTTPBroker, got %d", e.Position("600000.SH"))
	}
	if e.cash != 990_000 {
		t.Fatalf("want cash 990000, got %v", e.cash)
	}
}
