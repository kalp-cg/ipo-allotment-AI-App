"""IPO detail-page profile parser (fixture-based, no network)."""

from __future__ import annotations

import unittest
from pathlib import Path

from collectors.ipo_profile import detail_url_for, parse_ipo_detail

FIXTURE = (Path(__file__).parent / "fixtures" / "ipo_detail.html").read_text(encoding="utf-8")


class TestIpoProfile(unittest.TestCase):
    def setUp(self) -> None:
        self.p = parse_ipo_detail(FIXTURE)

    def test_logo_comes_from_structured_data(self) -> None:
        self.assertEqual(self.p["logo_url"], "https://www.chittorgarh.net/images/ipo/encube-ethicals-logo.png")

    def test_about_sector_and_strengths(self) -> None:
        self.assertEqual(self.p["sector"], "Pharmaceuticals")
        self.assertEqual(self.p["incorporated"], "1995")
        self.assertTrue(self.p["about"].startswith("Encube Ethicals Limited is a pharmaceutical formulations company"))
        self.assertIn("Strong presence in the US topical generics market.", self.p["strengths"])
        self.assertEqual(len(self.p["strengths"]), 7)

    def test_financials_table(self) -> None:
        fin = self.p["financials"]
        self.assertEqual(len(fin["periods"]), 4)
        rows = {r["label"]: r["values"] for r in fin["rows"]}
        self.assertEqual(rows["Profit After Tax"][:2], [280.30, 436.70])
        self.assertIn("Total Income", rows)
        self.assertEqual(fin["unit"], "₹ Cr")

    def test_kpis_and_holding(self) -> None:
        self.assertEqual(self.p["kpis"]["ROE"], 13.70)
        self.assertEqual(self.p["promoter_holding_pre"], 80.63)
        self.assertEqual(self.p["promoter_holding_post"], 71.49)
        self.assertEqual(self.p["market_cap_cr"], 20033.65)
        self.assertEqual(self.p["lead_managers"], ["Kotak Mahindra Capital Co.Ltd."])
        self.assertEqual(self.p["registrar_name"], "MUFG Intime India Pvt.Ltd.")

    def test_issue_structure(self) -> None:
        self.assertEqual(self.p["ofs_cr"], 2830.79)  # entirely an offer for sale: no fresh capital
        self.assertNotIn("fresh_issue_cr", self.p)
        self.assertEqual(self.p["listing_at"], "BSE, NSE")

    def test_garbage_page_yields_empty_profile(self) -> None:
        self.assertEqual(parse_ipo_detail("<html><body>nothing</body></html>"), {})

    def test_detail_url_maps_from_gmp_link(self) -> None:
        self.assertEqual(
            detail_url_for("https://www.investorgain.com/gmp/encube-ethicals-ipo/2365/"),
            "https://www.investorgain.com/ipo/encube-ethicals-ipo/2365/",
        )
        self.assertIsNone(detail_url_for(None))


if __name__ == "__main__":
    unittest.main()
