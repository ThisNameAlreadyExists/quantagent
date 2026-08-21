// Package leadership implements 主备选主 (生产迁移清单③): lease-based leader
// election with heartbeat renewal. The engine only trades on the leader
// replica; standby replicas reject new trading and reconcile on failover.
//
// Backends:
//   - MemoryLease: single-node / tests (always holds the lease)
//   - RedisLease:  production, raw RESP (SET key token NX EX ttl), zero deps
//   - EtcdLease:   planned (etcd client is heavy; interface is identical)
//
// 切主后订单对账（幂等键已就绪）见 oms.Reconciler。
package leadership

import (
	"context"
	"sync"
	"time"
)

// LeaseBackend is the atomic TTL lease primitive.
type LeaseBackend interface {
	// TryAcquire atomically takes the lease iff free: SET key token NX EX ttl.
	TryAcquire(ctx context.Context, key, token string, ttl time.Duration) (bool, error)
	// Renew extends the lease iff we still own it (GET == token -> SET EX ttl).
	Renew(ctx context.Context, key, token string, ttl time.Duration) (bool, error)
	// Release gives the lease back iff we still own it.
	Release(ctx context.Context, key, token string) error
	Close() error
}

// MemoryLease is a single-node lease: the first acquirer always owns it.
type MemoryLease struct {
	mu    sync.Mutex
	key   string
	owner string
}

// TryAcquire implements LeaseBackend.
func (m *MemoryLease) TryAcquire(_ context.Context, key, token string, _ time.Duration) (bool, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.key == "" || m.key == key && m.owner == token {
		m.key, m.owner = key, token
		return true, nil
	}
	if m.key == key && m.owner == "" {
		m.key, m.owner = key, token
		return true, nil
	}
	return false, nil
}

// Renew implements LeaseBackend.
func (m *MemoryLease) Renew(_ context.Context, key, token string, _ time.Duration) (bool, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.key == key && m.owner == token {
		return true, nil
	}
	return false, nil
}

// Release implements LeaseBackend.
func (m *MemoryLease) Release(_ context.Context, key, token string) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.key == key && m.owner == token {
		m.owner = ""
	}
	return nil
}

// Close implements LeaseBackend.
func (m *MemoryLease) Close() error { return nil }

// LeaderElector runs the acquire/renew heartbeat and exposes IsLeader.
//
// Heartbeat: if not leader, TryAcquire every tick; once acquired, Renew every
// tick (grace < ttl). On ctx cancel the lease is released on best effort.
type LeaderElector struct {
	backend LeaseBackend
	key     string
	token   string
	ttl     time.Duration
	tick    time.Duration

	mu     sync.RWMutex
	leader bool
	stop   chan struct{}
	done   chan struct{}
}

// NewLeaderElector creates an elector. tick is the heartbeat interval;
// ttl is the lease lifetime (must be > tick, typically 3x).
func NewLeaderElector(backend LeaseBackend, key, token string, ttl, tick time.Duration) *LeaderElector {
	if tick <= 0 {
		tick = ttl / 3
	}
	return &LeaderElector{
		backend: backend, key: key, token: token, ttl: ttl, tick: tick,
		stop: make(chan struct{}), done: make(chan struct{}),
	}
}

// Run starts the heartbeat loop (blocking); cancel ctx to stop.
func (e *LeaderElector) Run(ctx context.Context) {
	defer close(e.done)
	t := time.NewTicker(e.tick)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			relCtx, cancel := context.WithTimeout(context.Background(), time.Second)
			e.backend.Release(relCtx, e.key, e.token)
			cancel()
			e.setLeader(false)
			return
		case <-e.stop:
			return
		case <-t.C:
			var ok bool
			var err error
			if e.IsLeader() {
				ok, err = e.backend.Renew(ctx, e.key, e.token, e.ttl)
			} else {
				ok, err = e.backend.TryAcquire(ctx, e.key, e.token, e.ttl)
			}
			if err != nil {
				// 后端不可达: 立即降级为 standby（宁可停交易不双写）
				e.setLeader(false)
				continue
			}
			e.setLeader(ok)
		}
	}
}

// Stop stops the heartbeat loop (does not block on backend errors).
func (e *LeaderElector) Stop() {
	select {
	case <-e.stop:
	default:
		close(e.stop)
	}
	<-e.done
}

// IsLeader reports whether this replica currently holds the lease.
func (e *LeaderElector) IsLeader() bool {
	e.mu.RLock()
	defer e.mu.RUnlock()
	return e.leader
}

func (e *LeaderElector) setLeader(v bool) {
	e.mu.Lock()
	e.leader = v
	e.mu.Unlock()
}
