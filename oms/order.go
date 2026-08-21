package oms

import (
	"encoding/json"
	"fmt"
	"time"
)

// Status is the lifecycle state of an order.
type Status int

const (
	// New: created locally, not yet accepted by the broker.
	New Status = iota
	// Submitted: accepted by the broker, awaiting execution.
	Submitted
	// PartiallyFilled: part of the quantity executed.
	PartiallyFilled
	// Filled: full quantity executed.
	Filled
	// Cancelled: remainder cancelled (may have partial fills before).
	Cancelled
	// Rejected: refused by the risk gate or the broker.
	Rejected
)

func (s Status) String() string {
	switch s {
	case New:
		return "NEW"
	case Submitted:
		return "SUBMITTED"
	case PartiallyFilled:
		return "PARTIALLY_FILLED"
	case Filled:
		return "FILLED"
	case Cancelled:
		return "CANCELLED"
	case Rejected:
		return "REJECTED"
	}
	return fmt.Sprintf("UNKNOWN(%d)", int(s))
}

// Terminal reports whether the order reached a final state.
func (s Status) Terminal() bool {
	return s == Filled || s == Cancelled || s == Rejected
}

// MarshalJSON serializes the status as its readable name ("FILLED").
func (s Status) MarshalJSON() ([]byte, error) {
	return json.Marshal(s.String())
}

// Order is the central object of the OMS state machine.
//
// Transitions:
//
//	NEW -> SUBMITTED -> PARTIALLY_FILLED -> FILLED
//	NEW/SUBMITTED -> REJECTED
//	SUBMITTED/PARTIALLY_FILLED -> CANCELLED
type Order struct {
	ID         string    `json:"id"`
	StrategyID string    `json:"strategy_id"`
	Instrument string    `json:"instrument"`
	Side       string    `json:"side"`
	Quantity   int64     `json:"quantity"`
	Price      float64   `json:"price"`
	Status     Status    `json:"status"`
	FilledQty  int64     `json:"filled_qty"`
	AvgFillPx  float64   `json:"avg_fill_px"`
	Reason     string    `json:"reason"`
	CreatedAt  time.Time `json:"created_at"`
	UpdatedAt  time.Time `json:"updated_at"`
}

// Remaining returns the unfilled quantity.
func (o *Order) Remaining() int64 {
	if o.FilledQty >= o.Quantity {
		return 0
	}
	return o.Quantity - o.FilledQty
}
