// Package risk implements the real-time risk control gate for QuantAgent.
//
// Every order must pass CheckOrder before it reaches the OMS. Gates run in a
// fixed order: circuit breaker -> portfolio limits -> order sanity -> cancel
// rate guard. The first failing gate rejects the order; the guard may also
// defer it (submit smoother). All state lives in memory (the caller mirrors
// it to Redis), so CheckOrder is a pure in-process decision with no I/O and
// can run on the low-latency Go data plane.
package risk

import (
	"fmt"
	"math/rand"
	"sync"
	"time"
)

// Action is the outcome of a risk gate check.
type Action int

const (
	// Approve lets the order through.
	Approve Action = iota
	// Reject blocks the order outright.
	Reject
	// Defer approves the order but asks the caller to delay submission.
	Defer
)

// Decision couples an Action with a human-readable reason for audit logs.
type Decision struct {
	Action Action
	Reason string
}

func approve(reason string) Decision { return Decision{Action: Approve, Reason: reason} }
func reject(reason string) Decision  { return Decision{Action: Reject, Reason: reason} }
func delay(reason string) Decision   { return Decision{Action: Defer, Reason: reason} }

// Order is the minimal order view the risk gate needs.
type Order struct {
	ID         string
	StrategyID string
	Instrument string
	Side       string // BUY | SELL
	Quantity   int64
	Price      float64
}

// Config holds every risk threshold. These are the QuantAgent red lines:
//
//   - single stock position <= 10% of net asset
//   - sector concentration <= 30% of net asset
//   - daily portfolio loss of -3% freezes ALL trading (manual unlock only)
//   - per-strategy daily loss of -1.5% freezes that strategy
//   - cancel rate red line 5% (the exchange high-frequency bar is 50%;
//     we run 10x stricter on purpose)
//   - submit smoother: min 50ms between orders + up to 40% random jitter
type Config struct {
	// circuit breaker
	CircuitLossPct  float64 // <= -0.03 freezes the whole book
	StrategyLossPct float64 // <= -0.015 freezes one strategy

	// portfolio limits
	MaxPositionPct float64
	MaxSectorPct   float64

	// dynamic stops (used by TrailingStop)
	WarnStopPct      float64 // -0.05 drawdown alert
	HardStopPct      float64 // -0.08 forced close
	TrailingStartPct float64 // +0.08 profit arms the trailing stop
	TrailingPct      float64 // 0.05 trail from the running high
	ATRMultiplier    float64 // 3 * ATR below cost

	// cancel-rate guard / submit smoother
	CancelRateRedLine  float64
	CancelWindow       time.Duration
	MinSubmitInterval  time.Duration
	SubmitJitter       float64
	MaxForceCloseFails int
}

// DefaultConfig returns the production red lines.
func DefaultConfig() Config {
	return Config{
		CircuitLossPct:     -0.03,
		StrategyLossPct:    -0.015,
		MaxPositionPct:     0.10,
		MaxSectorPct:       0.30,
		WarnStopPct:        -0.05,
		HardStopPct:        -0.08,
		TrailingStartPct:   0.08,
		TrailingPct:        0.05,
		ATRMultiplier:      3.0,
		CancelRateRedLine:  0.05,
		CancelWindow:       60 * time.Second,
		MinSubmitInterval:  50 * time.Millisecond,
		SubmitJitter:       0.4,
		MaxForceCloseFails: 3,
	}
}

// RiskManager is the in-memory risk gate. Safe for concurrent use.
type RiskManager struct {
	mu  sync.Mutex
	cfg Config
	now func() time.Time // injectable clock for tests

	netAsset       float64
	dailyPnlPct    float64 // today's PnL / net asset (e.g. -0.031)
	strategyPnlPct map[string]float64

	positionValue map[string]float64 // instrument -> market value
	sectorValue   map[string]float64 // sector -> market value
	sectorOf      map[string]string

	frozen           bool
	frozenStrategies map[string]bool
	forceCloseFails  int

	submits    []time.Time
	cancels    []time.Time
	lastSubmit time.Time
}

// New creates a RiskManager. An all-zero cfg falls back to DefaultConfig.
func New(cfg Config) *RiskManager {
	if cfg.CancelWindow == 0 {
		cfg = DefaultConfig()
	}
	return &RiskManager{
		cfg:              cfg,
		now:              time.Now,
		strategyPnlPct:   map[string]float64{},
		positionValue:    map[string]float64{},
		sectorValue:      map[string]float64{},
		sectorOf:         map[string]string{},
		frozenStrategies: map[string]bool{},
	}
}

// SetAccountSnapshot updates net asset, today's PnL (as a fraction of net
// asset) and per-strategy PnL (as a fraction of each strategy's equity).
func (r *RiskManager) SetAccountSnapshot(netAsset, dailyPnlPct float64, strategyPnlPct map[string]float64) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.netAsset = netAsset
	r.dailyPnlPct = dailyPnlPct
	for k, v := range strategyPnlPct {
		r.strategyPnlPct[k] = v
	}
}

// SetPosition updates the market value of an instrument's position and keeps
// the sector exposure in sync.
func (r *RiskManager) SetPosition(instrument string, marketValue float64) {
	r.mu.Lock()
	defer r.mu.Unlock()
	old := r.positionValue[instrument]
	r.positionValue[instrument] = marketValue
	if s, ok := r.sectorOf[instrument]; ok {
		r.sectorValue[s] += marketValue - old
	}
}

// SetSectorMapping registers instrument -> sector.
func (r *RiskManager) SetSectorMapping(instrument, sector string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if prev, ok := r.sectorOf[instrument]; ok {
		if prev == sector {
			return
		}
		r.sectorValue[prev] -= r.positionValue[instrument]
	}
	r.sectorOf[instrument] = sector
	if v := r.positionValue[instrument]; v > 0 {
		r.sectorValue[sector] += v
	}
}

// RecordSubmit must be called by the OMS when an order is actually sent.
func (r *RiskManager) RecordSubmit() {
	r.mu.Lock()
	defer r.mu.Unlock()
	t := r.now()
	r.submits = append(r.submits, t)
	r.lastSubmit = t
}

// RecordCancel must be called when an order is cancelled.
func (r *RiskManager) RecordCancel() {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.cancels = append(r.cancels, r.now())
}

// RecordForceCloseFail counts a failed forced close (e.g. stuck at limit
// down). Reaching MaxForceCloseFails triggers the global freeze.
func (r *RiskManager) RecordForceCloseFail() {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.forceCloseFails++
	if r.forceCloseFails >= r.cfg.MaxForceCloseFails {
		r.frozen = true
	}
}

// IsFrozen reports whether the global circuit breaker is active.
func (r *RiskManager) IsFrozen() bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.frozen
}

// ManualUnlock clears the global freeze. In production this requires a
// two-person review + risk director approval (audit event recorded).
func (r *RiskManager) ManualUnlock() {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.frozen = false
	r.forceCloseFails = 0
}

// CheckOrder runs the full gate. Call it before every order submission.
// The caller must honour Defer by waiting and re-checking (or simply
// delaying by the suggested interval).
func (r *RiskManager) CheckOrder(o Order) Decision {
	r.mu.Lock()
	defer r.mu.Unlock()

	if d := r.circuitBreaker(o); d.Action != Approve {
		return d
	}
	if d := r.portfolioLevel(o); d.Action != Approve {
		return d
	}
	if d := r.orderLevel(o); d.Action != Approve {
		return d
	}
	return r.cancelRateGuard(o)
}

// circuitBreaker freezes the whole book at -3% daily loss and one strategy
// at -1.5%. The global freeze is sticky: only ManualUnlock clears it.
func (r *RiskManager) circuitBreaker(o Order) Decision {
	if r.frozen {
		return reject("global circuit breaker active: manual unlock required")
	}
	if r.netAsset > 0 && r.dailyPnlPct <= r.cfg.CircuitLossPct {
		r.frozen = true
		return reject(fmt.Sprintf("daily loss %.2f%% hit circuit breaker (%.1f%%)",
			r.dailyPnlPct*100, r.cfg.CircuitLossPct*100))
	}
	if pnl, ok := r.strategyPnlPct[o.StrategyID]; ok && pnl <= r.cfg.StrategyLossPct {
		r.frozenStrategies[o.StrategyID] = true
		return reject(fmt.Sprintf("strategy %s frozen: daily loss %.2f%%", o.StrategyID, pnl*100))
	}
	return approve("circuit breaker clear")
}

// portfolioLevel enforces single-stock <=10% and sector <=30% of net asset.
// Sell orders only reduce exposure and are not limited here.
func (r *RiskManager) portfolioLevel(o Order) Decision {
	if o.Side == "SELL" {
		return approve("sell reduces exposure")
	}
	if r.netAsset <= 0 {
		return reject("net asset not initialized")
	}
	delta := float64(o.Quantity) * o.Price
	cur := r.positionValue[o.Instrument]
	if (cur+delta)/r.netAsset > r.cfg.MaxPositionPct {
		return reject(fmt.Sprintf("single-stock position would reach %.1f%% > %.0f%% cap",
			(cur+delta)/r.netAsset*100, r.cfg.MaxPositionPct*100))
	}
	if sector := r.sectorOf[o.Instrument]; sector != "" {
		expo := r.sectorValue[sector] + delta
		if expo/r.netAsset > r.cfg.MaxSectorPct {
			return reject(fmt.Sprintf("sector %s concentration would reach %.1f%% > %.0f%% cap",
				sector, expo/r.netAsset*100, r.cfg.MaxSectorPct*100))
		}
	}
	return approve("portfolio limits clear")
}

// orderLevel is a cheap sanity check on the order itself.
func (r *RiskManager) orderLevel(o Order) Decision {
	if o.Quantity <= 0 {
		return reject("order quantity must be positive")
	}
	if o.Price <= 0 {
		return reject("order price must be positive")
	}
	if o.StrategyID == "" {
		return reject("strategy id is required")
	}
	return approve("order sane")
}

// cancelRateGuard keeps the cancel rate under the red line and smooths the
// submit cadence (min interval + random jitter) to avoid exchange throttling
// and high-frequency patterns.
func (r *RiskManager) cancelRateGuard(o Order) Decision {
	now := r.now()
	cut := now.Add(-r.cfg.CancelWindow)
	r.trim(&r.submits, cut)
	r.trim(&r.cancels, cut)

	if n := len(r.submits); n > 0 {
		rate := float64(len(r.cancels)) / float64(n)
		if rate > r.cfg.CancelRateRedLine {
			return reject(fmt.Sprintf("cancel rate %.1f%% above red line %.0f%%",
				rate*100, r.cfg.CancelRateRedLine*100))
		}
	}
	if !r.lastSubmit.IsZero() {
		gap := float64(now.Sub(r.lastSubmit))
		need := float64(r.cfg.MinSubmitInterval) * (1 + r.cfg.SubmitJitter*rand.Float64())
		if gap < need {
			return delay(fmt.Sprintf("submit smoother: gap %.1fms < %.1fms", gap/1e6, need/1e6))
		}
	}
	return approve("cancel-rate guard clear")
}

// trim drops timestamps older than the sliding-window cut.
func (r *RiskManager) trim(xs *[]time.Time, cut time.Time) {
	s := *xs
	i := 0
	for i < len(s) && s[i].Before(cut) {
		i++
	}
	*xs = s[i:]
}
