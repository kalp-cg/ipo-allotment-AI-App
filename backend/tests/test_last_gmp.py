"""GMP survives its source dropping it; quiet hours for pushes that can wait (no network)."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest import mock

from collectors import ipo_history
from collectors.base import FetchResult, make_source
from collectors.gmp_collector import keep_last_gmp
from collectors.ipo_history import collect_history, fill_archive_gmp
from collectors.push_notifier import push_events
from collectors.track_record import build_track_record, listed, similar

AT = "2026-12-21T23:02:00Z"


def quoted(**kw):
    return {"id": "carlsberg_india", "name": "Carlsberg India", "status": "allotment_pending", "gmp_inr": 110.0, "gmp_pct": 25.9,
            "gmp_updated_at": AT, "gmp_history": [{"date": "Dec 22", "gmp_inr": 110.0}],
            "sources": {"gmp": make_source("IPO Market GMP (unofficial)", False, AT)}, **kw}


class TestLastGmp(unittest.TestCase):
    def test_closed_ipo_keeps_last_gmp_and_its_time(self) -> None:
        now = {"id": "carlsberg_india", "status": "allotment_pending", "gmp_updated_at": "2026-12-22T07:00:00Z"}
        keep_last_gmp([now], {"carlsberg_india": quoted()}, {})
        self.assertEqual((now["gmp_inr"], now["gmp_pct"], now["gmp_updated_at"], now["sources"]["gmp"]["at"]), (110.0, 25.9, AT, AT))
        self.assertEqual(len(now["gmp_history"]), 1)

    def test_a_new_quote_wins_even_zero(self) -> None:
        now = quoted(gmp_inr=0.0, gmp_pct=0.0)
        keep_last_gmp([now], {"carlsberg_india": quoted()}, {"carlsberg_india": {"gmp_inr": 5}})
        self.assertEqual(now["gmp_inr"], 0.0)

    def test_placeholder_zero_is_not_a_quote(self) -> None:
        now = {"id": "carlsberg_india", "gmp_inr": 0, "gmp_pct": 0.0, "sources": {"gmp": make_source("Not Available", False, "t")}}
        keep_last_gmp([now], {"carlsberg_india": quoted()}, {})
        self.assertEqual(now["gmp_inr"], 110.0)

    def test_already_lost_gmp_comes_from_the_saved_file(self) -> None:
        now = {"id": "atomberg", "status": "listed", "gmp_inr": None}
        seed = {"atomberg": {"gmp_inr": 49.0, "gmp_pct": 9.2, "at": AT, "source": "InvestorGain GMP (unofficial)", "gmp_history": [{"date": "Dec 17"}]}}
        keep_last_gmp([now], {"atomberg": {"id": "atomberg", "gmp_inr": None}}, seed)
        self.assertEqual((now["gmp_inr"], now["sources"]["gmp"]["at"], len(now["gmp_history"])), (49.0, AT, 1))

    def test_history_rebuild_keeps_gmp_the_report_no_longer_shows(self) -> None:
        old = {"generated_at": "2026-12-15T00:00:00Z", "ipos": [{"id": "x", "name": "X", "gmp_inr": 7.0}]}
        fresh = [{"id": "x", "name": "X", "gmp_inr": None, "dates": {"listing": "2026-12-01"}}]
        with mock.patch.object(ipo_history, "polite_fetch", return_value=FetchResult(ok=True, text="page")), \
                mock.patch.object(ipo_history, "build_archive", return_value=fresh):
            payload, _ = collect_history(old, True, mock.Mock(), mock.Mock(), datetime(2026, 12, 22, tzinfo=timezone.utc))
        self.assertEqual(payload["ipos"][0]["gmp_inr"], 7.0)

    def test_newly_listed_ipo_takes_its_live_gmp(self) -> None:
        archive = [{"id": "carlsberg", "name": "Carlsberg India", "gmp_inr": None, "price_max": 440}, {"id": "old", "name": "Old One", "gmp_inr": None}]
        fill_archive_gmp(archive, [quoted()], {"old": 3.0})
        self.assertEqual([i["gmp_inr"] for i in archive], [110.0, 3.0])
        self.assertEqual(archive[0]["gmp_pct"], 25.0)

    def test_unknown_gmp_is_not_counted_as_no_gmp(self) -> None:
        archive = [{"id": f"i{n}", "name": f"I{n}", "category": "mainboard", "price_max": 100, "listing_gain_pct": n % 3 - 1,
                    "gmp_inr": None if n < 20 else 0.0, "dates": {"listing": f"2026-11-{n % 28 + 1:02d}"}} for n in range(40)]
        self.assertEqual([(g["label"], g["n"]) for g in build_track_record(archive, "t")["boards"]["mainboard"]["gmp"]], [("no GMP", 20)])
        track = similar({"id": "new", "name": "New", "category": "mainboard", "status": "allotment_pending", "gmp_pct": None}, listed(archive))
        self.assertEqual((track["label"], track["n"]), ("Mainboard IPOs", 40))


class TestQuietHours(unittest.TestCase):
    def test_new_ipo_waits_for_the_morning_and_goes_once(self) -> None:
        event = {"type": "new_ipo", "ipo_id": "a", "topics": ["new_ipo"], "title": "t", "body": "b"}
        out, log = [], {}

        def run(events, ts):
            return push_events(events, out.append, log, ts, now=datetime.fromisoformat(ts.replace("Z", "+00:00")))

        held = run([event], "2026-12-21T17:30:00Z")["retry"]  # 11 PM IST
        held = run(held, "2026-12-22T01:00:00Z")["retry"]  # 6:30 AM IST, already the next UTC day
        self.assertEqual(out, [])
        report = run(held, "2026-12-22T02:35:00Z")  # 8:05 AM IST
        self.assertEqual((report["sent"], "retry" in report, len(out)), (1, False, 1))
        self.assertEqual(run(held, "2026-12-23T03:00:00Z")["sent"], 0)

    def test_allotment_goes_at_night(self) -> None:
        event = {"type": "allotment_live", "ipo_id": "a", "topics": ["allotment_all"], "title": "t", "body": "b"}
        out = []
        push_events([event], out.append, {}, "2026-12-21T19:53:00Z", now=datetime(2026, 12, 21, 19, 53, tzinfo=timezone.utc))
        self.assertEqual(len(out), 1)


if __name__ == "__main__":
    unittest.main()
