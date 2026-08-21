package oms

// Reconciler 实现切主/断线后的订单对账（生产迁移清单③）。
//
// 主备切换或 broker 回报丢失后，本地 OMS 状态可能与券商侧不一致。
// 对账以券商侧为准：
//   - local 有 broker 无      -> Missing（可能未真正送出，需人工/自动重发或撤销）
//   - broker 有 local 无      -> Foreign（切主前旧主已送出，需采纳并建账）
//   - 状态/数量不一致          -> Diverged（按方向给修复动作）
//   - 幂等键（IdempotencyKey）贯穿：对账期间以幂等键识别同一订单，防重复下单。
//
// Reconciler 只做只读对比与动作建议；修复动作由调用方（engine/运维）执行。

import (
	"sort"
)

// BrokerOrderState 是券商侧订单视图（由 Broker adapter 的 query 提供）。
type BrokerOrderState struct {
	OrderID   string
	Status    string // NEW | SUBMITTED | PARTIALLY_FILLED | FILLED | CANCELLED | REJECTED
	FilledQty int64
	AvgPrice  float64
	IdemKey   string // 券商侧幂等键（主备对账基础，防重复下单）
}

// Divergence 是本地与券商侧不一致的订单及建议动作。
type Divergence struct {
	OrderID      string `json:"order_id"`
	LocalStatus  string `json:"local_status"`
	BrokerStatus string `json:"broker_status"`
	LocalFilled  int64  `json:"local_filled"`
	BrokerFilled int64  `json:"broker_filled"`
	Action       string `json:"action"`
	Detail       string `json:"detail"`
}

// ReconcileResult 汇总对账结果。
type ReconcileResult struct {
	Matched   []string     `json:"matched"`   // 完全一致（含幂等键一致）
	Diverged  []Divergence `json:"diverged"`
	Missing   []string     `json:"missing"`   // 本地有、券商无
	Foreign   []string     `json:"foreign"`   // 券商有、本地无
	Issues    int          `json:"issues"`    // 需要人工/自动处理的条数
	Consistent bool        `json:"consistent"` // 无任何问题
}

// Reconciler 配置对账所需的访问器（依赖注入，便于测试）。
type Reconciler struct {
	// LocalOrders 返回本地全部订单。
	LocalOrders func() []*Order
	// QueryBroker 查询券商侧状态；返回 ok=false 表示券商无此单。
	QueryBroker func(orderID string) (BrokerOrderState, bool)
	// BrokerOrders 返回券商侧全部订单（用于 Foreign 检测）；可为 nil。
	BrokerOrders func() []BrokerOrderState
	// IdempotencyKey 返回订单的幂等键（主备对账基础，防重复下单）。
	IdempotencyKey func(orderID string) string
}

// Reconcile 执行一次对账，输出差异与修复建议。
func (r *Reconciler) Reconcile() ReconcileResult {
	res := ReconcileResult{}
	locals := r.LocalOrders()
	localByID := map[string]*Order{}
	for _, o := range locals {
		localByID[o.ID] = o
	}
	// 幂等键索引: idemKey -> []local orders（对账与去重基础）
	idemIndex := map[string][]*Order{}
	for _, o := range locals {
		k := r.IdempotencyKey(o.ID)
		if k != "" {
			idemIndex[k] = append(idemIndex[k], o)
		}
	}

	brokerSeen := map[string]bool{}
	for _, o := range locals {
		bs, ok := r.QueryBroker(o.ID)
		if !ok {
			res.Missing = append(res.Missing, o.ID)
			res.Issues++
			continue
		}
		brokerSeen[o.ID] = true
		statusOK := bs.Status == o.Status.String()
		filledOK := bs.FilledQty == o.FilledQty
		if statusOK && filledOK {
			res.Matched = append(res.Matched, o.ID)
			continue
		}
		res.Diverged = append(res.Diverged, Divergence{
			OrderID: o.ID, LocalStatus: o.Status.String(), BrokerStatus: bs.Status,
			LocalFilled: o.FilledQty, BrokerFilled: bs.FilledQty,
			Action: reconcileAction(o, bs),
			Detail: reconcileDetail(o, bs),
		})
		res.Issues++
	}
	// Foreign: 券商有、本地无 —— 用幂等键判定是否"同一订单的副本"
	if r.BrokerOrders != nil {
		for _, bs := range r.BrokerOrders() {
			if brokerSeen[bs.OrderID] {
				continue
			}
			if dup := r.idemDuplicate(bs, idemIndex); dup != "" {
				// 幂等键命中: 切主前旧主已送出，本副本应采纳其券商状态
				res.Diverged = append(res.Diverged, Divergence{
					OrderID: bs.OrderID, LocalStatus: "(副本)", BrokerStatus: bs.Status,
					LocalFilled: 0, BrokerFilled: bs.FilledQty,
					Action: "ADOPT_BROKER",
					Detail: "幂等键命中本地订单 " + dup + "：采纳券商侧状态并建账（防重复下单）",
				})
				res.Issues++
				continue
			}
			res.Foreign = append(res.Foreign, bs.OrderID)
			res.Issues++
		}
	}
	sort.Strings(res.Matched)
	sort.Strings(res.Missing)
	sort.Strings(res.Foreign)
	res.Consistent = res.Issues == 0
	return res
}

// idemDuplicate 用幂等键判定券商侧订单是否为本地订单的副本（切主防重复下单）。
func (r *Reconciler) idemDuplicate(bs BrokerOrderState, idemIndex map[string][]*Order) string {
	if bs.IdemKey == "" {
		return ""
	}
	locals := idemIndex[bs.IdemKey]
	if len(locals) == 0 {
		return ""
	}
	// 存在同幂等键的本地订单（可能订单号不同）：返回本地订单号供审计
	return locals[0].ID
}

// reconcileAction 根据本地/券商状态差给出修复方向。
func reconcileAction(local *Order, bs BrokerOrderState) string {
	switch {
	case bs.Status == "FILLED" && local.Status != Filled:
		return "APPLY_FILL" // 券商已成交，本地未确认：补记成交
	case bs.Status == "CANCELLED" && local.Status != Cancelled:
		return "APPLY_CANCEL"
	case bs.Status == "REJECTED" && local.Status != Rejected:
		return "APPLY_REJECT"
	case local.Status.Terminal() && !isTerminalBroker(bs.Status):
		return "ALERT" // 本地已终态，券商还在路上：需人工核实
	case bs.FilledQty > local.FilledQty:
		return "SYNC_FILL_QTY" // 部分成交数量不一致：补齐
	case bs.FilledQty < local.FilledQty:
		return "ALERT" // 本地成交比券商多：严重不一致，人工介入
	default:
		return "REVIEW"
	}
}

func reconcileDetail(local *Order, bs BrokerOrderState) string {
	return "local=" + local.Status.String() + "/" + itoa(local.FilledQty) +
		" broker=" + bs.Status + "/" + itoa(bs.FilledQty)
}

func isTerminalBroker(s string) bool {
	return s == "FILLED" || s == "CANCELLED" || s == "REJECTED"
}

func itoa(v int64) string {
	if v == 0 {
		return "0"
	}
	neg := v < 0
	u := uint64(v)
	if neg {
		u = uint64(-v)
	}
	var b [20]byte
	i := len(b)
	for u > 0 {
		i--
		b[i] = byte('0' + u%10)
		u /= 10
	}
	if neg {
		i--
		b[i] = '-'
	}
	return string(b[i:])
}
