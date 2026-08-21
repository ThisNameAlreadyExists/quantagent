package leadership

import (
	"bufio"
	"context"
	"fmt"
	"net"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

// fakeRedis is a minimal in-memory RESP server covering SET/GET/DEL/EVAL NX EX.
type fakeRedis struct {
	mu   sync.Mutex
	data map[string]string
	ln   net.Listener
}

func newFakeRedis(t *testing.T) *fakeRedis {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	fr := &fakeRedis{data: map[string]string{}, ln: ln}
	go fr.serve()
	return fr
}

func (fr *fakeRedis) addr() string { return fr.ln.Addr().String() }

func (fr *fakeRedis) serve() {
	for {
		c, err := fr.ln.Accept()
		if err != nil {
			return
		}
		go fr.handle(c)
	}
}

func (fr *fakeRedis) handle(c net.Conn) {
	defer c.Close()
	r := bufio.NewReader(c)
	w := bufio.NewWriter(c)
	for {
		args, err := readRESPArgs(r)
		if err != nil {
			return
		}
		reply := fr.dispatch(args)
		w.WriteString(reply)
		w.Flush()
	}
}

func readRESPArgs(r *bufio.Reader) ([]string, error) {
	line, err := r.ReadString('\n')
	if err != nil {
		return nil, err
	}
	if !strings.HasPrefix(line, "*") {
		return nil, fmt.Errorf("expected array, got %q", line)
	}
	n, _ := strconv.Atoi(strings.TrimSpace(line[1:]))
	args := make([]string, 0, n)
	for i := 0; i < n; i++ {
		bl, err := r.ReadString('\n')
		if err != nil {
			return nil, err
		}
		if !strings.HasPrefix(bl, "$") {
			return nil, fmt.Errorf("expected bulk, got %q", bl)
		}
		sz, _ := strconv.Atoi(strings.TrimSpace(bl[1:]))
		buf := make([]byte, sz+2)
		if _, err := r.Read(buf); err != nil {
			return nil, err
		}
		args = append(args, string(buf[:sz]))
	}
	return args, nil
}

func (fr *fakeRedis) dispatch(args []string) string {
	fr.mu.Lock()
	defer fr.mu.Unlock()
	cmd := strings.ToUpper(args[0])
	switch cmd {
	case "SET":
		key, val := args[1], args[2]
		nx := false
		for i := 3; i+1 < len(args); i++ {
			switch strings.ToUpper(args[i]) {
			case "NX":
				nx = true
			}
		}
		if nx {
			if _, exists := fr.data[key]; exists {
				return "$-1\r\n" // nil -> NX 失败
			}
		}
		fr.data[key] = val
		return "+OK\r\n"
	case "GET":
		v, ok := fr.data[args[1]]
		if !ok {
			return "$-1\r\n"
		}
		return "$" + strconv.Itoa(len(v)) + "\r\n" + v + "\r\n"
	case "DEL":
		_, ok := fr.data[args[1]]
		delete(fr.data, args[1])
		if ok {
			return ":1\r\n"
		}
		return ":0\r\n"
	case "EVAL":
		// releaseScript: if get==ARGV[1] then del
		if fr.data[args[3]] == args[4] {
			delete(fr.data, args[3])
			return ":1\r\n"
		}
		return ":0\r\n"
	default:
		return "-ERR unknown command\r\n"
	}
}

func TestMemoryLease(t *testing.T) {
	b := &MemoryLease{}
	ctx := context.Background()
	if ok, _ := b.TryAcquire(ctx, "k", "n1", time.Second); !ok {
		t.Fatal("first acquire must succeed")
	}
	if ok, _ := b.TryAcquire(ctx, "k", "n2", time.Second); ok {
		t.Fatal("second node must fail")
	}
	if ok, _ := b.Renew(ctx, "k", "n1", time.Second); !ok {
		t.Fatal("owner renew must succeed")
	}
	if ok, _ := b.Renew(ctx, "k", "n2", time.Second); ok {
		t.Fatal("non-owner renew must fail")
	}
	b.Release(ctx, "k", "n1")
	if ok, _ := b.TryAcquire(ctx, "k", "n2", time.Second); !ok {
		t.Fatal("after release another node must acquire")
	}
}

func TestRedisLeaseProtocol(t *testing.T) {
	fr := newFakeRedis(t)
	defer fr.ln.Close()
	rl, err := NewRedisLease(fr.addr())
	if err != nil {
		t.Fatal(err)
	}
	defer rl.Close()
	ctx := context.Background()

	ok, err := rl.TryAcquire(ctx, "qa:leader", "node-1", 2*time.Second)
	if err != nil || !ok {
		t.Fatalf("acquire: ok=%v err=%v", ok, err)
	}
	ok, _ = rl.TryAcquire(ctx, "qa:leader", "node-2", 2*time.Second)
	if ok {
		t.Fatal("second node must not acquire NX lease")
	}
	if ok, _ = rl.Renew(ctx, "qa:leader", "node-2", 2*time.Second); ok {
		t.Fatal("non-owner renew must fail")
	}
	if ok, _ = rl.Renew(ctx, "qa:leader", "node-1", 2*time.Second); !ok {
		t.Fatal("owner renew must succeed")
	}
	if err := rl.Release(ctx, "qa:leader", "node-1"); err != nil {
		t.Fatal(err)
	}
	if ok, _ = rl.TryAcquire(ctx, "qa:leader", "node-2", 2*time.Second); !ok {
		t.Fatal("after owner release another node must acquire")
	}
}

func TestLeaderElectorBecomesLeader(t *testing.T) {
	el := NewLeaderElector(&MemoryLease{}, "svc:leader", "replica-1",
		300*time.Millisecond, 30*time.Millisecond)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { el.Run(ctx); close(done) }()

	deadline := time.Now().Add(2 * time.Second)
	for !el.IsLeader() && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if !el.IsLeader() {
		t.Fatal("elector must become leader")
	}
	cancel()
	<-done
}

func TestLeaderElectorStandbyAndFailover(t *testing.T) {
	b := &MemoryLease{}
	primary := NewLeaderElector(b, "k", "primary", 200*time.Millisecond, 20*time.Millisecond)
	standby := NewLeaderElector(b, "k", "standby", 200*time.Millisecond, 20*time.Millisecond)

	waitLeader := func(el *LeaderElector) bool {
		deadline := time.Now().Add(2 * time.Second)
		for !el.IsLeader() && time.Now().Before(deadline) {
			time.Sleep(10 * time.Millisecond)
		}
		return el.IsLeader()
	}

	// 先起 primary 并确认其成为 leader（MemoryLease 先到先得 -> 确定性）
	ctxP, cancelP := context.WithCancel(context.Background())
	go primary.Run(ctxP)
	if !waitLeader(primary) {
		t.Fatal("primary must lead")
	}

	// 再起 standby -> 必须保持 standby
	ctxS, cancelS := context.WithCancel(context.Background())
	go standby.Run(ctxS)
	time.Sleep(100 * time.Millisecond)
	if standby.IsLeader() {
		t.Fatal("standby must not lead while primary holds lease")
	}

	// 主故障（cancel）-> standby 接管
	cancelP()
	if !waitLeader(standby) {
		t.Fatal("standby must take over after primary failure")
	}
	if primary.IsLeader() {
		t.Fatal("failed primary must not stay leader")
	}
	cancelS()
}
