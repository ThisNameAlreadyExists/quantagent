package engine

import (
	"testing"
	"time"

	"quantagent/risk"
)

func newTestEngine() *Engine {
	return New(risk.DefaultConfig(), 1_000_000)
}

func sig(strategy, instrument, side string, qty int64, price float64, bar time.Time) Signal {
	return Signal{StrategyID: strategy, Instrument: instrument, Side: side,
		Quantity: qty, Price: price, BarTime: bar}
}

func TestSignalApprovedAndFilled(t *testing.T) {
	e := newTestEngine()
	bar := time.Date(2025, 1, 2, 9, 30, 0, 0, time.UTC)
	d := e.OnSignal(sig("s1", "600000.SH", "BUY", 1000, 10.0, bar))
	if d.Action != "APPROVED" {
		t.Fatalf("want APPROVED, got %s (%s)", d.Action, d.Reason)
	}
	e.OnTick("600000.SH", 10.0, 0.2) // market at limit -> fills
	if got := e.Position("600000.SH"); got != 1000 {
		t.Fatalf("want position 1000, got %d", got)
	}
	if e.cash != 990_000 {
		t.Fatalf("want cash 990000, got %v", e.cash)
	}
}

func TestRiskPositionLimitRejects(t *testing.T) {
	e := newTestEngine()
	// 1M net asset: buying 120k (12000*10) -> 12% > 10% single-stock cap
	bar := time.Date(2025, 1, 2, 9, 30, 0, 0, time.UTC)
	d := e.OnSignal(sig("s1", "600000.SH", "BUY", 12000, 10.0, bar))
	if d.Action != "REJECTED" {
		t.Fatalf("want REJECTED (position limit), got %s (%s)", d.Action, d.Reason)
	}
	if e.Position("600000.SH") != 0 {
		t.Fatal("no position must be opened")
	}
}

func TestCircuitBreakerBlocksEvenSells(t *testing.T) {
	e := newTestEngine()
	// open a valid position first
	bar := time.Date(2025, 1, 2, 9, 30, 0, 0, time.UTC)
	e.OnSignal(sig("s1", "600000.SH", "BUY", 1000, 10.0, bar))
	e.OnTick("600000.SH", 10.0, 0.2)
	if e.Position("600000.SH") != 1000 {
		t.Fatalf("setup: want position 1000, got %d", e.Position("600000.SH"))
	}
	// Simulate a bad day: force the risk snapshot into a -5% daily loss.
	e.Risk().SetAccountSnapshot(1_000_000, -0.05, nil)
	d := e.OnSignal(sig("s1", "600000.SH", "SELL", 100, 10.0, bar.Add(time.Second)))
	if d.Action != "REJECTED" {
		t.Fatalf("circuit breaker must block sells too, got %s (%s)", d.Action, d.Reason)
	}
	if !e.Risk().IsFrozen() {
		t.Fatal("engine must surface the frozen state")
	}
}

func TestIdempotentSignalDoesNotDoubleBuy(t *testing.T) {
	e := newTestEngine()
	bar := time.Date(2025, 1, 2, 9, 30, 0, 0, time.UTC)
	s := sig("s1", "600000.SH", "BUY", 1000, 10.0, bar)
	d1 := e.OnSignal(s)
	d2 := e.OnSignal(s)
	if d1.Action != "APPROVED" || d2.Action != "IDEMPOTENT" {
		t.Fatalf("want APPROVED then IDEMPOTENT, got %s / %s", d1.Action, d2.Action)
	}
	if d1.OrderID != d2.OrderID {
		t.Fatalf("same signal must map to same order: %s != %s", d1.OrderID, d2.OrderID)
	}
	e.OnTick("600000.SH", 10.0, 0.2)
	if e.Position("600000.SH") != 1000 {
		t.Fatalf("want exactly 1000 shares, got %d", e.Position("600000.SH"))
	}
}

func TestCancelFlowRecordsOnRiskGate(t *testing.T) {
	e := newTestEngine()
	bar := time.Date(2025, 1, 2, 9, 30, 0, 0, time.UTC)
	d := e.OnSignal(sig("s1", "600000.SH", "BUY", 1000, 10.0, bar))
	if d.Action != "APPROVED" {
		t.Fatalf("want APPROVED, got %s", d.Action)
	}
	// market stays above limit -> order stays open
	e.OnTick("600000.SH", 10.5, 0.2)
	if e.Position("600000.SH") != 0 {
		t.Fatal("must not fill above buy limit")
	}
	if err := e.Cancel(d.OrderID); err != nil {
		t.Fatal(err)
	}
	ord, ok := e.OMS().Get(d.OrderID)
	if !ok || ord.Status.String() != "CANCELLED" {
		t.Fatalf("want CANCELLED, got %+v", ord)
	}
	// cancelling again must fail
	if err := e.Cancel(d.OrderID); err == nil {
		t.Fatal("double cancel must error")
	}
}

func TestTrailingStopForceCloses(t *testing.T) {
	e := newTestEngine()
	bar := time.Date(2025, 1, 2, 9, 30, 0, 0, time.UTC)
	e.OnSignal(sig("s1", "600000.SH", "BUY", 1000, 10.0, bar))
	e.OnTick("600000.SH", 10.0, 0.2) // fill at 10
	if e.Position("600000.SH") != 1000 {
		t.Fatalf("want 1000, got %d", e.Position("600000.SH"))
	}
	// +8% profit arms the trailing stop
	e.OnTick("600000.SH", 10.8, 0.2) // high=10.8, stop=10.26
	// run up to 12.0
	e.OnTick("600000.SH", 12.0, 0.2) // high=12, stop=11.4
	// drop to 11.39 -> stop hit -> engine force-closes
	e.OnTick("600000.SH", 11.39, 0.2)
	if e.Position("600000.SH") != 0 {
		t.Fatalf("trailing stop must close the position, got %d", e.Position("600000.SH"))
	}
	if e.cash <= 990_000 {
		t.Fatalf("cash must increase after sell, got %v", e.cash)
	}
}

func TestHardStopWarnsAndCloses(t *testing.T) {
	e := newTestEngine()
	bar := time.Date(2025, 1, 2, 9, 30, 0, 0, time.UTC)
	e.OnSignal(sig("s1", "600000.SH", "BUY", 1000, 10.0, bar))
	e.OnTick("600000.SH", 10.0, 0.2)
	// -6%: warn only
	e.OnTick("600000.SH", 9.4, 0.2)
	if e.Position("600000.SH") != 1000 {
		t.Fatal("warn must not close the position")
	}
	// -8.1%: hard stop closes
	e.OnTick("600000.SH", 9.19, 0.2)
	if e.Position("600000.SH") != 0 {
		t.Fatalf("hard stop must close, got %d", e.Position("600000.SH"))
	}
}

func TestDeferredOrderIsPromotedLater(t *testing.T) {
	e := newTestEngine()
	// prime the submit smoother so the next order is deferred
	e.Risk().RecordSubmit()
	bar := time.Date(2025, 1, 2, 9, 30, 0, 0, time.UTC)
	d := e.OnSignal(sig("s1", "600000.SH", "BUY", 1000, 10.0, bar))
	if d.Action != "DEFERRED" {
		t.Fatalf("want DEFERRED, got %s (%s)", d.Action, d.Reason)
	}
	ord, _ := e.OMS().Get(d.OrderID)
	if ord.Status.String() != "NEW" {
		t.Fatalf("deferred order must stay NEW, got %s", ord.Status)
	}
	// wait out the 100ms smoother gap and tick
	time.Sleep(120 * time.Millisecond)
	e.OnTick("600000.SH", 10.0, 0.2)
	if e.Position("600000.SH") != 1000 {
		t.Fatalf("deferred order must be promoted and fill, got %d", e.Position("600000.SH"))
	}
}

func TestCloseDayFeedsRisk(t *testing.T) {
	e := newTestEngine()
	bar := time.Date(2025, 1, 2, 9, 30, 0, 0, time.UTC)
	e.OnSignal(sig("s1", "600000.SH", "BUY", 1000, 10.0, bar))
	e.OnTick("600000.SH", 10.0, 0.2)
	// price drops to 9.5 -> equity = 990000 + 9500 = 999500 -> pnl -0.05%
	e.CloseDay(map[string]float64{"600000.SH": 9.5})
	if e.Risk().IsFrozen() {
		t.Fatal("small loss must not trip the circuit breaker")
	}
	// A bad day: -4% daily loss. The breaker trips on the next order check.
	e.Risk().SetAccountSnapshot(1_000_000, -0.04, nil)
	bar2 := time.Date(2025, 1, 3, 9, 30, 0, 0, time.UTC)
	d := e.OnSignal(sig("s2", "601398.SH", "BUY", 1000, 10.0, bar2))
	if d.Action != "REJECTED" {
		t.Fatalf("daily loss -4%% must reject new orders, got %s (%s)", d.Action, d.Reason)
	}
	if !e.Risk().IsFrozen() {
		t.Fatal("daily loss -4%% must freeze the book")
	}
}
