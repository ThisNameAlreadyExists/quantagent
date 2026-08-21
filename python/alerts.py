"""Alert & notification: 企业微信 / 飞书 webhook cards with ASCII K-line
sparklines (chart-image service is a drop-in production upgrade)."""

from __future__ import annotations

import json
import urllib.request
from abc import ABC, abstractmethod

BLOCKS = "▁▂▃▄▅▆▇█"


def sparkline(values: list[float], width: int = 40) -> str:
    """Min/max-normalized unicode sparkline (K线卡片的文字形态)."""
    if not values:
        return ""
    if len(values) > width:
        step = len(values) / width
        sampled = [values[int(i * step)] for i in range(width)]
    else:
        sampled = values
    lo, hi = min(sampled), max(sampled)
    span = hi - lo or 1.0
    return "".join(BLOCKS[min(7, int((v - lo) / span * 8))] for v in sampled)


def kline_card(instrument: str, name: str, closes: list[float], title: str,
               extra: str = "") -> str:
    last = closes[-1] if closes else 0.0
    chg = (closes[-1] / closes[-2] - 1) * 100 if len(closes) > 1 and closes[-2] else 0.0
    lines = [
        f"**{title}**",
        f"标的：{name}（{instrument}）  最新：{last:.2f}  涨跌：{chg:+.2f}%",
        f"```{sparkline(closes)}```",
    ]
    if extra:
        lines.append(extra)
    return "\n".join(lines)


class AlertSink(ABC):
    @abstractmethod
    def send(self, title: str, markdown: str) -> bool: ...


class ConsoleSink(AlertSink):
    def send(self, title: str, markdown: str) -> bool:
        print(f"\n===== [ALERT] {title} =====")
        print(markdown)
        print("=" * 40)
        return True


class WebhookSink(AlertSink):
    """企业微信/飞书 群机器人 webhook (markdown 消息类型)."""

    def __init__(self, url: str = "", timeout: float = 5.0):
        self.url = url
        self.timeout = timeout

    def send(self, title: str, markdown: str) -> bool:
        if not self.url:
            return False
        payload = {"msgtype": "markdown",
                   "markdown": {"content": f"**{title}**\n{markdown}"}}
        req = urllib.request.Request(
            self.url, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status == 200
        except Exception:
            return False


class AlertBus:
    """Fan-out to every configured sink; a failure never raises."""

    def __init__(self, sinks: list[AlertSink] | None = None):
        self.sinks = sinks or [ConsoleSink()]

    def add(self, sink: AlertSink):
        self.sinks.append(sink)

    def send(self, title: str, markdown: str) -> list[bool]:
        return [s.send(title, markdown) for s in self.sinks]
