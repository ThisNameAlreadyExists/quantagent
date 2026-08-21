"""政策新闻源：免费 RSS + 财联社 API 预留。

RSS 覆盖：三大报（中证/上证/证券时报）、政府官网（证监会/发改委/央行/国务院）。
财联社电报 API 为付费服务（config/newsfeeds.cailianshe）。
"""

from __future__ import annotations

import re
import urllib.request
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class NewsItem:
    source: str
    title: str
    summary: str
    url: str
    published_at: str = ""


class NewsFeed(ABC):
    @abstractmethod
    def fetch(self) -> list[NewsItem]:
        ...


class RSSNewsFeed(NewsFeed):
    """RSS/Atom 订阅源（标准库实现，零依赖）。"""

    def __init__(self, url: str, source: str = "", timeout: float = 10.0):
        self.url = url
        self.source = source or url
        self.timeout = timeout

    def fetch(self) -> list[NewsItem]:
        try:
            with urllib.request.urlopen(self.url, timeout=self.timeout) as resp:
                return self.parse(resp.read().decode("utf-8", errors="replace"))
        except Exception:
            return []  # 抓取失败不阻塞流水线，告警日志另行记录

    @staticmethod
    def parse(xml_text: str) -> list[NewsItem]:
        """解析 RSS 2.0 / Atom 文本（可单测）。"""
        out: list[NewsItem] = []
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return []
        # 统一找 item（RSS）或 entry（Atom）
        for node in root.iter():
            if node.tag.split("}")[-1] not in ("item", "entry"):
                continue
            get = lambda tag: _text(node, tag)  # noqa: E731
            out.append(NewsItem(
                source="",
                title=get("title"),
                summary=get("description") or get("summary"),
                url=get("link"),
                published_at=get("pubDate") or get("published") or get("updated"),
            ))
        return out


def _text(node, tag: str) -> str:
    for child in node.iter():
        name = child.tag.split("}")[-1]
        if name != tag:
            continue
        if child.text and child.text.strip():
            return re.sub(r"\s+", " ", child.text).strip()
        if tag == "link":  # Atom: <link href="..."/> 用属性
            href = child.attrib.get("href") or child.attrib.get("url")
            if href:
                return href
    return ""


class MultiNewsFeed(NewsFeed):
    """聚合多个订阅源。"""

    def __init__(self, feeds: list[NewsFeed]):
        self.feeds = feeds

    def fetch(self) -> list[NewsItem]:
        out: list[NewsItem] = []
        for f in self.feeds:
            for item in f.fetch():
                item.source = item.source or getattr(f, "source", "")
                out.append(item)
        return out


def feeds_from_config(cfg_list: list[dict]) -> MultiNewsFeed:
    """从 config/system.json newsfeeds.rss 构建聚合源。"""
    return MultiNewsFeed([
        RSSNewsFeed(url=item.get("url", ""), source=item.get("name", ""))
        for item in cfg_list if item.get("url")
    ])
