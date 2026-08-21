// Package marketdata implements the Level-2 行情网关 (生产迁移清单⑥):
// 逐笔/十档/快照 Tick 的接入、去重、组帧与延迟测量。
//
// 链路（架构文档 §1.2，<500ms 预算）:
//
//	交易所Level-2 -> Feed(券商xtquant/第三方) -> Gateway(去重+组帧+延迟) -> 引擎/落库
//
// Feed 接口对齐 XTP XtQuant 形态；SimFeed 提供确定性合成逐笔流（离线测试/开发），
// 生产实现只需替换 Feed（如 xtquant Level-2 订阅回调 -> TickFeed），
// 去重与延迟逻辑在 Gateway 内与数据源无关。
package marketdata

import (
	"context"
	"fmt"
	"sync"
	"time"
)

// TickType 区分 Level-2 消息类别。
type TickType int

const (
	// TickTrade 逐笔成交（tick-by-tick trade）。
	TickTrade TickType = iota
	// TickQuote 十档行情（买卖十档快照）。
	TickQuote
	// TickSnapshot 全量快照（盘口+最新成交）。
	TickSnapshot
)

func (t TickType) String() string {
	switch t {
	case TickTrade:
		return "TRADE"
	case TickQuote:
		return "QUOTE"
	case TickSnapshot:
		return "SNAPSHOT"
	}
	return fmt.Sprintf("UNKNOWN(%d)", int(t))
}

// Level 是一档价格/量。
type Level struct {
	Price  float64 `json:"price"`
	Volume int64   `json:"volume"`
}

// Tick 是去重后的规范行情消息（网关输出）。
type Tick struct {
	Instrument string    `json:"instrument"`
	Type       TickType  `json:"type"`
	Seq        uint64    `json:"seq"`   // 交易所/源序号（去重键）
	Price      float64   `json:"price"` // 逐笔: 成交价; 快照: 最新价
	Volume     int64     `json:"volume"`
	Bids       []Level   `json:"bids,omitempty"` // 十档买（价降序）
	Asks       []Level   `json:"asks,omitempty"` // 十档卖（价升序）
	SourceTS   time.Time `json:"source_ts"`      // 源产生时间
	GatewayTS  time.Time `json:"gateway_ts"`     // 网关接收时间（延迟=GatewayTS-SourceTS）
}

// Latency 返回源到网关的时延。
func (t *Tick) Latency() time.Duration {
	if t.SourceTS.IsZero() {
		return 0
	}
	return t.GatewayTS.Sub(t.SourceTS)
}

// Feed 是行情源抽象：Subscribe 后从返回 channel 持续收到原始 Tick。
//
// 生产实现示例（xtquant）:
//
//	func (f *XtpFeed) Subscribe(ctx, instruments) <-chan marketdata.Tick {
//	    // trader.start(); quote.subscribe(instruments, cb) 回调转 channel
//	}
type Feed interface {
	Subscribe(ctx context.Context, instruments []string) (<-chan Tick, error)
	Close() error
}

// ---- 去重器 ----

// Deduper 按 (instrument, seq) 去重并监测乱序/重传。
type Deduper struct {
	mu       sync.Mutex
	lastSeq  map[string]uint64
	seen     map[string]map[uint64]bool
	Dropped  uint64 // 重复/重传丢弃数
	OutOfSeq uint64 // 乱序计数
}

// NewDeduper creates a Deduper.
func NewDeduper() *Deduper {
	return &Deduper{
		lastSeq: map[string]uint64{},
		seen:    map[string]map[uint64]bool{},
	}
}

// Accept 返回去重后的 Tick；重复（seq <= last）返回 nil。
func (d *Deduper) Accept(t Tick) *Tick {
	d.mu.Lock()
	defer d.mu.Unlock()
	last, ok := d.lastSeq[t.Instrument]
	if ok && t.Seq <= last {
		d.Dropped++
		return nil
	}
	if ok && t.Seq > last+1 {
		d.OutOfSeq++ // 乱序/跳号：由上层决定补拉快照
	}
	d.lastSeq[t.Instrument] = t.Seq
	cp := t
	return &cp
}

// ---- 延迟测量 ----

// LatencyObserver 接收每个已发布 tick 的延迟（Prometheus histogram 的接入点）。
type LatencyObserver func(tick Tick, latency time.Duration)

// ---- 网关 ----

// Gateway 把任意 Feed 的原始 tick 流统一为去重+时间戳的规范流。
//
//	<-chan Tick (raw) -> dedup -> 打 GatewayTS -> out (canonical)
type Gateway struct {
	feed     Feed
	deduper  *Deduper
	observer LatencyObserver
	out      chan Tick
	closeCh  chan struct{}
}

// NewGateway creates a Gateway over a feed. outBuf 为输出缓冲大小。
func NewGateway(feed Feed, outBuf int, observer LatencyObserver) *Gateway {
	if outBuf <= 0 {
		outBuf = 1024
	}
	return &Gateway{
		feed:     feed,
		deduper:  NewDeduper(),
		observer: observer,
		out:      make(chan Tick, outBuf),
		closeCh:  make(chan struct{}),
	}
}

// Run 消费 feed 并发布规范 tick（阻塞；ctx 取消或 Close 后退出）。
// 退出时关闭输出 channel（消费者 range 自然结束）。
func (g *Gateway) Run(ctx context.Context, instruments []string) error {
	defer close(g.out)
	raw, err := g.feed.Subscribe(ctx, instruments)
	if err != nil {
		return fmt.Errorf("marketdata: subscribe: %w", err)
	}
	for {
		select {
		case <-ctx.Done():
			return nil
		case <-g.closeCh:
			return nil
		case t, ok := <-raw:
			if !ok {
				return nil
			}
			t.GatewayTS = time.Now()
			if tt := g.deduper.Accept(t); tt != nil {
				if g.observer != nil {
					g.observer(*tt, tt.Latency())
				}
				select {
				case g.out <- *tt:
				case <-g.closeCh:
					return nil
				}
			}
		}
	}
}

// Ticks 返回规范 tick 流。
func (g *Gateway) Ticks() <-chan Tick { return g.out }

// Stats 返回去重统计。
func (g *Gateway) Stats() (dropped, outOfSeq uint64) {
	return g.deduper.Dropped, g.deduper.OutOfSeq
}

// Close 停止网关。
func (g *Gateway) Close() {
	close(g.closeCh)
	g.feed.Close()
}
