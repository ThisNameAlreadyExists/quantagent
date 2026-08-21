package oms

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
)

// gatewayStub 实现 python/gateway.py 的 REST 契约。
type gatewayStub struct {
	mu       sync.Mutex
	orders   map[string]map[string]any
	autoFill bool
}

func newGatewayStub(autoFill bool) *gatewayStub {
	return &gatewayStub{orders: map[string]map[string]any{}, autoFill: autoFill}
}

func (g *gatewayStub) handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/orders", func(w http.ResponseWriter, r *http.Request) {
		g.mu.Lock()
		defer g.mu.Unlock()
		var o struct {
			OrderID  string  `json:"order_id"`
			Quantity int64   `json:"quantity"`
			Price    float64 `json:"price"`
		}
		if err := json.NewDecoder(r.Body).Decode(&o); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		rec := map[string]any{"order_id": o.OrderID, "status": "SUBMITTED",
			"filled_qty": int64(0), "avg_price": 0.0}
		if g.autoFill {
			rec["status"] = "FILLED"
			rec["filled_qty"] = o.Quantity
			rec["avg_price"] = o.Price
		}
		g.orders[o.OrderID] = rec
		json.NewEncoder(w).Encode(map[string]string{"order_id": o.OrderID})
	})
	mux.HandleFunc("/orders/", func(w http.ResponseWriter, r *http.Request) {
		g.mu.Lock()
		defer g.mu.Unlock()
		id := strings.TrimSuffix(strings.TrimPrefix(r.URL.Path, "/orders/"), "/cancel")
		rec, ok := g.orders[id]
		if !ok {
			http.NotFound(w, r)
			return
		}
		if r.Method == http.MethodGet {
			json.NewEncoder(w).Encode(rec)
			return
		}
		if rec["status"] == "FILLED" {
			http.Error(w, "already filled", http.StatusConflict)
			return
		}
		rec["status"] = "CANCELLED"
		json.NewEncoder(w).Encode(map[string]string{"status": "cancelled"})
	})
	return mux
}

func (g *gatewayStub) setFilled(id string, qty int64, price float64) {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.orders[id]["status"] = "FILLED"
	g.orders[id]["filled_qty"] = qty
	g.orders[id]["avg_price"] = price
}

func TestHTTPBrokerSubmitAndFill(t *testing.T) {
	stub := newGatewayStub(false)
	srv := httptest.NewServer(stub.handler())
	defer srv.Close()

	b := NewHTTPBroker(srv.URL, 5)
	b.Start()
	defer b.Stop()

	o := &Order{ID: "ORD1", StrategyID: "s1", Instrument: "600000.SH", Side: "BUY", Quantity: 1000, Price: 10.0}
	if err := b.Submit(o); err != nil {
		t.Fatalf("submit: %v", err)
	}
	stub.setFilled("ORD1", 1000, 10.0)
	select {
	case f := <-b.Events():
		if f.OrderID != "ORD1" || f.Quantity != 1000 {
			t.Fatalf("unexpected fill %+v", f)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("no fill event from poller")
	}
}

func TestHTTPBrokerNoDuplicateFill(t *testing.T) {
	stub := newGatewayStub(true)
	srv := httptest.NewServer(stub.handler())
	defer srv.Close()

	b := NewHTTPBroker(srv.URL, 5)
	b.Start()
	defer b.Stop()

	o := &Order{ID: "ORD2", StrategyID: "s1", Instrument: "600000.SH", Side: "BUY", Quantity: 500, Price: 10.0}
	if err := b.Submit(o); err != nil {
		t.Fatalf("submit: %v", err)
	}
	select {
	case f := <-b.Events():
		if f.Quantity != 500 {
			t.Fatalf("fill %+v", f)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("no first fill")
	}
	// 同一订单不得重复上报成交
	select {
	case f := <-b.Events():
		t.Fatalf("duplicate fill %+v", f)
	case <-time.After(80 * time.Millisecond):
	}
}

func TestHTTPBrokerCancel(t *testing.T) {
	stub := newGatewayStub(false)
	srv := httptest.NewServer(stub.handler())
	defer srv.Close()

	b := NewHTTPBroker(srv.URL, 5)
	b.Start()
	defer b.Stop()

	o := &Order{ID: "ORD3", StrategyID: "s1", Instrument: "600000.SH", Side: "BUY", Quantity: 500, Price: 10.0}
	if err := b.Submit(o); err != nil {
		t.Fatalf("submit: %v", err)
	}
	if err := b.Cancel("ORD3"); err != nil {
		t.Fatalf("cancel: %v", err)
	}
}
