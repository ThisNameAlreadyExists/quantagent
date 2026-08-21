package oms

import (
	"fmt"
	"sort"
	"sync"
	"time"
)

// FillEvent is pushed by the broker when an execution happens.
type FillEvent struct {
	OrderID  string
	Quantity int64
	Price    float64
	Time     time.Time
}

// OMS owns order state, idempotency and lifecycle transitions. Safe for
// concurrent use. No I/O: state lives in memory (the caller mirrors it to
// Redis/PostgreSQL for audit and failover).
type OMS struct {
	mu     sync.Mutex
	orders map[string]*Order
	idem   map[string]string // idempotency key -> order ID
	nextID int64
	clock  func() time.Time
	audit  func(event string, o *Order)
}

// NewOMS creates an OMS with an injectable clock (defaults to time.Now).
func NewOMS() *OMS {
	return &OMS{
		orders: map[string]*Order{},
		idem:   map[string]string{},
		clock:  time.Now,
	}
}

// SetClock overrides the time source (tests).
func (o *OMS) SetClock(f func() time.Time) {
	o.mu.Lock()
	defer o.mu.Unlock()
	o.clock = f
}

// SetAudit attaches an audit hook called on every lifecycle transition.
func (o *OMS) SetAudit(f func(event string, o *Order)) {
	o.mu.Lock()
	defer o.mu.Unlock()
	o.audit = f
}

func (o *OMS) newID() string {
	o.nextID++
	return fmt.Sprintf("ORD%06d", o.nextID)
}

func (o *OMS) emit(event string, ord *Order) {
	if o.audit != nil {
		o.audit(event, ord)
	}
}

// Submit creates a NEW order. If idemKey is non-empty and was seen before,
// the existing order is returned instead — no duplicate is ever created.
func (o *OMS) Submit(strategyID, instrument, side string, qty int64, price float64, idemKey string) (*Order, error) {
	o.mu.Lock()
	defer o.mu.Unlock()

	if idemKey != "" {
		if id, ok := o.idem[idemKey]; ok {
			o.emit("IDEMPOTENT_REUSE", o.orders[id])
			return o.orders[id], nil
		}
	}
	if qty <= 0 {
		return nil, fmt.Errorf("quantity must be positive, got %d", qty)
	}
	if price <= 0 {
		return nil, fmt.Errorf("price must be positive, got %v", price)
	}
	if side != "BUY" && side != "SELL" {
		return nil, fmt.Errorf("side must be BUY or SELL, got %q", side)
	}

	now := o.clock()
	ord := &Order{
		ID:         o.newID(),
		StrategyID: strategyID,
		Instrument: instrument,
		Side:       side,
		Quantity:   qty,
		Price:      price,
		Status:     New,
		CreatedAt:  now,
		UpdatedAt:  now,
	}
	if idemKey != "" {
		o.idem[idemKey] = ord.ID
	}
	o.orders[ord.ID] = ord
	o.emit("CREATED", ord)
	return ord, nil
}

// ApproveSubmit moves NEW -> SUBMITTED (broker accepted the order).
func (o *OMS) ApproveSubmit(orderID string) (*Order, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	ord, ok := o.orders[orderID]
	if !ok {
		return nil, fmt.Errorf("order %s not found", orderID)
	}
	if ord.Status != New {
		return nil, fmt.Errorf("order %s: cannot approve from %s", orderID, ord.Status)
	}
	ord.Status = Submitted
	ord.UpdatedAt = o.clock()
	o.emit("SUBMITTED", ord)
	return ord, nil
}

// ApplyFill applies an execution event; partial fills are supported.
func (o *OMS) ApplyFill(f FillEvent) (*Order, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	ord, ok := o.orders[f.OrderID]
	if !ok {
		return nil, fmt.Errorf("order %s not found", f.OrderID)
	}
	if ord.Status != Submitted && ord.Status != PartiallyFilled {
		return nil, fmt.Errorf("order %s: fill in state %s", f.OrderID, ord.Status)
	}
	if f.Quantity <= 0 || f.Quantity > ord.Remaining() {
		return nil, fmt.Errorf("order %s: invalid fill qty %d (remaining %d)", f.OrderID, f.Quantity, ord.Remaining())
	}
	total := ord.FilledQty + f.Quantity
	ord.AvgFillPx = (ord.AvgFillPx*float64(ord.FilledQty) + f.Price*float64(f.Quantity)) / float64(total)
	ord.FilledQty = total
	if ord.FilledQty >= ord.Quantity {
		ord.Status = Filled
	} else {
		ord.Status = PartiallyFilled
	}
	ord.UpdatedAt = o.clock()
	o.emit("FILLED", ord)
	return ord, nil
}

// RequestCancel validates that an order is cancellable. The broker ack comes
// via ApplyCancel.
func (o *OMS) RequestCancel(orderID string) (*Order, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	ord, ok := o.orders[orderID]
	if !ok {
		return nil, fmt.Errorf("order %s not found", orderID)
	}
	if ord.Status != Submitted && ord.Status != PartiallyFilled {
		return nil, fmt.Errorf("order %s: cannot cancel from %s", orderID, ord.Status)
	}
	o.emit("CANCEL_REQUESTED", ord)
	return ord, nil
}

// ApplyCancel moves an open order to CANCELLED (broker ack).
func (o *OMS) ApplyCancel(orderID string, reason string) (*Order, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	ord, ok := o.orders[orderID]
	if !ok {
		return nil, fmt.Errorf("order %s not found", orderID)
	}
	if ord.Status != Submitted && ord.Status != PartiallyFilled {
		return nil, fmt.Errorf("order %s: cannot cancel from %s", orderID, ord.Status)
	}
	ord.Status = Cancelled
	ord.Reason = reason
	ord.UpdatedAt = o.clock()
	o.emit("CANCELLED", ord)
	return ord, nil
}

// Reject moves NEW/SUBMITTED to REJECTED.
func (o *OMS) Reject(orderID string, reason string) (*Order, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	ord, ok := o.orders[orderID]
	if !ok {
		return nil, fmt.Errorf("order %s not found", orderID)
	}
	if ord.Status != New && ord.Status != Submitted {
		return nil, fmt.Errorf("order %s: cannot reject from %s", orderID, ord.Status)
	}
	ord.Status = Rejected
	ord.Reason = reason
	ord.UpdatedAt = o.clock()
	o.emit("REJECTED", ord)
	return ord, nil
}

// Get returns a copy of an order.
func (o *OMS) Get(orderID string) (*Order, bool) {
	o.mu.Lock()
	defer o.mu.Unlock()
	ord, ok := o.orders[orderID]
	if !ok {
		return nil, false
	}
	cp := *ord
	return &cp, true
}

// OpenOrders returns copies of all orders still open at the broker.
func (o *OMS) OpenOrders() []*Order {
	o.mu.Lock()
	defer o.mu.Unlock()
	var out []*Order
	for _, ord := range o.orders {
		if ord.Status == Submitted || ord.Status == PartiallyFilled {
			cp := *ord
			out = append(out, &cp)
		}
	}
	return out
}

// AllOrders returns copies of all orders, oldest first (audit/query).
func (o *OMS) AllOrders() []*Order {
	o.mu.Lock()
	defer o.mu.Unlock()
	out := make([]*Order, 0, len(o.orders))
	for _, ord := range o.orders {
		cp := *ord
		out = append(out, &cp)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].CreatedAt.Before(out[j].CreatedAt) })
	return out
}
