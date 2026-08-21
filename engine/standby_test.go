package engine

import (
	"testing"
	"time"
)

// TestStandbyRejectsTrading: 主备切换（生产清单③）—— standby 副本拒绝新交易。
func TestStandbyRejectsTrading(t *testing.T) {
	e := newTestEngine()
	bar := time.Date(2025, 1, 2, 9, 30, 0, 0, time.UTC)

	// 单节点（无钩子）默认可交易
	if !e.Active() {
		t.Fatal("no predicate -> must be active")
	}
	d := e.OnSignal(sig("s1", "600000.SH", "BUY", 1000, 10.0, bar))
	if d.Action != "APPROVED" {
		t.Fatalf("want APPROVED, got %s", d.Action)
	}

	// 挂 standby 钩子（非 leader）-> 拒绝，且不产生订单
	e.SetActive(func() bool { return false })
	if e.Active() {
		t.Fatal("standby must be inactive")
	}
	before := len(e.oms.AllOrders())
	d = e.OnSignal(sig("s2", "600519.SH", "BUY", 100, 100.0, bar))
	if d.Action != "REJECTED" || d.Reason != "standby: not leader" {
		t.Fatalf("want standby rejection, got %s (%s)", d.Action, d.Reason)
	}
	if len(e.oms.AllOrders()) != before {
		t.Fatal("standby must not create orders")
	}

	// 恢复 leader -> 可交易（可能被下单平滑器 DEFERRED，但绝不能被 standby 拒绝）
	e.SetActive(func() bool { return true })
	d = e.OnSignal(sig("s3", "600519.SH", "BUY", 100, 100.0, bar))
	if d.Action != "APPROVED" && d.Action != "DEFERRED" {
		t.Fatalf("want APPROVED/DEFERRED after leadership restored, got %s (%s)",
			d.Action, d.Reason)
	}
	if d.Reason == "standby: not leader" {
		t.Fatal("must not be standby-rejected after leadership restored")
	}
}
