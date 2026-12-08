"""Day-wise category subscription (no network)."""

from __future__ import annotations

import unittest
from pathlib import Path

from collectors.base import FetchResult
from collectors.subscription_collector import attach_subscriptions, parse_day_wise, subscription_url

PAGE = (Path(__file__).parent / "fixtures" / "subscription_encube.html").read_text(encoding="utf-8")


def encube(**kw):
    ipo = {"id": "encube", "name": "Encube Ethicals", "status": "open", "dates": {"close": "2026-12-04"},
           "aggregator_url": "https://www.investorgain.com/gmp/encube-ethicals-ipo/2365/",
           "subscription": {"retail": 0.0, "nii": 0.0, "qib": 0.0, "total": 2.0}, "sources": {}}
    ipo.update(kw)
    return ipo


class TestSubscription(unittest.TestCase):
    def test_parse_day_rows(self) -> None:
        days = parse_day_wise(PAGE)
        self.assertEqual([d["day"] for d in days], ["Day 1", "Day 2"])
        self.assertEqual({k: days[1][k] for k in ("qib", "nii", "retail", "total")},
                         {"qib": 1.48, "nii": 5.68, "retail": 1.42, "total": 2.35})
        self.assertEqual(parse_day_wise("<html/>"), [])
        self.assertEqual(subscription_url("https://www.investorgain.com/gmp/x-ipo/1/"), "https://www.investorgain.com/subscription/x-ipo/1/")

    def test_attach_open_every_run_closed_once(self) -> None:
        asked = []
        def fetch(u):
            asked.append(u)
            return FetchResult(ok=True, text=PAGE)
        ipos = [encube()]
        attach_subscriptions(ipos, fetch, {}, [], "2026-12-05T04:00:00Z")
        self.assertEqual(ipos[0]["subscription"], {"retail": 1.42, "nii": 5.68, "qib": 1.48, "total": 2.35})
        self.assertFalse(ipos[0]["subscription_final"])
        closed = [encube(status="allotment_pending")]
        attach_subscriptions(closed, fetch, {}, [], "2026-12-05T04:00:00Z")
        self.assertTrue(closed[0]["subscription_final"])
        again = [encube(status="allotment_pending", subscription={"total": 2.35})]
        attach_subscriptions(again, fetch, {"encube": closed[0]}, [], "2026-12-05T04:00:00Z")
        self.assertEqual(len(asked), 2)  # final numbers kept, not fetched again
        self.assertEqual(again[0]["subscription"]["qib"], 1.48)


if __name__ == "__main__":
    unittest.main()
