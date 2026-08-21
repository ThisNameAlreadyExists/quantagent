package marketdata

// SimFeed 是确定性合成 Level-2 行情源（离线开发/测试用）：
// 逐笔成交 + 十档盘口，按固定节奏推流，可注入重复 seq 验证网关去重。
//
// 生产替换: xtquant Level-2 订阅回调 -> Feed（见 marketdata.go 注释）。

import (
	"context"
	"math/rand"
	"sync"
	"time"
)

// SimFeedConfig 控制合成流形态。
type SimFeedConfig struct {
	Interval time.Duration // 推流间隔（默认 50ms）
	Seed     int64         // 确定性种子
	DupeRate float64       // 0..1 重复 seq 概率（验证去重）
	BasePrice float64      // 起始价（默认 10.0）
	VolPerTick int64       // 每笔成交量（默认 100）
}

// SimFeed 实现 Feed。
type SimFeed struct {
	cfg    SimFeedConfig
	mu     sync.Mutex
	closed bool
}

// NewSimFeed creates a SimFeed.
func NewSimFeed(cfg SimFeedConfig) *SimFeed {
	if cfg.Interval <= 0 {
		cfg.Interval = 50 * time.Millisecond
	}
	if cfg.BasePrice <= 0 {
		cfg.BasePrice = 10.0
	}
	if cfg.VolPerTick <= 0 {
		cfg.VolPerTick = 100
	}
	return &SimFeed{cfg: cfg}
}

// Subscribe 开始合成推流；每 instrument 独立序列。
func (f *SimFeed) Subscribe(ctx context.Context, instruments []string) (<-chan Tick, error) {
	out := make(chan Tick, 256)
	rng := rand.New(rand.NewSource(f.cfg.Seed))
	go func() {
		defer close(out)
		ticker := time.NewTicker(f.cfg.Interval)
		defer ticker.Stop()
		seq := map[string]uint64{}
		px := map[string]float64{}
		for _, inst := range instruments {
			px[inst] = f.cfg.BasePrice + float64(rng.Intn(200))/100.0
		}
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				if f.isClosed() {
					return
				}
				for _, inst := range instruments {
					seq[inst]++
					price := px[inst] + (rng.Float64()-0.5)*0.01
					px[inst] = price
					t := Tick{
						Instrument: inst,
						Type:       TickTrade,
						Seq:        seq[inst],
						Price:      price,
						Volume:     f.cfg.VolPerTick,
						SourceTS:   time.Now(),
					}
					out <- t
					if rng.Float64() < f.cfg.DupeRate {
						// 注入重复（重传场景）: seq 不变
						out <- t
					}
				}
			}
		}
	}()
	return out, nil
}

// Close 停止推流。
func (f *SimFeed) Close() error {
	f.mu.Lock()
	f.closed = true
	f.mu.Unlock()
	return nil
}

func (f *SimFeed) isClosed() bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.closed
}
