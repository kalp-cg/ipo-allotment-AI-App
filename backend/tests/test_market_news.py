"""Market news: share name, positive / negative tag, tip-sheet filter (no network)."""

from __future__ import annotations

import unittest
from unittest import mock

from collectors.base import FetchResult
from collectors.news_collector import MARKET_RSS_FEEDS, collect_news, news_company, news_sentiment, validate_news_payload

RSS = """<rss><channel>
<item><title>HFCL bags Rs 800 crore order from BSNL</title><link>https://et.example/hfcl</link><pubDate>Mon, 07 Dec 2026 10:00:00 +0530</pubDate></item>
<item><title>SpiceJet Q2 Results: Net loss widens to Rs 705 crore</title><link>https://et.example/spicejet</link><pubDate>Mon, 07 Dec 2026 11:00:00 +0530</pubDate></item>
<item><title>Best 3 stocks to buy today: analyst recommends Havells</title><link>https://et.example/tips</link><pubDate>Mon, 07 Dec 2026 12:00:00 +0530</pubDate></item>
<item><title>M&amp;amp;M shares jump 5% on record SUV sales</title><link>https://et.example/tata</link><pubDate>Mon, 07 Dec 2026 09:00:00 +0530</pubDate></item>
</channel></rss>"""


class TestMarketNews(unittest.TestCase):
    def test_company_and_sentiment(self) -> None:
        cases = {
            "HFCL bags Rs 800 crore order from BSNL": ("HFCL", "positive"),
            "Adani Enterprises shares fall after SEBI probe report": ("Adani Enterprises", "negative"),
            "Zomato Q2 net profit jumps 3-fold": ("Zomato", "positive"),
            "IREDA board approves Rs 2,994 cr fundraise via QIP": ("IREDA", "neutral"),
            "Sensex, Nifty gain for third day": (None, "neutral"),
            "Coal India and Infosys among 5 stocks with highest dividend yield": (None, "positive"),
        }
        for headline, expected in cases.items():
            self.assertEqual((news_company(headline), news_sentiment(headline)), expected, headline)

    def test_market_feed_items_tagged_sorted_and_tips_dropped(self) -> None:
        url, source, official = MARKET_RSS_FEEDS[0]
        with mock.patch("collectors.news_collector.polite_fetch", return_value=FetchResult(ok=True, text=RSS)):
            payload, _ = collect_news([], rss_feeds=[(url, source, official)], use_live_network=True,
                                      robots=mock.Mock(), limiter=mock.Mock())
        items = payload["items"]
        self.assertEqual([i["company"] for i in items], ["SpiceJet", "HFCL", "M&M"])  # newest first, no tips
        self.assertEqual([i["sentiment"] for i in items], ["negative", "positive", "positive"])
        self.assertEqual({i["kind"] for i in items}, {"market"})
        self.assertEqual(items[2]["headline"], "M&M shares jump 5% on record SUV sales")  # double-escaped entities fixed
        self.assertEqual(validate_news_payload(payload), [])


if __name__ == "__main__":
    unittest.main()
