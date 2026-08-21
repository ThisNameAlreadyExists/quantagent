package oms

import (
	"testing"
	"time"
)

func newTestOMS() *OMS {
	o := NewOMS()
	clock := time.Date(2025, 1, 1, 9, 30, 0, 0, time.UTC)
	o.SetClock(func() time.Time { return clock })
	return o
}

func TestSubmitAndApprove(t *testing.T) {
	o := newTestOMS()
	ord, err := o.Submit("s1", "600000.SH", "BUY", 1000, 10.0, "")
	if err != nil {
		t.Fatal(err)
	}
	if ord.Status != New {
		t.Fatalf("want NEW, got %s", ord.Status)
	}
	ord2, err := o.ApproveSubmit(ord.ID)
	if err != nil {
		t.Fatal(err)
	}
	if ord2.Status != Submitted {
		t.Fatalf("want SUBMITTED, got %s", ord2.Status)
	}
}

func TestIdempotencyNoDuplicates(t *testing.T) {
	o := newTestOMS()
	key := "s1|600000.SH|BUY|1735716600000000000"
	ord1, err := o.Submit("s1", "600000.SH", "BUY", 1000, 10.0, key)
	if err != nil {
		t.Fatal(err)
	}
	ord2, err := o.Submit("s1", "600000.SH", "BUY", 1000, 10.0, key)
	if err != nil {
		t.Fatal(err)
	}
	if ord1.ID != ord2.ID {
		t.Fatalf("idempotency violated: %s != %s", ord1.ID, ord2.ID)
	}
	if n := len(o.AllOrders()); n != 1 {
		t.Fatalf("want 1 order, got %d", n)
	}
}

func TestPartialThenFullFill(t *testing.T) {
	o := newTestOMS()
	ord, _ := o.Submit("s1", "X", "BUY", 1000, 10.0, "")
	o.ApproveSubmit(ord.ID)

	o.ApplyFill(FillEvent{OrderID: ord.ID, Quantity: 400, Price: 10.0})
	got, _ := o.Get(ord.ID)
	if got.Status != PartiallyFilled || got.FilledQty != 400 {
		t.Fatalf("want PARTIALLY_FILLED 400, got %s %d", got.Status, got.FilledQty)
	}
	o.ApplyFill(FillEvent{OrderID: ord.ID, Quantity: 600, Price: 10.5})
	got, _ = o.Get(ord.ID)
	if got.Status != Filled || got.FilledQty != 1000 {
		t.Fatalf("want FILLED 1000, got %s %d", got.Status, got.FilledQty)
	}
	// weighted average fill price: (400*10 + 600*10.5)/1000 = 10.30
	if got.AvgFillPx != 10.30 {
		t.Fatalf("want avg fill 10.30, got %v", got.AvgFillPx)
	}
	// no further fills allowed
	if _, err := o.ApplyFill(FillEvent{OrderID: ord.ID, Quantity: 1, Price: 10.0}); err == nil {
		t.Fatal("fill on terminal order must error")
	}
}

func TestCancelFlow(t *testing.T) {
	o := newTestOMS()
	ord, _ := o.Submit("s1", "X", "BUY", 1000, 10.0, "")
	o.ApproveSubmit(ord.ID)
	if _, err := o.RequestCancel(ord.ID); err != nil {
		t.Fatal(err)
	}
	ord2, err := o.ApplyCancel(ord.ID, "test")
	if err != nil {
		t.Fatal(err)
	}
	if ord2.Status != Cancelled {
		t.Fatalf("want CANCELLED, got %s", ord2.Status)
	}
	if len(o.OpenOrders()) != 0 {
		t.Fatal("open orders must be empty")
	}
}

func TestRejectTransitions(t *testing.T) {
	o := newTestOMS()
	ord, _ := o.Submit("s1", "X", "BUY", 1000, 10.0, "")
	if _, err := o.Reject(ord.ID, "risk"); err != nil {
		t.Fatal(err)
	}
	if got, _ := o.Get(ord.ID); got.Status != Rejected {
		t.Fatalf("want REJECTED, got %s", got.Status)
	}
	// cannot reject a terminal order
	if _, err := o.Reject(ord.ID, "again"); err == nil {
		t.Fatal("rejecting terminal order must error")
	}
	// cannot cancel a terminal order
	if _, err := o.RequestCancel(ord.ID); err == nil {
		t.Fatal("cancelling terminal order must error")
	}
}

func TestSimBrokerFillsBySide(t *testing.T) {
	b := NewSimBroker()
	clock := time.Date(2025, 1, 1, 9, 30, 0, 0, time.UTC)
	buyp := &Order{ID: "B1", Instrument: "X", Side: "BUY", Quantity: 100, Price: 10.0}
	sellp := &Order{ID: "S1", Instrument: "X", Side: "SELL", Quantity: 100, Price: 11.0}

	b.Submit(buyp)   // no market price yet -> parked
	b.Tick("X", 9.5) // market below buy limit -> buy fills
	select {
	case f := <-b.Events():
		if f.OrderID != "B1" || f.Quantity != 100 {
			t.Fatalf("unexpected fill %+v", f)
		}
	default:
		t.Fatal("buy order should have filled")
	}

	b.Submit(sellp)
	b.Tick("X", 10.5) // market below sell limit -> sell parked
	select {
	case <-b.Events():
		t.Fatal("sell must not fill below its limit")
	default:
	}
	b.Tick("X", 11.0) // market at sell limit -> fills
	select {
	case f := <-b.Events():
		if f.OrderID != "S1" {
			t.Fatalf("unexpected fill %+v", f)
		}
	default:
		t.Fatal("sell order should have filled")
	}
	_ = clock
}
