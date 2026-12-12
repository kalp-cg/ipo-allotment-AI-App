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
        self.assertIn("\n", self.p["about"])
        self.assertNotIn("\\", self.p["about"])
        self.assertIn("Strong presence in the US topical generics market.", self.p["strengths"])
        self.assertEqual(len(self.p["strengths"]), 7)

    def test_bold_words_do_not_cut_the_company_text(self) -> None:
        def about(prose: str) -> dict:
            return parse_ipo_detail(f'<div id="about-company"><div><div><div class="ipo-acc-prose">{prose}</div></div></div></div>')

        p = about("<p><strong>Govindah Nutrition Limited</strong> sells milk.</p>\n<p>It has a <b>large</b> plant.</p>\n"
                  "<p><strong>Competitive Strengths</strong></p>\n<ul>\n<li>\n<p>Own plant.</p>\n</li>\n"
                  "<li><strong>Reach:</strong> 90 distributors.</li>\n</ul>")
        self.assertEqual(p["about"], "Govindah Nutrition Limited sells milk.\nIt has a large plant.")
        self.assertEqual(p["strengths"], ["Own plant.", "Reach: 90 distributors."])
        self.assertNotIn("about", about("<p></p>"))  # empty is missing, not a text

    def test_text_about_another_company_is_dropped(self) -> None:
        page = ('<div id="about-company"><meta itemProp="name" content="{}"/><div><div><div class="ipo-acc-prose">'
                "<p>Alps Digital Devices Limited sells phones.</p><p><strong>Competitive Strengths</strong></p>"
                "<ul><li>Reach.</li></ul></div></div></div></div>")
        wrong = parse_ipo_detail(page.format("Dasra Healthcare"))
        self.assertNotIn("about", wrong)
        self.assertNotIn("strengths", wrong)
        self.assertIn("about", parse_ipo_detail(page.format("Alps Digital Devices")))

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

    def test_reservation_table_extracts_quotas_and_max_allottees(self) -> None:
        rows = self.p["reservation"]
        by_cat = {r["category"]: r for r in rows}
        self.assertEqual(by_cat["Anchor Investor"]["shares"], 12885843)
        self.assertEqual(by_cat["Anchor Investor"]["pct"], 29.91)
        self.assertTrue(by_cat["Anchor Investor"].get("is_sub"))
        self.assertEqual(by_cat["QIB (Ex. Anchor)"]["pct"], 19.94)
        self.assertTrue(by_cat["QIB (Ex. Anchor)"].get("is_sub"))
        self.assertEqual(by_cat["NII (HNI)"]["pct"], 14.95)
        self.assertEqual(by_cat["NII (HNI)"]["net_pct"], 15.0)
        self.assertEqual(by_cat["bNII > ₹10L"]["max_allottees"], 13945)
        self.assertEqual(by_cat["sNII < ₹10L"]["max_allottees"], 6972)
        self.assertEqual(by_cat["Retail"]["pct"], 34.89)
        self.assertEqual(by_cat["Retail"]["max_allottees"], 683340)
        self.assertEqual(by_cat["Employee"]["pct"], 0.31)
        self.assertTrue(by_cat["Total"].get("is_total"))
        self.assertEqual(by_cat["Total"]["pct"], 100.0)

    def test_four_column_reservation_table_avoids_max_allottee_pct_collision(self) -> None:
        html = """
        <table class="rsv-table">
          <thead><tr><th>Investor Category</th><th>Shares</th><th>% of Net Issue</th><th>Max Allottees</th></tr></thead>
          <tbody><tr><td>Retail</td><td>1,50,33,485</td><td>35.00%</td><td>6,83,340</td></tr></tbody>
        </table>
        """
        rows = parse_ipo_detail(html)["reservation"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["pct"], 35.0)
        self.assertEqual(rows[0]["net_pct"], 35.0)
        self.assertEqual(rows[0]["max_allottees"], 683340)

    def test_garbage_page_yields_empty_profile(self) -> None:
        self.assertEqual(parse_ipo_detail("<html><body>nothing</body></html>"), {})

    def test_about_strips_backslash_escapes_without_losing_paragraphs(self) -> None:
        html = (
            '<div id="about-company"><div class="ipo-acc-prose">'
            '<p>Mehta Hitech Ltd. supplies CNC routers.\\\\</p>'
            '<p>Operates 3 facilities.\\\\ \\\\Revenue was Rs. 1,950.30 million.</p>'
            '</div></div></div>'
        )
        about = parse_ipo_detail(html)["about"]
        self.assertNotIn("\\", about)
        self.assertIn("\n", about)
        self.assertIn("Mehta Hitech Ltd. supplies CNC routers.", about)
        self.assertIn("Operates 3 facilities.", about)
        self.assertIn("Revenue was Rs. 1,950.30 million.", about)

    def test_detail_url_maps_from_gmp_link(self) -> None:
        self.assertEqual(
            detail_url_for("https://www.investorgain.com/gmp/encube-ethicals-ipo/2365/"),
            "https://www.investorgain.com/ipo/encube-ethicals-ipo/2365/",
        )
        self.assertIsNone(detail_url_for(None))


if __name__ == "__main__":
    unittest.main()
