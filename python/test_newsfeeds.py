import unittest

from newsfeeds import MultiNewsFeed, NewsItem, RSSNewsFeed

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>证监会</title>
<item><title>证监会发布程序化交易新规</title><link>http://a/1</link>
<description>规范高频交易申报与撤单，保护中小投资者</description>
<pubDate>Mon, 02 Jun 2025 08:00:00 GMT</pubDate></item>
<item><title>支持半导体产业发展</title><link>http://a/2</link>
<description>加大研发投入与补贴</description>
<pubDate>Mon, 02 Jun 2025 09:00:00 GMT</pubDate></item>
</channel></rss>"""

ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>发改委</title>
<entry><title>发改委政策</title><link href="http://b/1"/>
<summary>新能源汽车下乡与充电桩建设</summary>
<updated>2025-06-02T08:00:00Z</updated></entry>
</feed>"""


class TestNewsFeeds(unittest.TestCase):

    def test_rss_parse(self):
        items = RSSNewsFeed.parse(RSS)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].title, "证监会发布程序化交易新规")
        self.assertIn("高频交易", items[0].summary)
        self.assertEqual(items[0].url, "http://a/1")
        self.assertIn("2025", items[0].published_at)

    def test_atom_parse(self):
        items = RSSNewsFeed.parse(ATOM)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "发改委政策")
        self.assertIn("新能源汽车", items[0].summary)
        self.assertEqual(items[0].url, "http://b/1")

    def test_parse_garbage_returns_empty(self):
        self.assertEqual(RSSNewsFeed.parse("<not-xml"), [])

    def test_multi_feed_aggregates(self):
        class FakeFeed:
            source = "fake"

            def fetch(self):
                return [NewsItem("fake", "t1", "s1", "u1", "now")]

        m = MultiNewsFeed([FakeFeed(), FakeFeed()])
        items = m.fetch()
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].source, "fake")


if __name__ == "__main__":
    unittest.main()
