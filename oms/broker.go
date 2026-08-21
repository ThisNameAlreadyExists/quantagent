package oms

import (
	"sync"
	"time"
)

// Broker is the 券商/交易所 adapter interface. Real adapters (CTP / XTP /
// 恒生) implement Submit/Cancel and translate market callbacks into
// FillEvents on the Events channel. SimBroker is the deterministic
// in-process implementation used for tests and paper trading.
type Broker interface {
	Submit(o *Order) error
	Cancel(orderID string) error
	Events() <-chan FillEvent
}

// SimBroker fills limit orders deterministically against a market-price feed
// driven by Tick: BUY fills when market <= limit, SELL fills when market >=
// limit. Fills are delivered synchronously on the Events channel.
type SimBroker struct {
	events chan FillEvent
	mu     sync.Mutex
	open   map[string]*Order
	market map[string]float64
	clock  func() time.Time
}

// NewSimBroker creates a paper-trading broker.
func NewSimBroker() *SimBroker {
	return &SimBroker{
		events: make(chan FillEvent, 1024),
		open:   map[string]*Order{},
		market: map[string]float64{},
		clock:  time.Now,
	}
}

// Events returns the fill stream the engine must drain after each tick.
func (b *SimBroker) Events() <-chan FillEvent { return b.events }

// Submit parks a NEW/SUBMITTED order and attempts an immediate match if a
// market price for the instrument is already known.
func (b *SimBroker) Submit(o *Order) error {
	b.mu.Lock()
	defer b.mu.Unlock()
	if _, ok := b.open[o.ID]; ok {
		return nil // already tracked
	}
	b.open[o.ID] = o
	if px, ok := b.market[o.Instrument]; ok {
		b.tryMatchLocked(o, px)
	}
	return nil
}

// Cancel removes an order from the open book (the OMS applies the status
// transition separately).
func (b *SimBroker) Cancel(orderID string) error {
	b.mu.Lock()
	defer b.mu.Unlock()
	delete(b.open, orderID)
	return nil
}

// Tick feeds a new market price and attempts to fill open orders of the
// instrument. Must be called by the engine after it drains fills.
func (b *SimBroker) Tick(instrument string, price float64) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.market[instrument] = price
	for _, o := range b.open {
		if o.Instrument == instrument {
			b.tryMatchLocked(o, price)
		}
	}
}

func (b *SimBroker) tryMatchLocked(o *Order, px float64) {
	switch o.Side {
	case "BUY":
		if px <= o.Price {
			b.fillLocked(o, px)
		}
	case "SELL":
		if px >= o.Price {
			b.fillLocked(o, px)
		}
	}
}

func (b *SimBroker) fillLocked(o *Order, px float64) {
	// Full fill: the OMS supports partial fills, the simulator keeps it simple.
	delete(b.open, o.ID)
	b.events <- FillEvent{OrderID: o.ID, Quantity: o.Quantity, Price: px, Time: b.clock()}
}
