"""One-year IPO history (fixture-based, no network)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from collectors import ipo_history
from collectors.base import FetchResult
from collectors.ipo_history import (
    backfill_logo_urls,
    build_archive,
    carry_registrar_metadata,
    collect_history,
    parse_history_records,
    validate_history_payload,
)
from collectors.logo_mirror import mirror_logos

PAGE = (Path(__file__).parent / "fixtures" / "ipo_history_2026.html").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 6, 6, 0, tzinfo=timezone.utc)


class TestIpoHistory(unittest.TestCase):
    def test_parses_next_js_rows(self) -> None:
        self.assertEqual(len(parse_history_records(PAGE)), 5)
        self.assertEqual(parse_history_records("<html>no data</html>"), [])

    def test_bharat_coking_coal_record(self) -> None:
        ipos = {i["id"]: i for i in build_archive([PAGE], NOW, "2026-12-06T06:00:00Z")}
        b = ipos["bharat_coking_coal"]
        self.assertEqual(b["name"], "Bharat Coking Coal")
        self.assertEqual(b["category"], "mainboard")
        self.assertEqual(b["status"], "listed")
        self.assertEqual(b["dates"], {"listing": "2026-01-19"})
        self.assertEqual((b["price_max"], b["issue_size_cr"], b["subscription_total"]), (23.0, 1068.78, 143.85))
        self.assertEqual((b["listing_price"], b["listing_gain_pct"]), (45.0, 95.65))
        self.assertEqual((b["ltp"], b["ltp_gain_pct"]), (30.39, 32.13))
        self.assertEqual(b["aggregator_url"], "https://www.investorgain.com/gmp/bharat-coking-coal-ipo/1580/")
        self.assertEqual(ipos["defrail_technologies"]["category"], "sme")  # SME badge stripped from name

    def test_window_and_newest_first(self) -> None:
        ipos = build_archive([PAGE], NOW, "t")
        dates = [i["dates"]["listing"] for i in ipos]
        self.assertEqual(dates, sorted(dates, reverse=True))
        late = datetime(2027, 1, 25, tzinfo=timezone.utc)  # Jan 2026 listings now older than 365 days
        self.assertNotIn("bharat_coking_coal", {i["id"] for i in build_archive([PAGE], late, "t")})
        self.assertEqual(validate_history_payload({"ipos": ipos}), [])

    def test_fetches_at_most_daily_and_keeps_previous_on_failure(self) -> None:
        fresh = {"generated_at": "2026-12-06T01:00:00Z", "ipos": [{"id": "x", "name": "X", "dates": {"listing": "2026-12-01"}}]}
        with mock.patch.object(ipo_history, "polite_fetch") as fetch:
            payload, status = collect_history(fresh, True, robots=mock.Mock(), limiter=mock.Mock(), now_utc=NOW)
            fetch.assert_not_called()
        self.assertIs(payload, fresh)

        stale = dict(fresh, generated_at="2026-12-04T01:00:00Z")
        with mock.patch.object(ipo_history, "polite_fetch", return_value=FetchResult(ok=False, error="HTTP 503")):
            payload, status = collect_history(stale, True, robots=mock.Mock(), limiter=mock.Mock(), now_utc=NOW)
        self.assertIs(payload, stale)
        self.assertFalse(status["ok"])

        with mock.patch.object(ipo_history, "polite_fetch", return_value=FetchResult(ok=True, text=PAGE)) as fetch:
            payload, status = collect_history(stale, True, robots=mock.Mock(), limiter=mock.Mock(), now_utc=NOW)
        # Dec 2026: the 365-day window reaches back into 2025, so both years are requested.
        self.assertEqual([c.args[0][-4:] for c in fetch.call_args_list], ["2026", "2025"])
        self.assertTrue(status["ok"])
        self.assertIn("bharat_coking_coal", {i["id"] for i in payload["ipos"]})

    def test_logo_backfill_budget_marks_and_retries(self) -> None:
        ipos = build_archive([PAGE], NOW, "t")
        pages = {
            "https://www.investorgain.com/ipo/bharat-coking-coal-ipo/1580/": FetchResult(
                ok=True,
                text='<script type="application/ld+json">{"image": "https://www.chittorgarh.net/images/ipo/bharat-coal-logo.png"}</script>',
            ),
        }
        asked = []

        def fetch(url: str) -> FetchResult:
            asked.append(url)
            return pages.get(url, FetchResult(ok=False, error="HTTP 503") if "defrail" in url else FetchResult(ok=True, text="<html/>"))

        warnings = backfill_logo_urls(ipos, fetch, budget=10)
        by_id = {i["id"]: i for i in ipos}
        self.assertEqual(by_id["bharat_coking_coal"]["profile"], {"logo_url": "https://www.chittorgarh.net/images/ipo/bharat-coal-logo.png"})
        self.assertTrue(any("defrail" in w for w in warnings))  # network failure: retried next run
        self.assertNotIn("logo_lookup_failed", by_id["defrail_technologies"])
        no_logo = [i for i in ipos if i.get("logo_lookup_failed")]
        self.assertEqual(len(no_logo), len(ipos) - 2)  # page loaded, no logo: never asked again

        self.assertIsNone(no_logo[0]["lead_manager"])  # looked, not stated: not asked again either
        asked.clear()
        backfill_logo_urls(ipos, fetch, budget=10)
        self.assertEqual(len(asked), 1)  # only Defrail is retried
        self.assertEqual(backfill_logo_urls(build_archive([PAGE], NOW, "t"), fetch, budget=1), [])
        self.assertEqual(len(asked), 2)  # budget respected

    def test_rebuild_keeps_found_logos(self) -> None:
        old = build_archive([PAGE], NOW, "t")
        for i in old:
            if i["id"] == "bharat_coking_coal":
                i.update(profile={"logo_url": "u"}, logo="logos/bharat_coking_coal.png")
        stale = {"generated_at": "2026-12-04T01:00:00Z", "ipos": old}
        with mock.patch.object(ipo_history, "polite_fetch", return_value=FetchResult(ok=True, text=PAGE)):
            payload, _ = collect_history(stale, True, robots=mock.Mock(), limiter=mock.Mock(), now_utc=NOW)
        bccl = next(i for i in payload["ipos"] if i["id"] == "bharat_coking_coal")
        self.assertEqual((bccl["profile"], bccl["logo"]), ({"logo_url": "u"}, "logos/bharat_coking_coal.png"))

    def test_mirroring_live_and_history_together_keeps_history_logos(self) -> None:
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            live = [{"id": "a_j_packaging", "profile": {"logo_url": "https://x/aj.png"}}]
            history = [{"id": "bharat_coking_coal", "profile": {"logo_url": "https://x/bccl.png"}}]
            mirror_logos(live + history, out, fetch=lambda url: (png, "image/png", None))
            mirror_logos(live + history, out, fetch=lambda url: (None, None, "not called"))
            self.assertEqual(sorted(p.name for p in (out / "logos").iterdir()), ["a_j_packaging.png", "bharat_coking_coal.png"])
            self.assertEqual(history[0]["logo"], "logos/bharat_coking_coal.png")


class TestPriceRefresh(unittest.TestCase):
    def test_prices_refresh_every_30_min_on_weekdays_until_midnight(self) -> None:
        prev = {"generated_at": "2026-12-07T04:00:00Z", "ipos": [{"id": "x", "name": "X", "dates": {"listing": "2026-12-01"}}]}
        market = datetime(2026, 12, 7, 4, 45, tzinfo=timezone.utc)  # Mon 10:15 IST, 45 min old
        evening = datetime(2026, 12, 7, 16, 30, tzinfo=timezone.utc)  # Mon 22:00 IST: the day's closing price is in
        night = datetime(2026, 12, 7, 20, 0, tzinfo=timezone.utc)  # Tue 01:30 IST
        weekend = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
        with mock.patch.object(ipo_history, "polite_fetch", return_value=FetchResult(ok=True, text=PAGE)) as fetch:
            payload, _ = collect_history(prev, True, robots=mock.Mock(), limiter=mock.Mock(), now_utc=market)
            self.assertTrue(fetch.called)
            bccl = next(i for i in payload["ipos"] if i["id"] == "bharat_coking_coal")
            self.assertEqual(bccl["ltp"], 30.39)
            self.assertIn("ltp_at", bccl)
            fetch.reset_mock()
            collect_history(prev, True, robots=mock.Mock(), limiter=mock.Mock(), now_utc=evening)
            self.assertTrue(fetch.called)
            fetch.reset_mock()
            collect_history(prev, True, robots=mock.Mock(), limiter=mock.Mock(), now_utc=night)
            collect_history({**prev, "generated_at": "2026-12-05T04:00:00Z"}, True, robots=mock.Mock(), limiter=mock.Mock(), now_utc=weekend)
            fetch.assert_not_called()

    def test_carry_registrar_metadata_and_rebuild_retention(self) -> None:
        archive = build_archive([PAGE], NOW, "t")
        live = [{
            "id": "bharat_coking_coal",
            "name": "Bharat Coking Coal",
            "registrar": "MUFG Intime India",
            "adapter_id": "mufg_intime",
            "registrar_url": "https://in.mpms.mufg.com/Initial_Offer/public-issues.html",
            "registrar_company_id": "90123",
            "lot_size": 65,
        }]
        carry_registrar_metadata(archive, live)
        bccl = next(i for i in archive if i["id"] == "bharat_coking_coal")
        self.assertEqual((bccl["adapter_id"], bccl["registrar_company_id"], bccl["lot_size"]), ("mufg_intime", "90123", 65))

        stale = {"generated_at": "2026-12-04T01:00:00Z", "ipos": archive}
        with mock.patch.object(ipo_history, "polite_fetch", return_value=FetchResult(ok=True, text=PAGE)):
            rebuilt, _ = collect_history(stale, True, robots=mock.Mock(), limiter=mock.Mock(), now_utc=NOW)
        bccl2 = next(i for i in rebuilt["ipos"] if i["id"] == "bharat_coking_coal")
        self.assertEqual((bccl2["adapter_id"], bccl2["registrar_company_id"], bccl2["lot_size"]), ("mufg_intime", "90123", 65))

        # Upgrading from generic_manual placeholder URL replaces mismatched exchange registrar_url cleanly.
        bccl2["adapter_id"] = "generic_manual"
        bccl2["registrar"] = "Check RHP / Exchange"
        bccl2["registrar_url"] = "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx"
        carry_registrar_metadata([bccl2], live)
        self.assertEqual(bccl2["adapter_id"], "mufg_intime")
        self.assertEqual(bccl2["registrar_url"], "https://in.mpms.mufg.com/Initial_Offer/public-issues.html")


if __name__ == "__main__":
    unittest.main()
