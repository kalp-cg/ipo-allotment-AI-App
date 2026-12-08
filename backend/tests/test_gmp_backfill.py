"""GMP chart backfill from the aggregator's day-wise GMP table (no network)."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from collectors import ipo_collector
from collectors.base import FetchResult

PAGE = (Path(__file__).parent / "fixtures" / "gmp_day_rows_encube.html").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)


def ipo(**kw):
    base = {"id": "encube", "status": "open", "aggregator_url": "https://www.investorgain.com/gmp/encube-ethicals-ipo/2365/",
            "gmp_history": [{"date": "Dec 06", "gmp_inr": 220.0, "gmp_pct": 33.5}]}
    base.update(kw)
    return base


class TestGmpBackfill(unittest.TestCase):
    def run_backfill(self, ipos, previous=None):
        errors = []
        with mock.patch.object(ipo_collector, "polite_fetch", return_value=FetchResult(ok=True, text=PAGE)) as fetch:
            ipo_collector._backfill_gmp_history(ipos, mock.Mock(), mock.Mock(), errors, previous or {}, NOW)
        return fetch.call_count, errors

    def test_fills_days_and_keeps_our_latest_reading(self) -> None:
        ipos = [ipo()]
        calls, _ = self.run_backfill(ipos)
        hist = ipos[0]["gmp_history"]
        self.assertEqual(calls, 1)
        self.assertEqual([p["date"] for p in hist], ["Nov 30", "Dec 01", "Dec 02", "Dec 03", "Dec 04", "Dec 05", "Dec 06"])
        self.assertEqual(hist[0], {"date": "Nov 30", "gmp_inr": 166.0, "gmp_pct": 25.27})
        self.assertEqual(hist[-1]["gmp_inr"], 220.0)  # our same-day reading wins
        self.assertEqual(ipos[0]["gmp_backfilled_on"], "2026-12-06")

    def test_once_a_day_only_live_ipos_and_budget(self) -> None:
        done = [ipo()]
        calls, _ = self.run_backfill(done, previous={"encube": {"gmp_backfilled_on": "2026-12-06"}})
        self.assertEqual(calls, 0)
        self.assertEqual(self.run_backfill([ipo(status="listed")])[0], 0)
        many = [ipo(id=f"i{n}") for n in range(10)]
        self.assertEqual(self.run_backfill(many)[0], ipo_collector.GMP_BACKFILL_PER_RUN)


if __name__ == "__main__":
    unittest.main()
