// Package engine implements the real-time trading loop of QuantAgent:
//
//	signal -> risk gate -> OMS -> broker -> fills -> positions/cash -> PnL
//
// It wires together the risk, oms and broker packages into one loop that can
// run paper trading and integration tests; the same loop is what a live
// deployment drives on the Go data plane.
package engine

import (
	"fmt"
	"sync"
	"time"

	"quantagent/oms"
	"quantagent/risk"
)

// Signal is a trade idea produced by a strategy.
type Signal struct {
	StrategyID string
	Instrument string
	Side       string // BUY | SELL
	Quantity   int64
	Price      float64 // limit price
	BarTime    time.Time
}

// Decision describes what the engine did with a signal.
type Decision struct {
	OrderID string
	Action  string // APPROVED | REJECTED | DEFERRED | IDEMPOTENT
	Reason  string
}

// deferredOrder is a signal whose risk check returned Defer (submit smoother).
type deferredOrder struct {
	ord     *oms.Order
	readyAt time.Time
	retries int
}

// Engine is the trading loop. Safe for concurrent use.
type Engine struct {
	mu sync.Mutex

	risk   *risk.RiskManager
	oms    *oms.OMS
	broker oms.Broker
	ts     *risk.TrailingStop

	clock      func() time.Time
	startCash  float64
	cash       float64
	positions  map[string]int64
	avgCost    map[string]float64
	lastPrice  map[string]float64
	trailing   map[string]*risk.Position
	deferred   []*deferredOrder
	stratPnlD  map[string]float64 // per-strategy daily realized PnL
	dayStartEq float64
	netAsset   float64

	audit func(event string, args ...any)
	// active 是主备选主钩子（生产清单③）: nil 表示单节点始终可交易
	active func() bool
}

// New creates an engine with the default in-process paper broker.
func New(cfg risk.Config, startCash float64) *Engine {
	return NewWithBroker(cfg, startCash, oms.NewSimBroker())
}

// NewWithBroker creates an engine with a pluggable broker. Real brokers
// (XTP/QMT/PTrade) plug in via oms.HTTPBroker -> Python gateway, or any
// other oms.Broker implementation.
func NewWithBroker(cfg risk.Config, startCash float64, broker oms.Broker) *Engine {
	e := &Engine{
		risk:       risk.New(cfg),
		oms:        oms.NewOMS(),
		broker:     broker,
		ts:         risk.NewTrailingStop(cfg),
		clock:      time.Now,
		startCash:  startCash,
		cash:       startCash,
		dayStartEq: startCash,
		netAsset:   startCash,
		positions:  map[string]int64{},
		avgCost:    map[string]float64{},
		lastPrice:  map[string]float64{},
		trailing:   map[string]*risk.Position{},
		stratPnlD:  map[string]float64{},
	}
	e.risk.SetAccountSnapshot(startCash, 0, nil)
	return e
}

// Risk exposes the risk manager (state updates, manual unlock in ops).
func (e *Engine) Risk() *risk.RiskManager { return e.risk }

// OMS exposes the order book (audit, queries).
func (e *Engine) OMS() *oms.OMS { return e.oms }

// SetAudit attaches a hook for engine events.
func (e *Engine) SetAudit(f func(event string, args ...any)) {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.audit = f
}

func (e *Engine) emit(event string, args ...any) {
	if e.audit != nil {
		e.audit(event, args...)
	}
}

// NetAsset returns the current equity estimate (cash + positions at last price).
func (e *Engine) NetAsset() float64 {
	e.mu.Lock()
	defer e.mu.Unlock()
	return e.equityLocked()
}

// Position returns the held quantity of an instrument.
func (e *Engine) Position(instrument string) int64 {
	e.mu.Lock()
	defer e.mu.Unlock()
	return e.positions[instrument]
}

func (e *Engine) equityLocked() float64 {
	eq := e.cash
	for inst, qty := range e.positions {
		eq += float64(qty) * e.lastPrice[inst]
	}
	return eq
}

// OnSignal evaluates one trade idea through the full gate.
func (e *Engine) OnSignal(s Signal) Decision {
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.active != nil && !e.active() {
		// 主备切换（生产清单③）：standby 副本拒绝新交易，防双主双写
		return Decision{Action: "REJECTED", Reason: "standby: not leader"}
	}
	return e.onSignalLocked(s)
}

// SetActive installs an activation predicate (leader election hook).
// A nil predicate means always active (single node / tests).
func (e *Engine) SetActive(active func() bool) {
	e.mu.Lock()
	e.active = active
	e.mu.Unlock()
}

// Active reports whether trading is currently enabled on this replica.
func (e *Engine) Active() bool {
	e.mu.Lock()
	defer e.mu.Unlock()
	return e.active == nil || e.active()
}

func (e *Engine) onSignalLocked(s Signal) Decision {
	if s.Quantity <= 0 {
		return Decision{Action: "REJECTED", Reason: "quantity must be positive"}
	}
	if s.Side == "SELL" && s.Quantity > e.positions[s.Instrument] {
		return Decision{Action: "REJECTED", Reason: "sell qty exceeds held position"}
	}
	if s.Side == "BUY" && e.cash < float64(s.Quantity)*s.Price {
		return Decision{Action: "REJECTED", Reason: "insufficient cash"}
	}

	ord, err := e.oms.Submit(s.StrategyID, s.Instrument, s.Side, s.Quantity, s.Price, idemKey(s))
	if err != nil {
		return Decision{Action: "REJECTED", Reason: err.Error()}
	}
	if ord.Status != oms.New {
		// Idempotent reuse: the same signal already produced this order.
		return Decision{OrderID: ord.ID, Action: "IDEMPOTENT",
			Reason: fmt.Sprintf("existing order %s in state %s", ord.ID, ord.Status)}
	}

	d := e.risk.CheckOrder(orderFromOMS(ord))
	switch d.Action {
	case risk.Reject:
		e.oms.Reject(ord.ID, d.Reason)
		e.emit("ORDER_REJECTED", ord.ID, d.Reason)
		return Decision{OrderID: ord.ID, Action: "REJECTED", Reason: d.Reason}
	case risk.Defer:
		if s.StrategyID == "risk.stop" {
			// 止盈止损强平单不经过下单平滑，必须立即执行：
			// 平滑器防高频滥用，不能卡住风控逃生通道。
			e.submitLocked(ord)
			return Decision{OrderID: ord.ID, Action: "APPROVED", Reason: "force-close bypasses smoother"}
		}
		e.deferred = append(e.deferred, &deferredOrder{
			ord:     ord,
			readyAt: e.clock().Add(100 * time.Millisecond), // submit smoother gap
		})
		e.emit("ORDER_DEFERRED", ord.ID, d.Reason)
		return Decision{OrderID: ord.ID, Action: "DEFERRED", Reason: d.Reason}
	}

	e.submitLocked(ord)
	return Decision{OrderID: ord.ID, Action: "APPROVED", Reason: "ok"}
}

// submitLocked pushes an approved order to the broker and records it.
func (e *Engine) submitLocked(ord *oms.Order) {
	if err := e.broker.Submit(ord); err != nil {
		e.oms.Reject(ord.ID, err.Error())
		e.emit("ORDER_REJECTED", ord.ID, err.Error())
		return
	}
	e.oms.ApproveSubmit(ord.ID)
	e.risk.RecordSubmit()
	e.emit("ORDER_SUBMITTED", ord.ID, ord.Instrument, ord.Side, ord.Quantity, ord.Price)
}

// OnTick feeds market state: promotes due deferred orders, matches open
// orders, applies fills and runs trailing stops.
func (e *Engine) OnTick(instrument string, price float64, atr float64) {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.lastPrice[instrument] = price
	e.promoteDeferredLocked()
	// 只有基于 Tick 撮合的券商（模拟）需要喂价；HTTPBroker 等轮询型券商
	// 由后台轮询器把成交回报推入 FillEvent 通道，引擎统一在 drainFills 处理。
	if tb, ok := e.broker.(interface{ Tick(string, float64) }); ok {
		tb.Tick(instrument, price) // match parked orders
	}
	e.updateTrailingLocked(instrument, price, atr) // may submit stop exits
	e.drainFillsLocked()                           // one drain catches every fill
}

// promoteDeferredLocked re-checks due deferred orders against the risk gate.
func (e *Engine) promoteDeferredLocked() {
	now := e.clock()
	kept := e.deferred[:0]
	for _, df := range e.deferred {
		if df.readyAt.After(now) {
			kept = append(kept, df)
			continue
		}
		d := e.risk.CheckOrder(orderFromOMS(df.ord))
		switch d.Action {
		case risk.Approve:
			e.submitLocked(df.ord)
		case risk.Reject:
			e.oms.Reject(df.ord.ID, d.Reason)
			e.emit("ORDER_REJECTED", df.ord.ID, d.Reason)
		case risk.Defer:
			df.retries++
			if df.retries >= 3 {
				e.oms.Reject(df.ord.ID, "deferred too long")
				e.emit("ORDER_REJECTED", df.ord.ID, "deferred too long")
				continue
			}
			df.readyAt = now.Add(100 * time.Millisecond)
			kept = append(kept, df)
		}
	}
	e.deferred = kept
}

// drainFillsLocked applies all pending fill events to the portfolio.
func (e *Engine) drainFillsLocked() {
	for {
		select {
		case f := <-e.broker.Events():
			ord, err := e.oms.ApplyFill(f)
			if err != nil {
				e.emit("FILL_ERROR", f.OrderID, err.Error())
				continue
			}
			e.applyFillLocked(ord, f)
			e.emit("FILL", f.OrderID, ord.Instrument, ord.Side, f.Quantity, f.Price)
		default:
			return
		}
	}
}

func (e *Engine) applyFillLocked(ord *oms.Order, f oms.FillEvent) {
	if ord.Side == "BUY" {
		cost := float64(f.Quantity) * f.Price
		e.cash -= cost
		oldQty := e.positions[ord.Instrument]
		oldCost := e.avgCost[ord.Instrument]
		newQty := oldQty + f.Quantity
		e.positions[ord.Instrument] = newQty
		e.avgCost[ord.Instrument] = (oldCost*float64(oldQty) + cost) / float64(newQty)
	} else {
		proceeds := float64(f.Quantity) * f.Price
		e.cash += proceeds
		realized := (f.Price - e.avgCost[ord.Instrument]) * float64(f.Quantity)
		e.stratPnlD[ord.StrategyID] += realized
		e.positions[ord.Instrument] -= f.Quantity
		if e.positions[ord.Instrument] <= 0 {
			e.positions[ord.Instrument] = 0
			e.avgCost[ord.Instrument] = 0
		}
	}
}

// updateTrailingLocked runs the three-layer dynamic stop for a held instrument
// and force-closes when a stop level is hit.
func (e *Engine) updateTrailingLocked(instrument string, price, atr float64) {
	qty := e.positions[instrument]
	if qty <= 0 {
		return
	}
	p, ok := e.trailing[instrument]
	if !ok {
		p = &risk.Position{Instrument: instrument, AvgCost: e.avgCost[instrument], Quantity: qty}
		e.trailing[instrument] = p
	} else {
		p.AvgCost = e.avgCost[instrument]
		p.Quantity = qty
	}
	ev := e.ts.Update(p, price, atr)
	if ev.Warned {
		e.emit("STOP_WARN", instrument, price, ev.Reason)
	}
	if ev.Closed {
		e.emit("STOP_CLOSE", instrument, ev.Reason, price)
		if e.hasOpenStopSellLocked(instrument) {
			return // an exit order is already in flight
		}
		// Sell at the current market price so the sim fills on this tick.
		d := e.onSignalLocked(Signal{
			StrategyID: "risk.stop",
			Instrument: instrument,
			Side:       "SELL",
			Quantity:   qty,
			Price:      price,
			BarTime:    e.clock(),
		})
		if d.Action != "APPROVED" && d.Action != "DEFERRED" {
			e.risk.RecordForceCloseFail()
			e.emit("FORCE_CLOSE_FAIL", instrument, d.Reason)
		}
	}
}

// hasOpenStopSellLocked reports whether a stop exit order is already in
// flight for the instrument (prevents duplicate force-close orders).
func (e *Engine) hasOpenStopSellLocked(instrument string) bool {
	for _, o := range e.oms.OpenOrders() {
		if o.Instrument == instrument && o.Side == "SELL" && o.StrategyID == "risk.stop" {
			return true
		}
	}
	return false
}

// Cancel requests cancellation of an open order and records it on the risk gate.
func (e *Engine) Cancel(orderID string) error {
	e.mu.Lock()
	defer e.mu.Unlock()
	if _, err := e.oms.RequestCancel(orderID); err != nil {
		return err
	}
	if err := e.broker.Cancel(orderID); err != nil {
		return err
	}
	ord, err := e.oms.ApplyCancel(orderID, "cancelled by engine")
	if err != nil {
		return err
	}
	e.risk.RecordCancel()
	e.emit("ORDER_CANCELLED", orderID)
	_ = ord
	return nil
}

// CloseDay settles daily PnL and feeds the risk manager for the next day.
func (e *Engine) CloseDay(lastPrices map[string]float64) {
	e.mu.Lock()
	defer e.mu.Unlock()
	for inst, px := range lastPrices {
		e.lastPrice[inst] = px
	}
	eq := e.equityLocked()
	e.netAsset = eq
	dayPnlPct := (eq - e.dayStartEq) / e.dayStartEq
	e.risk.SetAccountSnapshot(eq, dayPnlPct, e.stratPnlD)
	e.dayStartEq = eq
	e.stratPnlD = map[string]float64{}
	e.emit("DAY_CLOSE", dayPnlPct, eq)
}

func idemKey(s Signal) string {
	return fmt.Sprintf("%s|%s|%s|%d", s.StrategyID, s.Instrument, s.Side, s.BarTime.UnixNano())
}

func orderFromOMS(o *oms.Order) risk.Order {
	return risk.Order{
		ID:         o.ID,
		StrategyID: o.StrategyID,
		Instrument: o.Instrument,
		Side:       o.Side,
		Quantity:   o.Quantity,
		Price:      o.Price,
	}
}
