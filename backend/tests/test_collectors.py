"""Unit tests for base utilities, fail-safe writer, and zero-PAN guarantees."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from collectors.alerts_builder import build_alerts_payload, validate_alerts_payload
from collectors.base import contains_pan, write_json_failsafe
from collectors.ipo_collector import (
    _enrich_ipo_details,
    collect_ipos,
    effective_lifecycle_status,
    validate_ipos_payload,
)


class TestCollectorsBase(unittest.TestCase):
    def test_failsafe_preserves_previous_data_on_garbage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "ipos.json"
            # Pinned: on the real clock the samples' dates pass and this test would stop the pipeline.
            valid_payload, _ = collect_ipos(
                use_live_network=False, now_utc=datetime(2026, 12, 6, 6, 0, tzinfo=timezone.utc)
            )
            statuses = {i["status"] for i in valid_payload["ipos"]}
            self.assertTrue({"upcoming", "open", "allotment_pending", "allotment_out", "listed"}.issubset(statuses))
            for ipo in valid_payload["ipos"]:
                self.assertTrue(len(ipo.get("gmp_history", [])) >= 2)
                if ipo["status"] in ("open", "allotment_out", "listed"):
                    self.assertIn("applications_count", ipo)
                if ipo["status"] == "listed":
                    self.assertGreater(ipo["listing_price"], 0)
                    self.assertGreater(ipo["current_price"], 0)
            ok, errs = write_json_failsafe(target, valid_payload, validate_ipos_payload)
            self.assertTrue(ok, errs)

            garbage = {"ipos": [{"id": "bad", "name": "Bad IPO", "price_min": -10, "price_max": 5, "lot_size": 0}]}
            ok2, errs2 = write_json_failsafe(target, garbage, validate_ipos_payload)
            self.assertFalse(ok2)
            self.assertTrue(len(errs2) > 0)

            preserved = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(len(preserved["ipos"]), len(valid_payload["ipos"]))

    def test_pan_leak_is_blocked_by_failsafe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "ipos.json"
            payload, _ = collect_ipos(use_live_network=False)
            payload["ipos"][0]["leaked"] = "ABCPD1234F"
            self.assertTrue(contains_pan(payload))
            ok, errs = write_json_failsafe(target, payload, validate_ipos_payload)
            self.assertFalse(ok)
            self.assertTrue(any("PAN" in e for e in errs))

    def test_effective_lifecycle_5pm_ist_cutoff(self) -> None:
        sample = {"id": "x", "status": "open", "dates": {"open": "2026-12-03", "close": "2026-12-05"}}
        # 16:59 IST on Dec 05 == 11:29 UTC -> still open
        before_5pm = datetime(2026, 12, 5, 11, 29, tzinfo=timezone.utc)
        # 17:00 IST on Dec 05 == 11:30 UTC -> closed (allotment_pending)
        at_5pm = datetime(2026, 12, 5, 11, 30, tzinfo=timezone.utc)
        self.assertEqual(effective_lifecycle_status(sample, now_utc=before_5pm), "open")
        self.assertEqual(effective_lifecycle_status(sample, now_utc=at_5pm), "allotment_pending")

    def test_alerts_builder_has_only_wanted_types_and_zero_pan(self) -> None:
        now_ist_10am = datetime(2026, 12, 7, 4, 30, tzinfo=timezone.utc)  # 2026-12-07 10:00 IST
        payload, _ = collect_ipos(use_live_network=False, now_utc=now_ist_10am)
        alerts = build_alerts_payload(
            payload["ipos"],
            now_utc=now_ist_10am,
        )
        self.assertEqual(validate_alerts_payload(alerts), [])
        self.assertFalse(contains_pan(alerts))
        types = [a["type"] for a in alerts["alerts"]]
        self.assertEqual(set(types), {"allotment_out"})  # no closing / opening / listing / registrar notices
        self.assertEqual(types[0], "allotment_out")

        # Alerts must be ordered newest-first (never 141 days ago ahead of recent dates)
        dates = [str(a.get("detected_at", ""))[:10] for a in alerts["alerts"]]
        self.assertEqual(dates, sorted(dates, reverse=True))

        # Validate enriched fields exist on collect_ipos output
        first = payload["ipos"][0]
        self.assertIn("subscription_detail", first)
        self.assertIn("lot_distribution", first)
        self.assertIn("reservation", first)
        self.assertIn("lead_managers", first)
        self.assertTrue(first.get("rhp_url", "").startswith("https://"))
        self.assertTrue(first.get("anchor_url", "").startswith("https://"))

        # Verify zero anchor_pct (NCD) & zero fresh_issue_pct (100% OFS) are preserved (not coerced by `or`)
        ncd = next(i for i in payload["ipos"] if i["id"] == "muthoot_mercantile_ncd_2026")
        self.assertEqual(ncd["category"], "ncd")
        self.assertEqual(ncd["anchor_pct"], 0.0)
        self.assertFalse(any(r["category"] == "Anchor" for r in ncd["reservation"]))
        mcl = next(i for i in payload["ipos"] if i["id"] == "mahanadi_coalfields_2026")
        self.assertEqual(mcl["fresh_cr"], 0.0)

        sme = next(i for i in payload["ipos"] if i["category"] == "sme")
        self.assertTrue(any(r["category"] == "Market Maker" for r in sme["reservation"]))
        self.assertIn("is_new_sme", sme)

        # Ensure live IPOs with unknown issue_size_cr (0.0) do not fabricate split values
        unknown_size = {"id": "live_test", "category": "mainboard", "price_max": 100, "lot_size": 10, "issue_size_cr": 0.0}
        _enrich_ipo_details(unknown_size, "2026-12-05T10:00:00Z")
        self.assertNotIn("fresh_cr", unknown_size)
        # Min-lot tiers are pure lot x price arithmetic; app counts would need share counts we do not have.
        self.assertNotIn("reserved_apps", unknown_size["lot_distribution"]["retail"])


if __name__ == "__main__":
    unittest.main()
