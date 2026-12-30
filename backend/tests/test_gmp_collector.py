"""Unofficial GMP report parser + merge (fixture-based, no network)."""

from __future__ import annotations

import unittest
from unittest import mock
from datetime import datetime, timezone
from pathlib import Path

from collectors.base import FetchResult
from collectors.gmp_collector import (
    GMP_REPORT_URL,
    IPOMARKET_GMP_URL,
    decode_cf_email,
    fill_gmp_rows,
    merge_gmp_rows,
    parse_gmp_report,
    parse_ipomarket_gmp,
)
from collectors.ipo_aggregator_sync import NO_LINKS, _merge_live_gmp

FIXTURE = (Path(__file__).parent / "fixtures" / "gmp_report.html").read_text(encoding="utf-8")
IPOMARKET = (Path(__file__).parent / "fixtures" / "gmp_ipomarket.html").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 6, 6, 0, tzinfo=timezone.utc)


class TestGmpParser(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = {r["name"]: r for r in parse_gmp_report(FIXTURE, now_utc=NOW)}

    def test_announced_ipo_without_a_price_is_kept(self) -> None:
        """Atomberg, 2026-12-07: announced with dates only, skipped, so nobody was notified."""
        r = self.rows["Social Worth Technologies"]
        self.assertEqual((r["status"], r["price_max"], r["lot_size"], "open" in r["dates"]), ("upcoming", 0, 0, True))
        self.assertEqual(len(self.rows), 6)

    def test_open_mainboard_row(self) -> None:
        r = self.rows["Encube Ethicals"]
        self.assertEqual(r["category"], "mainboard")
        self.assertEqual(r["status"], "open")
        self.assertEqual((r["gmp_inr"], r["gmp_pct"]), (228.0, 34.7))
        self.assertEqual(r["subscription_total"], 2.35)
        self.assertEqual((r["price_max"], r["lot_size"]), (657.0, 22))
        self.assertEqual(r["issue_size_cr"], 2830.79)
        self.assertEqual(
            r["dates"],
            {"open": "2026-12-03", "close": "2026-12-07", "allotment": "2026-12-08", "listing": "2026-12-10"},
        )
        self.assertEqual(r["updated_at"], "2026-12-05T18:07:00Z")  # 5-Dec 23:37 IST

    def test_links_moved_from_gmp_to_ipo(self) -> None:
        """28 Dec 2026: every link changed, nothing was found and nobody was told."""
        moved = FIXTURE.replace('href="/gmp/', 'href="/ipo/')
        self.assertNotEqual(moved, FIXTURE)
        links = [r["detail_url"] for r in parse_gmp_report(moved, now_utc=NOW)]
        self.assertEqual(links, [r["detail_url"] for r in parse_gmp_report(FIXTURE, now_utc=NOW)])
        self.assertTrue(any("/gmp/" in (u or "") for u in links))
        errors: list[str] = []
        page = FetchResult(ok=True, text=FIXTURE.replace('href="/gmp/', 'href="/new/'))
        _merge_live_gmp([], None, None, "2026-12-06T06:00:00Z", errors, {}, now_utc=NOW, fetch_fn=lambda *a, **k: page)
        self.assertTrue(errors and errors[0].startswith(NO_LINKS))

    def test_sme_without_gmp_and_upcoming(self) -> None:
        r = self.rows["Aditya Creative Ornaments"]
        self.assertEqual((r["category"], r["status"], r["gmp_inr"]), ("sme", "upcoming", None))

    def test_allotted_and_listed_states(self) -> None:
        aj = self.rows["A J Packaging"]
        self.assertEqual(aj["status"], "allotment_out")
        self.assertTrue(aj["registrar_url"].startswith("https://in.mpms.mufg.com/"))
        food = self.rows["Foodlink F&B Holdings"]
        self.assertEqual(food["status"], "listed")
        self.assertEqual(food["listing_price"], 192.0)

    def test_cloudflare_obfuscation_decodes(self) -> None:
        self.assertEqual(decode_cf_email("3d717d0c040f130d0d"), "L@192.00")

    def test_year_rolls_back_for_december_dates_seen_in_january(self) -> None:
        jan = datetime(2027, 1, 3, 6, 0, tzinfo=timezone.utc)
        rows = parse_gmp_report(FIXTURE, now_utc=jan)
        self.assertEqual(next(r for r in rows if r["name"] == "Encube Ethicals")["dates"]["open"], "2026-12-03")


class TestGmpMerge(unittest.TestCase):
    def test_merge_enriches_matching_exchange_row_and_adds_unknown_ones(self) -> None:
        ts = "2026-12-06T06:00:00Z"
        exchange = [
            {
                "id": "encube_ethicals",
                "name": "Encube Ethicals Ltd",
                "aliases": ["Encube Ethicals Ltd"],
                "category": "mainboard",
                "status": "open",
                "price_min": 625.0,
                "price_max": 657.0,
                "lot_size": 22,
                "subscription": {"retail": 0.0, "nii": 0.0, "qib": 0.0, "total": 0.0},
                "dates": {"open": "2026-12-03", "close": "2026-12-07"},
                "sources": {"price_band": {"name": "NSE Live API", "official": True, "at": ts}},
                "data_origin": "live",
            }
        ]
        previous = {"encube_ethicals": [{"date": "Dec 05", "gmp_inr": 204, "gmp_pct": 31.0}]}
        merge_gmp_rows(exchange, parse_gmp_report(FIXTURE, now_utc=NOW), ts, previous_history=previous)

        enc = exchange[0]
        self.assertEqual(enc["price_min"], 625.0)  # official exchange facts are never overwritten
        self.assertEqual(enc["gmp_inr"], 228.0)
        self.assertFalse(enc["sources"]["gmp"]["official"])
        self.assertEqual(enc["dates"]["allotment"], "2026-12-08")  # gap filled
        self.assertEqual(enc["subscription"]["total"], 2.35)
        self.assertFalse(enc["sources"]["subscription"]["official"])
        self.assertEqual([p["date"] for p in enc["gmp_history"]], ["Dec 05", "Dec 06"])

        added = {i["name"] for i in exchange[1:]}
        self.assertIn("Veritas Finance", added)
        veritas = next(i for i in exchange if i["name"] == "Veritas Finance")
        self.assertEqual(veritas["data_origin"], "live")
        self.assertFalse(veritas["sources"]["price_band"]["official"])
        self.assertEqual(veritas["price_min"], veritas["price_max"])  # band low end unknown: not invented

    def test_same_day_rerun_replaces_todays_history_point(self) -> None:
        ipos: list[dict] = []
        rows = parse_gmp_report(FIXTURE, now_utc=NOW)
        merge_gmp_rows(ipos, rows, "2026-12-06T06:00:00Z", previous_history={})
        first = {i["id"]: i["gmp_history"] for i in ipos}
        again: list[dict] = []
        merge_gmp_rows(again, rows, "2026-12-06T09:00:00Z", previous_history=first)
        for ipo in again:
            self.assertEqual(len(ipo["gmp_history"]), len(first[ipo["id"]]))


class TestAllotmentBadge(unittest.TestCase):
    def test_ipoji_label_covers_a_blocked_registrar(self) -> None:
        from unittest import mock
        from datetime import datetime, timezone
        from collectors import ipo_collector
        from collectors.base import FetchResult

        def status_after(label, slug="monomark-engineering-ipo", allotment="2026-12-07", previous=None):
            ipo = {"id": "monomark_engineering", "status": "allotment_pending", "dates": {"allotment": allotment}}
            page = f'<section data-ipo-slug="{slug}" data-ipo-status="{label}">'
            with mock.patch.object(ipo_collector, "polite_fetch", return_value=FetchResult(ok=True, text=page)) as fetch:
                ipo_collector._check_allotment_badges([ipo], None, None, "ts", previous or {}, now_utc=datetime(2026, 12, 7, 14, tzinfo=timezone.utc))
            return ipo["status"], fetch.call_count

        self.assertEqual(status_after("Allotment Out"), ("allotment_out", 1))
        self.assertEqual(status_after("Allotment Awaited"), ("allotment_pending", 1))
        self.assertEqual(status_after("Allotment Out", slug="other-ipo"), ("allotment_pending", 1))
        self.assertEqual(status_after("Allotment Out", allotment="2026-12-08"), ("allotment_pending", 0))
        self.assertEqual(status_after("Allotment Out", previous={"monomark_engineering": {"allotment_live": True}})[1], 0)


class TestHalfLoadedPage(unittest.TestCase):
    def test_missing_ipo_is_kept_and_its_allotment_still_notifies(self) -> None:
        from datetime import datetime, timezone
        from unittest import mock
        from collectors import ipo_collector as c
        from collectors.base import FetchResult
        from collectors.push_notifier import detect_events

        now = datetime(2026, 12, 8, 10, tzinfo=timezone.utc)
        row = lambda i, st="allotment_pending", **kw: {  # noqa: E731
            "id": i, "name": i.title() + " Industries", "status": st, "data_origin": "live", "allotment_live": False, "sources": {"x": {}},
            "dates": {"open": "2026-12-03", "close": "2026-12-07", "allotment": "2026-12-08", "listing": "2026-12-10"}, **kw}
        prev = {i["id"]: i for i in [
            row("encube"), row("vishwas"), row("old", "listed"),
            row("gone", missing_since="2026-12-05T10:00:00Z"), row("past", dates={"listing": "2026-12-07"})]}
        ipos, errors = [row("vishwas")], []
        c._keep_missing(ipos, prev, "2026-12-08T10:00:00Z", errors, now)
        self.assertEqual([i["id"] for i in ipos], ["vishwas", "encube"])
        self.assertEqual(ipos[1]["missing_since"], "2026-12-08T10:00:00Z")
        self.assertEqual(len(errors), 1)
        # The report timed out and only another site answered: listed IPOs stay too, with their bids.
        half, down = [row("vishwas")], ["GMP report: The read operation timed out"]
        prev["old"]["day_wise_subscription"] = [{"day": "Day 3", "total": 9.69}]
        c._keep_missing(half, prev, "2026-12-08T10:00:00Z", down, now)
        self.assertEqual([i["id"] for i in half], ["vishwas", "encube", "old", "past"])
        self.assertEqual(half[2]["day_wise_subscription"][0]["total"], 9.69)
        back = {"ipos": [row("encube", "allotment_out", allotment_live=True)]}
        self.assertEqual([e["type"] for e in detect_events({"ipos": ipos}, back)], ["allotment_live"])
        # The source is completely down: still a failed run (the last file stays), not a run full of old data.
        with mock.patch.object(c, "polite_fetch", return_value=FetchResult(ok=False, error="503")), \
                mock.patch.object(c, "_sync_live_registrar_dropdowns"):
            payload, _ = c.collect_ipos(True, previous_payload={"ipos": list(prev.values())}, now_utc=now)
        self.assertTrue(c.validate_ipos_payload(payload))


class TestRegistrarBinding(unittest.TestCase):
    def _ipo(self, status: str, allotment: str, adapter: str = "generic_manual") -> dict:
        return {
            "id": "matangi",
            "name": "Matangi Rubber",
            "status": status,
            "adapter_id": adapter,
            "dates": {"allotment": allotment},
            "sources": {},
        }

    def test_discovers_registrar_and_flips_only_after_allotment_date(self) -> None:
        from collectors.ipo_collector import _bind_registrar_matches

        lists = {"kfintech": [("11", "ENCUBE ETHICALS LIMITED")], "mufg_intime": [("2201", "MATANGI RUBBER LIMITED")]}
        due = self._ipo("allotment_pending", "2026-12-04")
        _bind_registrar_matches([due], lists, "ts", now_utc=NOW)
        self.assertEqual((due["adapter_id"], due["registrar_company_id"], due["status"]), ("mufg_intime", "2201", "allotment_out"))
        self.assertTrue(due["allotment_live"])

        early = self._ipo("allotment_pending", "2026-12-09")
        _bind_registrar_matches([early], lists, "ts", now_utc=NOW)
        self.assertEqual(early["status"], "allotment_pending")  # listed in dropdown, but BoA date not reached

        still_open = self._ipo("open", "2026-12-04")
        _bind_registrar_matches([still_open], lists, "ts", now_utc=NOW)
        self.assertEqual(still_open["status"], "open")
        self.assertEqual(still_open["registrar_company_id"], "2201")



class TestIpoMarketBackup(unittest.TestCase):
    """InvestorGain dropped GMP from its pages on 17 Dec 2026; ipomarket.in fills it in."""

    NOW = datetime(2026, 12, 17, 7, 0, tzinfo=timezone.utc)
    TS = "2026-12-17T07:00:00Z"

    def test_parses_both_tables_and_skips_the_rest(self) -> None:
        rows = {r["name"]: r for r in parse_ipomarket_gmp(IPOMARKET, now_utc=self.NOW)}
        self.assertEqual(set(rows), {"Carlsberg India", "Weak Start Ltd", "Dasra Healthcare"})  # no '—', no listed table
        self.assertEqual(rows["Carlsberg India"], {"name": "Carlsberg India", "gmp_inr": 90.0, "gmp_pct": 21.18,
                                                   "updated_at": "2026-12-17T06:00:00Z"})  # 11:30 IST
        self.assertEqual((rows["Weak Start Ltd"]["gmp_inr"], rows["Weak Start Ltd"]["gmp_pct"]), (-5.0, -4.76))

    def test_fills_only_ipos_the_first_source_gave_none(self) -> None:
        ipos = [
            {"id": "carlsberg", "name": "Carlsberg India Limited"},
            {"id": "dasra", "name": "Dasra Healthcare", "gmp_inr": 40.0, "gmp_pct": 20.0},
            {"id": "other", "name": "Not On The Page"},
        ]
        rows = parse_ipomarket_gmp(IPOMARKET, now_utc=self.NOW)
        filled = fill_gmp_rows(ipos, rows, self.TS, {"carlsberg": [{"date": "Dec 16", "gmp_inr": 80, "gmp_pct": 18.8}]},
                               have={"dasrahealthcare"})
        self.assertEqual(filled, 1)
        carlsberg, dasra, other = ipos
        self.assertEqual((carlsberg["gmp_inr"], carlsberg["gmp_pct"]), (90.0, 21.18))
        self.assertEqual(carlsberg["sources"]["gmp"]["name"], "IPO Market GMP (unofficial)")
        self.assertEqual([p["date"] for p in carlsberg["gmp_history"]], ["Dec 16", "Dec 17"])
        self.assertEqual(dasra["gmp_inr"], 40.0)  # the first source's own number stays
        self.assertNotIn("gmp_inr", other)
        self.assertEqual(len(ipos), 3)  # the backup adds no IPOs

    @mock.patch("collectors.ipo_aggregator_sync.SHOW_GMP", True)
    def test_pipeline_step_uses_the_backup_when_the_report_has_no_gmp(self) -> None:
        pages = {GMP_REPORT_URL: FetchResult(ok=False, error="HTTP 503"), IPOMARKET_GMP_URL: FetchResult(ok=True, text=IPOMARKET)}
        ipos = [{"id": "dasra", "name": "Dasra Healthcare"}]
        errors: list[str] = []
        _merge_live_gmp(ipos, None, None, self.TS, errors, {}, now_utc=self.NOW, fetch_fn=lambda url, **_: pages[url])
        self.assertEqual((ipos[0]["gmp_inr"], ipos[0]["gmp_pct"]), (35.0, 18.04))
        self.assertEqual(errors, ["GMP report: HTTP 503"])


if __name__ == "__main__":
    unittest.main()
