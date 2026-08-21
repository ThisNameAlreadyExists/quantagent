package oms

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"sync"
	"time"
)

// HTTPBroker fronts a remote broker-gateway service (the Python control
// plane exposing QMT/PTrade/XTP adapters via REST). It implements Broker
// with a background poller that turns gateway fills into FillEvents, so the
// engine's existing drainFills path works unchanged.
//
// Gateway contract (see python/gateway.py):
//
//	POST /orders                {"order_id","strategy_id","instrument","side","quantity","price"}
//	POST /orders/{id}/cancel
//	GET  /orders/{id}           {"order_id","status","filled_qty","avg_price"}
type HTTPBroker struct {
	gateway string
	client  *http.Client
	pollMs  int

	events    chan FillEvent
	submitted map[string]bool
	reported  map[string]int64

	mu      sync.Mutex
	stopCh  chan struct{}
	started bool
}

// NewHTTPBroker creates a gateway-backed broker. pollMs controls the fill
// polling interval (default 100ms).
func NewHTTPBroker(gateway string, pollMs int) *HTTPBroker {
	if pollMs <= 0 {
		pollMs = 100
	}
	return &HTTPBroker{
		gateway:   gateway,
		client:    &http.Client{Timeout: 5 * time.Second},
		pollMs:    pollMs,
		events:    make(chan FillEvent, 256),
		submitted: map[string]bool{},
		reported:  map[string]int64{},
	}
}

// Events returns the fill stream the engine drains after each tick.
func (b *HTTPBroker) Events() <-chan FillEvent { return b.events }

// Start launches the fill-polling goroutine.
func (b *HTTPBroker) Start() {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.started {
		return
	}
	b.started = true
	b.stopCh = make(chan struct{})
	go b.loop()
}

// Stop terminates the poller.
func (b *HTTPBroker) Stop() {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.started {
		return
	}
	close(b.stopCh)
	b.started = false
}

type gatewayOrder struct {
	OrderID    string  `json:"order_id"`
	StrategyID string  `json:"strategy_id"`
	Instrument string  `json:"instrument"`
	Side       string  `json:"side"`
	Quantity   int64   `json:"quantity"`
	Price      float64 `json:"price"`
}

type gatewayQuery struct {
	OrderID   string  `json:"order_id"`
	Status    string  `json:"status"`
	FilledQty int64   `json:"filled_qty"`
	AvgPrice  float64 `json:"avg_price"`
}

// Submit POSTs the order to the gateway and tracks it for polling.
func (b *HTTPBroker) Submit(o *Order) error {
	body, err := json.Marshal(gatewayOrder{
		OrderID: o.ID, StrategyID: o.StrategyID, Instrument: o.Instrument,
		Side: o.Side, Quantity: o.Quantity, Price: o.Price,
	})
	if err != nil {
		return err
	}
	resp, err := b.client.Post(b.gateway+"/orders", "application/json", bytes.NewReader(body))
	if err != nil {
		return fmt.Errorf("gateway submit: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("gateway submit: status %d", resp.StatusCode)
	}
	b.mu.Lock()
	b.submitted[o.ID] = true
	b.mu.Unlock()
	return nil
}

// Cancel POSTs a cancel request to the gateway.
func (b *HTTPBroker) Cancel(orderID string) error {
	resp, err := b.client.Post(b.gateway+"/orders/"+orderID+"/cancel", "application/json", nil)
	if err != nil {
		return fmt.Errorf("gateway cancel: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("gateway cancel: status %d", resp.StatusCode)
	}
	return nil
}

func (b *HTTPBroker) loop() {
	t := time.NewTicker(time.Duration(b.pollMs) * time.Millisecond)
	defer t.Stop()
	for {
		select {
		case <-b.stopCh:
			return
		case <-t.C:
			b.pollOnce()
		}
	}
}

// pollOnce queries every submitted order and pushes each new fill exactly once.
func (b *HTTPBroker) pollOnce() {
	b.mu.Lock()
	ids := make([]string, 0, len(b.submitted))
	for id := range b.submitted {
		ids = append(ids, id)
	}
	b.mu.Unlock()

	for _, id := range ids {
		q, err := b.query(id)
		if err != nil {
			continue
		}
		b.mu.Lock()
		reported := b.reported[id]
		b.mu.Unlock()
		if q.FilledQty > 0 && q.FilledQty != reported {
			b.mu.Lock()
			b.reported[id] = q.FilledQty
			b.mu.Unlock()
			b.events <- FillEvent{OrderID: id, Quantity: q.FilledQty, Price: q.AvgPrice, Time: time.Now()}
		}
	}
}

func (b *HTTPBroker) query(orderID string) (gatewayQuery, error) {
	var q gatewayQuery
	resp, err := b.client.Get(b.gateway + "/orders/" + orderID)
	if err != nil {
		return q, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return q, fmt.Errorf("gateway query: status %d", resp.StatusCode)
	}
	if err := json.NewDecoder(resp.Body).Decode(&q); err != nil {
		return q, err
	}
	return q, nil
}
