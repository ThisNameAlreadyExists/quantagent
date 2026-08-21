package leadership

// RedisLease implements LeaseBackend over raw RESP (零外部依赖):
//
//	TryAcquire: SET <key> <token> NX EX <ttl>
//	Renew:      GET <key> == <token> then SET <key> <token> EX <ttl>
//	Release:    EVAL "if redis.call('get',KEYS[1])==ARGV[1] then return redis.call('del',KEYS[1]) else return 0 end"
//
// Redis >= 2.6.12 即可；选主键建议 <service>:leader。EVAL 保证 release 原子性
// （owner check + del 无竞态窗口）。连接失败按后端不可达处理（elector 降级 standby）。

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"net"
	"strconv"
	"sync"
	"time"
)

const releaseScript = "if redis.call('get',KEYS[1])==ARGV[1] then return redis.call('del',KEYS[1]) else return 0 end"

// RedisLease is a RESP client for lease commands only.
type RedisLease struct {
	addr string
	mu   sync.Mutex
	conn net.Conn
	rw   *bufio.ReadWriter
}

// NewRedisLease connects to redis at addr ("host:port").
func NewRedisLease(addr string) (*RedisLease, error) {
	conn, err := net.DialTimeout("tcp", addr, 3*time.Second)
	if err != nil {
		return nil, fmt.Errorf("redis dial %s: %w", addr, err)
	}
	return &RedisLease{addr: addr, conn: conn, rw: bufio.NewReadWriter(
		bufio.NewReader(conn), bufio.NewWriter(conn))}, nil
}

// ---- RESP wire ----

func (r *RedisLease) writeCommand(args ...string) error {
	r.rw.WriteString("*" + strconv.Itoa(len(args)) + "\r\n")
	for _, a := range args {
		r.rw.WriteString("$" + strconv.Itoa(len(a)) + "\r\n" + a + "\r\n")
	}
	return r.rw.Flush()
}

// readReply parses +OK / :int / $-1 / bulk.
func (r *RedisLease) readReply() (string, bool, error) {
	line, err := r.rw.ReadString('\n')
	if err != nil {
		return "", false, err
	}
	if len(line) < 3 {
		return "", false, fmt.Errorf("short reply: %q", line)
	}
	switch line[0] {
	case '+':
		return line[1 : len(line)-2], true, nil
	case ':':
		return line[1 : len(line)-2], true, nil
	case '$':
		n, err := strconv.Atoi(line[1 : len(line)-2])
		if err != nil {
			return "", false, err
		}
		if n < 0 {
			return "", false, nil // nil bulk
		}
		buf := make([]byte, n+2)
		if _, err := io.ReadFull(r.rw, buf); err != nil {
			return "", false, err
		}
		return string(buf[:n]), true, nil
	case '-':
		return "", false, fmt.Errorf("redis error: %s", line[1:len(line)-2])
	default:
		return "", false, fmt.Errorf("unexpected reply type %q", line)
	}
}

func (r *RedisLease) roundTrip(args ...string) (string, bool, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if err := r.writeCommand(args...); err != nil {
		return "", false, err
	}
	return r.readReply()
}

// ---- LeaseBackend ----

// TryAcquire implements LeaseBackend: SET key token NX EX ttl.
func (r *RedisLease) TryAcquire(_ context.Context, key, token string, ttl time.Duration) (bool, error) {
	secs := int(ttl.Seconds())
	if secs < 1 {
		secs = 1
	}
	_, ok, err := r.roundTrip("SET", key, token, "NX", "EX", strconv.Itoa(secs))
	return ok, err
}

// Renew implements LeaseBackend: GET == token -> SET EX ttl.
func (r *RedisLease) Renew(_ context.Context, key, token string, ttl time.Duration) (bool, error) {
	got, ok, err := r.roundTrip("GET", key)
	if err != nil {
		return false, err
	}
	if !ok || got != token {
		return false, nil
	}
	secs := int(ttl.Seconds())
	if secs < 1 {
		secs = 1
	}
	_, ok, err = r.roundTrip("SET", key, token, "EX", strconv.Itoa(secs))
	return ok, err
}

// Release implements LeaseBackend: atomic owner-checked DEL via EVAL.
func (r *RedisLease) Release(_ context.Context, key, token string) error {
	_, _, err := r.roundTrip("EVAL", releaseScript, "1", key, token)
	return err
}

// Close implements LeaseBackend.
func (r *RedisLease) Close() error {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.conn != nil {
		err := r.conn.Close()
		r.conn = nil
		return err
	}
	return nil
}
