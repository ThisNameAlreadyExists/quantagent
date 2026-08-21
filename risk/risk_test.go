package risk

import (
	"testing"
	"time"
)

func goodOrder() Order {
	return Order{ID: "o1", StrategyID: "s1", Instrument: "600000.SH", Side: "BUY", Quantity: 1000, Price: 10.0}
}

func newTestManager() *RiskManager { return New(DefaultConfig()) }

// fakeClock returns a mutable clock for deterministic sliding-window tests.
type fakeClock struct{ t time.Time }

func (c *fakeClock) now() time.Time          { return c.t }
func (c *fakeClock) advance(d time.Duration) { c.t = c.t.Add(d) }

func TestCircuitBreakerFreezesEverything(t *testing.T) {
	r := newTestManager()
	r.SetAccountSnapshot(1_000_000, -0.031, nil)

	d := r.CheckOrder(goodOrder())
	if d.Action != Reject {
		t.Fatalf("want Reject, got %v (%s)", d.Action, d.Reason)
	}
	if !r.IsFrozen() {
		t.Fatal("global freeze flag not set after circuit breaker")
	}
	// even sells must be blocked while frozen
	sell := goodOrder()
	sell.Side = "SELL"
	if d := r.CheckOrder(sell); d.Action != Reject {
		t.Fatalf("frozen market must reject sells too, got %v", d.Action)
	}
}

func TestStrategyFreezeIsScoped(t *testing.T) {
	r := newTestManager()
	r.SetAccountSnapshot(1_000_000, -0.01, map[string]float64{"s1": -0.02})

	bad := goodOrder() // strategy s1
	if d := r.CheckOrder(bad); d.Action != Reject {
		t.Fatalf("want Reject for frozen strategy, got %v (%s)", d.Action, d.Reason)
	}
	ok := goodOrder()
	ok.StrategyID = "s2"
	if d := r.CheckOrder(ok); d.Action != Approve {
		t.Fatalf("want Approve for healthy strategy, got %v (%s)", d.Action, d.Reason)
	}
}

func TestSingleStockLimit(t *testing.T) {
	r := newTestManager()
	r.SetAccountSnapshot(1_000_000, 0, nil)
	r.SetPosition("600000.SH", 90_000) // 9%

	big := goodOrder()
	big.Quantity = 2000 // +20k -> 11%
	if d := r.CheckOrder(big); d.Action != Reject {
		t.Fatalf("want Reject for 11%% single-stock, got %v (%s)", d.Action, d.Reason)
	}
	small := goodOrder()
	small.Quantity = 500 // +5k -> 9.5%
	if d := r.CheckOrder(small); d.Action != Approve {
		t.Fatalf("want Approve for 9.5%% single-stock, got %v (%s)", d.Action, d.Reason)
	}
}

func TestSectorConcentration(t *testing.T) {
	r := newTestManager()
	r.SetAccountSnapshot(1_000_000, 0, nil)
	r.SetSectorMapping("600000.SH", "BANK")
	r.SetSectorMapping("601398.SH", "BANK")
	r.SetPosition("600000.SH", 140_000) // 14%
	r.SetPosition("601398.SH", 140_000) // 28% sector

	o := goodOrder()
	o.Quantity = 3000 // +30k -> sector 31%
	if d := r.CheckOrder(o); d.Action != Reject {
		t.Fatalf("want Reject for 31%% sector, got %v (%s)", d.Action, d.Reason)
	}
}

func TestCancelRateGuardRejectsAboveRedLine(t *testing.T) {
	r := newTestManager()
	clock := &fakeClock{t: time.Date(2025, 1, 1, 9, 30, 0, 0, time.UTC)}
	r.now = clock.now
	r.SetAccountSnapshot(1_000_000, 0, nil)

	for i := 0; i < 20; i++ { // 20 submits
		clock.advance(60 * time.Millisecond)
		r.RecordSubmit()
	}
	for i := 0; i < 4; i++ { // 4 cancels -> 20% rate > 5% red line
		clock.advance(60 * time.Millisecond)
		r.RecordCancel()
	}
	if d := r.CheckOrder(goodOrder()); d.Action != Reject {
		t.Fatalf("want Reject for 20%% cancel rate, got %v (%s)", d.Action, d.Reason)
	}
}

func TestSubmitSmootherDefersThenApproves(t *testing.T) {
	r := newTestManager()
	clock := &fakeClock{t: time.Date(2025, 1, 1, 9, 30, 0, 0, time.UTC)}
	r.now = clock.now
	r.SetAccountSnapshot(1_000_000, 0, nil)

	r.RecordSubmit() // last submit = now
	if d := r.CheckOrder(goodOrder()); d.Action != Defer {
		t.Fatalf("want Defer right after a submit, got %v (%s)", d.Action, d.Reason)
	}
	clock.advance(100 * time.Millisecond) // beyond min interval + max jitter
	if d := r.CheckOrder(goodOrder()); d.Action != Approve {
		t.Fatalf("want Approve after gap, got %v (%s)", d.Action, d.Reason)
	}
}

func TestForceCloseFailsFreeze(t *testing.T) {
	r := newTestManager()
	for i := 0; i < r.cfg.MaxForceCloseFails; i++ {
		r.RecordForceCloseFail()
	}
	if !r.IsFrozen() {
		t.Fatal("want frozen after max force-close failures")
	}
	r.ManualUnlock()
	if r.IsFrozen() {
		t.Fatal("want unfrozen after manual unlock")
	}
}
