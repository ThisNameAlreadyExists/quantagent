package oms

import (
	"testing"
	"time"
)

// fakeLocal 构造本地订单
func mkOrder(id, status string, filled int64) *Order {
	s := map[string]Status{
		"NEW": New, "SUBMITTED": Submitted, "PARTIALLY_FILLED": PartiallyFilled,
		"FILLED": Filled, "CANCELLED": Cancelled, "REJECTED": Rejected,
	}[status]
	return &Order{ID: id, Status: s, FilledQty: filled, CreatedAt: time.Now()}
}

func TestReconcileConsistent(t *testing.T) {
	r := &Reconciler{
		LocalOrders: func() []*Order {
			return []*Order{mkOrder("O1", "FILLED", 100), mkOrder("O2", "SUBMITTED", 0)}
		},
		QueryBroker: func(id string) (BrokerOrderState, bool) {
			if id == "O1" {
				return BrokerOrderState{OrderID: "O1", Status: "FILLED", FilledQty: 100}, true
			}
			return BrokerOrderState{OrderID: "O2", Status: "SUBMITTED", FilledQty: 0}, true
		},
		IdempotencyKey: func(id string) string { return "idem:" + id },
	}
	res := r.Reconcile()
	if !res.Consistent || res.Issues != 0 {
		t.Fatalf("expected consistent, got %+v", res)
	}
	if len(res.Matched) != 2 {
		t.Fatalf("expected 2 matched, got %+v", res.Matched)
	}
}

func TestReconcileDetectsDivergence(t *testing.T) {
	r := &Reconciler{
		LocalOrders: func() []*Order {
			// 本地认为已成交 0，券商已成交 100
			return []*Order{mkOrder("O1", "SUBMITTED", 0)}
		},
		QueryBroker: func(id string) (BrokerOrderState, bool) {
			return BrokerOrderState{OrderID: "O1", Status: "FILLED", FilledQty: 100}, true
		},
		IdempotencyKey: func(id string) string { return "idem:" + id },
	}
	res := r.Reconcile()
	if res.Consistent {
		t.Fatal("must be inconsistent")
	}
	if len(res.Diverged) != 1 {
		t.Fatalf("expected 1 divergence, got %+v", res.Diverged)
	}
	d := res.Diverged[0]
	if d.Action != "APPLY_FILL" {
		t.Fatalf("expected APPLY_FILL, got %s", d.Action)
	}
	if d.BrokerFilled != 100 {
		t.Fatalf("broker filled mismatch: %+v", d)
	}
}

func TestReconcileMissingAndForeign(t *testing.T) {
	r := &Reconciler{
		LocalOrders: func() []*Order { return []*Order{mkOrder("LOCAL1", "NEW", 0)} },
		QueryBroker: func(id string) (BrokerOrderState, bool) {
			return BrokerOrderState{}, false // 券商侧查无此单
		},
		BrokerOrders: func() []BrokerOrderState {
			return []BrokerOrderState{
				{OrderID: "BRK1", Status: "FILLED", FilledQty: 500, IdemKey: "idem:x"},
				{OrderID: "BRK2", Status: "SUBMITTED", FilledQty: 0},
			}
		},
		IdempotencyKey: func(id string) string {
			// 本地有 idem:x 对应 LOCAL1 的"前身"订单（切主场景）
			if id == "LOCAL1" {
				return "idem:x"
			}
			return "idem:" + id
		},
	}
	res := r.Reconcile()
	if len(res.Missing) != 1 || res.Missing[0] != "LOCAL1" {
		t.Fatalf("expected LOCAL1 missing, got %+v", res.Missing)
	}
	// BRK1 幂等键命中 LOCAL1 -> ADOPT_BROKER（防重复下单）；BRK2 无对应 -> Foreign
	foundAdopt := false
	for _, d := range res.Diverged {
		if d.OrderID == "BRK1" && d.Action == "ADOPT_BROKER" {
			foundAdopt = true
		}
	}
	if !foundAdopt {
		t.Fatalf("expected ADOPT_BROKER for BRK1, got %+v", res.Diverged)
	}
	if len(res.Foreign) != 1 || res.Foreign[0] != "BRK2" {
		t.Fatalf("expected BRK2 foreign, got %+v", res.Foreign)
	}
}

func TestReconcileAlertOnLocalTerminalButBrokerOpen(t *testing.T) {
	r := &Reconciler{
		LocalOrders: func() []*Order { return []*Order{mkOrder("O1", "CANCELLED", 0)} },
		QueryBroker: func(id string) (BrokerOrderState, bool) {
			return BrokerOrderState{OrderID: "O1", Status: "SUBMITTED", FilledQty: 0}, true
		},
		IdempotencyKey: func(id string) string { return "idem:" + id },
	}
	res := r.Reconcile()
	if len(res.Diverged) != 1 || res.Diverged[0].Action != "ALERT" {
		t.Fatalf("expected ALERT divergence, got %+v", res.Diverged)
	}
}
