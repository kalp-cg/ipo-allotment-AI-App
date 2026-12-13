"""Provenance tests: sample fixtures must never be published as live exchange data."""

from __future__ import annotations

from contextlib import ExitStack
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from collectors import ipo_collector
from collectors.base import FetchResult
from collectors.ipo_collector import collect_ipos
from collectors.news_collector import collect_news
from run_pipeline import run_pipeline


def _fake_live_row(ipos: list[dict[str, Any]], _robots: Any, _limiter: Any, ts: str, _errors: list[str]) -> None:
    ipos.append(
        {
            "id": "real_exchange_co",
            "name": "Real Exchange Co Ltd",
            "aliases": ["Real Exchange Co Ltd"],
            "category": "mainboard",
            "status": "upcoming",
            "registrar": "Check RHP / Exchange",
            "adapter_id": "generic_manual",
            "registrar_url": "https://www.bseindia.com/",
            "lot_size": 40,
            "price_min": 350.0,
            "price_max": 370.0,
            "issue_size_cr": 0.0,
            "subscription": {"retail": 0.0, "nii": 0.0, "qib": 0.0, "total": 0.0},
            "gmp_inr": 0,
            "gmp_pct": 0.0,
            "gmp_history": [],
            "dates": {"open": "2026-12-10", "close": "2026-12-12"},
            "allotment_live": False,
            "sources": {"price_band": {"name": "NSE Live API", "official": True, "at": ts}},
        }
    )


def _no_op(*_args: Any, **_kwargs: Any) -> None:
    return None


def _empty_list(*_args: Any, **_kwargs: Any) -> list[Any]:
    return []


LIVE_PATCHES = (
    mock.patch.object(ipo_collector, "_append_live_exchange_ipos", _fake_live_row),
    mock.patch.object(ipo_collector, "_sync_live_registrar_dropdowns", _no_op),
    mock.patch.object(ipo_collector, "_check_bse_allotment_notices", _no_op),
    mock.patch.object(ipo_collector, "_merge_live_gmp", _no_op),
    mock.patch.object(ipo_collector, "_append_ipoji_ipos", _empty_list),
    mock.patch.object(ipo_collector, "polite_fetch", lambda *_a, **_kw: FetchResult(ok=False, error="offline test")),
)


class TestDataOrigin(unittest.TestCase):
    def test_offline_run_is_labelled_sample_everywhere(self) -> None:
        payload, _ = collect_ipos(use_live_network=False)
        self.assertEqual(payload["data_mode"], "sample")
        for ipo in payload["ipos"]:
            self.assertEqual(ipo["data_origin"], "sample", ipo["id"])
            for field, src in ipo["sources"].items():
                self.assertTrue(src.get("sample"), f"{ipo['id']}.{field} not flagged sample")

    def test_live_run_excludes_sample_fixtures_by_default(self) -> None:
        with ExitStack() as stack:
            for p in LIVE_PATCHES:
                stack.enter_context(p)
            payload, _ = collect_ipos(use_live_network=True)
        self.assertEqual(payload["data_mode"], "live")
        self.assertEqual([i["id"] for i in payload["ipos"]], ["real_exchange_co"])
        self.assertEqual(payload["ipos"][0]["data_origin"], "live")

    def test_live_run_can_opt_into_samples_for_demos(self) -> None:
        with ExitStack() as stack:
            for p in LIVE_PATCHES:
                stack.enter_context(p)
            payload, _ = collect_ipos(use_live_network=True, include_samples=True)
        self.assertEqual(payload["data_mode"], "mixed")
        origins = {i["data_origin"] for i in payload["ipos"]}
        self.assertEqual(origins, {"sample", "live"})

    def test_live_rows_never_get_synthesised_breakdowns(self) -> None:
        """Category splits and day-wise curves must come from a source, not be invented."""
        live = {
            "id": "x",
            "name": "X Ltd",
            "category": "mainboard",
            "status": "open",
            "data_origin": "live",
            "lot_size": 20,
            "price_min": 500.0,
            "price_max": 520.0,
            "issue_size_cr": 1200.0,
            "subscription": {"retail": 2.0, "nii": 4.0, "qib": 6.0, "total": 4.0},
        }
        ipo_collector._enrich_ipo_details(live, "2026-12-05T00:00:00Z")
        self.assertNotIn("subscription_detail", live)
        self.assertNotIn("reservation", live)
        self.assertEqual(live.get("day_wise_subscription", []), [])
        # Pure arithmetic from lot x price is still allowed (SEBI category thresholds).
        self.assertEqual(live["lot_distribution"]["retail"]["min_amount"], 10400)
        self.assertEqual(live["lot_distribution"]["shni"]["lots"], 20)

    def test_sme_minimum_is_two_lots(self) -> None:
        # Govindah Nutrition's prospectus: "two lots per application ... above ₹ 2 lakhs".
        sme = {"id": "g", "name": "G", "category": "sme", "status": "open", "data_origin": "live", "lot_size": 800,
               "price_min": 169.0, "price_max": 178.0, "issue_size_cr": 60.0, "subscription": {}}
        ipo_collector._enrich_ipo_details(sme, "2026-12-05T00:00:00Z")
        tiers = sme["lot_distribution"]
        self.assertEqual((tiers["retail"]["lots"], tiers["retail"]["min_amount"], tiers["shni"]["lots"]), (2, 284800, 3))

    def test_live_news_excludes_seeded_headlines(self) -> None:
        payload, _ = collect_news([], rss_feeds=[], use_live_network=True)
        self.assertEqual(payload["items"], [])
        self.assertEqual(payload["data_mode"], "live")

    def test_failed_live_run_keeps_previous_ipos_and_reports_not_ok(self) -> None:
        def _nothing(ipos: list[dict[str, Any]], *_a: Any) -> None:
            return None

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            run_pipeline(out, use_live_network=False)  # a previous good publish
            previous_ids = [i["id"] for i in json.loads((out / "ipos.json").read_text(encoding="utf-8"))["ipos"]]
            with (
                mock.patch.object(ipo_collector, "_append_live_exchange_ipos", _nothing),
                LIVE_PATCHES[1],
                LIVE_PATCHES[2],
                LIVE_PATCHES[3],
                LIVE_PATCHES[4],
                LIVE_PATCHES[5],
                mock.patch("urllib.request.urlopen", side_effect=OSError("offline test")),
                mock.patch("run_pipeline.free_caller", return_value=None),
                mock.patch("collectors.news_collector.polite_fetch") as fetch,
            ):
                fetch.return_value = mock.Mock(ok=False, error="blocked", text="")
                ok, status = run_pipeline(out, use_live_network=True)
            self.assertFalse(ok)
            self.assertFalse(status["collectors"]["ipos"]["ok"])
            kept = json.loads((out / "ipos.json").read_text(encoding="utf-8"))
            self.assertEqual([i["id"] for i in kept["ipos"]], previous_ids)
            self.assertTrue((out / "status.json").exists())


    def test_live_run_survives_exchange_block_using_gmp_report(self) -> None:
        fixture = (Path(__file__).parent / "fixtures" / "gmp_report.html").read_text(encoding="utf-8")

        def fake_fetch(url: str, **_kw: Any) -> Any:
            if "investorgain" in url:
                return mock.Mock(ok=True, text=fixture, error=None)
            return mock.Mock(ok=False, text="", error="403 blocked")

        prev = {"ipos": [{"id": "veritas_finance", "gmp_history": [{"date": "Dec 01", "gmp_inr": 5, "gmp_pct": 1.4}]}]}
        with (
            mock.patch.object(ipo_collector, "polite_fetch", fake_fetch),
            LIVE_PATCHES[1],
            LIVE_PATCHES[2],
        ):
            payload, status = collect_ipos(use_live_network=True, previous_payload=prev)
        self.assertEqual(payload["data_mode"], "live")
        names = {i["name"] for i in payload["ipos"]}
        self.assertIn("Encube Ethicals", names)
        self.assertEqual(ipo_collector.validate_ipos_payload(payload), [])
        veritas = next(i for i in payload["ipos"] if i["id"] == "veritas_finance")
        self.assertEqual(len(veritas["gmp_history"]), 2)
        self.assertTrue(any("403" in w for w in status["warnings"]))


if __name__ == "__main__":
    unittest.main()
