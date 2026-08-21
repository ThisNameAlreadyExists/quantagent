package risk

import (
	"math"
	"testing"
)

func approx(a, b float64) bool { return math.Abs(a-b) < 1e-9 }

func newStop() *TrailingStop { return NewTrailingStop(DefaultConfig()) }

func TestTrailingStopRatchetUpOnly(t *testing.T) {
	ts := newStop()
	p := &Position{Instrument: "X", AvgCost: 10, Quantity: 1000}

	if ev := ts.Update(p, 10.5, 0.5); ev.Warned || ev.Closed {
		t.Fatalf("no event expected at +5%%, got %+v", ev)
	}
	ts.Update(p, 11.0, 0.5) // +10% arms: high=11, stop=11*0.95
	if !approx(p.StopPrice, 10.45) {
		t.Fatalf("stop=%v want 10.45", p.StopPrice)
	}
	ts.Update(p, 12.0, 0.5) // high=12, stop=12*0.95
	if !approx(p.StopPrice, 11.4) {
		t.Fatalf("stop=%v want 11.4", p.StopPrice)
	}
	if ev := ts.Update(p, 11.39, 0.5); !ev.Closed || ev.Reason != "trailing stop" {
		t.Fatalf("want trailing-stop close, got %+v", ev)
	}
}

func TestHardStopWarnsThenCloses(t *testing.T) {
	ts := newStop()
	p := &Position{Instrument: "X", AvgCost: 10, Quantity: 1000}

	if ev := ts.Update(p, 9.4, 0.5); !ev.Warned || ev.Closed {
		t.Fatalf("want warn-only at -6%%, got %+v", ev)
	}
	if ev := ts.Update(p, 9.19, 0.5); !ev.Closed || ev.Reason != "hard stop" {
		t.Fatalf("want hard-stop close at -8.1%%, got %+v", ev)
	}
}

func TestATRStop(t *testing.T) {
	ts := newStop()
	p := &Position{Instrument: "X", AvgCost: 100, Quantity: 1000}

	// 3*ATR = 6 -> stop level 94; -5% only warns.
	if ev := ts.Update(p, 95.0, 2.0); !ev.Warned || ev.Closed {
		t.Fatalf("want warn-only at -5%%, got %+v", ev)
	}
	if ev := ts.Update(p, 93.9, 2.0); !ev.Closed || ev.Reason != "ATR stop" {
		t.Fatalf("want ATR-stop close, got %+v", ev)
	}
}

func TestStopIgnoresFlatPositions(t *testing.T) {
	ts := newStop()
	p := &Position{Instrument: "X", AvgCost: 10, Quantity: 0}
	if ev := ts.Update(p, 1.0, 1.0); ev.Warned || ev.Closed {
		t.Fatalf("flat position must not produce events, got %+v", ev)
	}
}
