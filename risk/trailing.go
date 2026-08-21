package risk

// Position is the per-instrument view the trailing stop needs. It is the
// caller's state; TrailingStop mutates the two stop fields in place.
type Position struct {
	Instrument   string
	AvgCost      float64
	Quantity     int64
	TrailingHigh float64 // highest price since the trailing stop armed
	StopPrice    float64 // current stop level; ratchets up only
}

// TrailingEvent reports what one Update call decided.
type TrailingEvent struct {
	Warned bool   // drawdown crossed the -5% alert level
	Closed bool   // a stop level was hit: the position must be closed
	Reason string // hard stop | trailing stop | ATR stop
}

// TrailingStop implements the three-layer dynamic stop:
//
//  1. hard stop  - warn at -5%, force close at -8%
//  2. trailing   - armed once profit >= +8%; trails 5% below the running
//     high, ratchet only upward
//  3. ATR stop   - 3*ATR below cost, catches fast drops before the hard
//     stop's gap risk bites
type TrailingStop struct {
	cfg Config
}

// NewTrailingStop builds the stop from a Config (risk.DefaultConfig()).
func NewTrailingStop(cfg Config) *TrailingStop { return &TrailingStop{cfg: cfg} }

// Update evaluates price/ATR against the position's stop levels and mutates
// TrailingHigh/StopPrice in place. Call it on every tick/bar for held names.
func (t *TrailingStop) Update(p *Position, price, atr float64) TrailingEvent {
	var ev TrailingEvent
	if p.Quantity == 0 || p.AvgCost <= 0 {
		return ev
	}
	unrealized := (price - p.AvgCost) / p.AvgCost

	// Layer 1: hard stop.
	if unrealized <= t.cfg.WarnStopPct {
		ev.Warned = true
		if unrealized <= t.cfg.HardStopPct {
			ev.Closed = true
			ev.Reason = "hard stop"
			return ev
		}
	}

	// Layer 2: trailing stop.
	if unrealized >= t.cfg.TrailingStartPct {
		if price > p.TrailingHigh {
			p.TrailingHigh = price
		}
		if trail := p.TrailingHigh * (1 - t.cfg.TrailingPct); trail > p.StopPrice {
			p.StopPrice = trail // ratchet up only
		}
		if price <= p.StopPrice {
			ev.Closed = true
			ev.Reason = "trailing stop"
			return ev
		}
	}

	// Layer 3: ATR stop.
	if p.AvgCost-price >= t.cfg.ATRMultiplier*atr {
		ev.Closed = true
		ev.Reason = "ATR stop"
	}
	return ev
}
