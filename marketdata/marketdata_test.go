package marketdata

import (
	"context"
	"sync"
	"testing"
	"time"
)

func TestDeduperDropsDuplicatesAndCountsGaps(t *testing.T) {
	d := NewDeduper()
	mk := func(inst string, seq uint64) Tick {
		return Tick{Instrument: inst, Seq: seq}
	}
	if d.Accept(mk("X", 1)) == nil || d.Accept(mk("X", 2)) == nil {
		t.Fatal("fresh seqs must pass")
	}
	if d.Accept(mk("X", 2)) != nil {
		t.Fatal("duplicate seq must be dropped")
	}
	if d.Accept(mk("X", 1)) != nil {
		t.Fatal("stale seq must be dropped")
	}
	// 跳号: 4 出现在 3 之前 -> 乱序计数
	if d.Accept(mk("X", 4)) == nil {
		t.Fatal("gap seq must pass (caller re-syncs)")
	}
	if d.Dropped != 2 {
		t.Fatalf("want 2 dropped, got %d", d.Dropped)
	}
	if d.OutOfSeq != 1 {
		t.Fatalf("want 1 out-of-seq, got %d", d.OutOfSeq)
	}
	// 不同 instrument 独立
	if d.Accept(mk("Y", 1)) == nil {
		t.Fatal("per-instrument seq must be independent")
	}
}

func TestSimFeedDeterministicSequence(t *testing.T) {
	f := NewSimFeed(SimFeedConfig{Interval: time.Millisecond, Seed: 42})
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Millisecond)
	defer cancel()
	ch, err := f.Subscribe(ctx, []string{"600519.SH"})
	if err != nil {
		t.Fatal(err)
	}
	var got []uint64
	for t := range ch {
		got = append(got, t.Seq)
		if len(got) >= 5 {
			break
		}
	}
	if len(got) < 5 {
		t.Fatalf("want >=5 ticks, got %d", len(got))
	}
	for i := 1; i < len(got); i++ {
		if got[i] != got[i-1]+1 {
			t.Fatalf("sequence must be contiguous: %v", got)
		}
	}
	f.Close()
}

func TestGatewayDedupsAndMeasuresLatency(t *testing.T) {
	f := NewSimFeed(SimFeedConfig{
		Interval: 2 * time.Millisecond,
		Seed:     7,
		DupeRate: 0.3, // 30% 重传 -> 网关应去重
	})
	gw := NewGateway(f, 256, nil)
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()
	done := make(chan struct{})
	var mu sync.Mutex
	published := []uint64{}
	var maxLatency time.Duration
	go func() {
		for t := range gw.Ticks() {
			mu.Lock()
			published = append(published, t.Seq)
			if d := t.Latency(); d > maxLatency {
				maxLatency = d
			}
			mu.Unlock()
		}
		close(done)
	}()
	if err := gw.Run(ctx, []string{"X"}); err != nil {
		t.Fatal(err)
	}
	<-done
	mu.Lock()
	defer mu.Unlock()
	if len(published) == 0 {
		t.Fatal("no ticks published")
	}
	for i := 1; i < len(published); i++ {
		if published[i] <= published[i-1] {
			t.Fatalf("gateway must not publish duplicates/out-of-order: %v", published)
		}
	}
	dropped, outOfSeq := gw.Stats()
	if dropped == 0 {
		t.Fatal("dupe-rate feed must cause drops")
	}
	if outOfSeq != 0 {
		t.Fatalf("sim feed is in-order: outOfSeq=%d", outOfSeq)
	}
	if maxLatency < 0 {
		t.Fatal("latency must be non-negative")
	}
	gw.Close()
}

func TestGatewayObserverReceivesLatency(t *testing.T) {
	f := NewSimFeed(SimFeedConfig{Interval: time.Millisecond, Seed: 3})
	var mu sync.Mutex
	observed := 0
	var maxLat time.Duration
	gw := NewGateway(f, 64, func(tick Tick, latency time.Duration) {
		mu.Lock()
		observed++
		if latency > maxLat {
			maxLat = latency
		}
		mu.Unlock()
	})
	ctx, cancel := context.WithTimeout(context.Background(), 40*time.Millisecond)
	defer cancel()
	go func() {
		for range gw.Ticks() {
		}
	}()
	if err := gw.Run(ctx, []string{"X"}); err != nil {
		t.Fatal(err)
	}
	mu.Lock()
	defer mu.Unlock()
	if observed == 0 {
		t.Fatal("observer must be called per published tick")
	}
	if maxLat <= 0 {
		t.Fatal("expected positive latency (source->gateway)")
	}
	gw.Close()
}
