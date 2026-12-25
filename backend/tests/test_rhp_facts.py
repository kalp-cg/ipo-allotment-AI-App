import unittest

from collectors.ai_quality import quality_report
from collectors.ipo_checks import analyst_checks
from collectors.ipo_profile import parse_ipo_detail
from collectors.listed_analysis import _backfill_lockin
from collectors.prospectus_reader import read_rhp_tables
from collectors.rhp_facts import money_use, operating_cash_flow, peer_pe, promoter_cost, promoter_pledge, rhp_facts
from collectors.rhp_facts import cash_flow_seen_twice, customer_share

# Shortened from real RHPs (TMC Transformers, Mother Agri Food, 2026).
PEERS = """3. Industry Peer Group P/ E ratio
Based on the peer group information (excluding our Company) given below in this section, the highest, lowest
and industry average P/E ratio are set forth below:
Particulars P/E ratio* Name of peer company
Highest 61.51 Kanohar Electricals Ltd
Lowest 24.61 Shilchar Technologies Ltd
Average 40.21
"""
PEERS_NO_NAMES = """Notes: The P/E Ratio of our company has been computed by dividing Issue Price with EPS
Particulars P/E Ratio*
Highest 34.93
Lowest 12.79
Average 23.86
"""
PROMOTERS = """(O) AVERAGE COST OF ACQUISITION OF EQUITY SHARES OF THE PROMOTERS:
Sl. No. Name of the Shareholders No. of Equity Shares  Held Avg. Cost of Acquisition (In ₹ per Equity Share)
Promoters
1 Atulbhai Nathabhai Thesiya               20,82,860  5.00
2 Rameshbhai Nathabhai Thesiya               31,97,000  2.00
Investor
8 Nil -- --
Certified by M/s. K.P. Parekh & Co., Chartered Accountants, by their Certificate dated November 14, 2026.
"""
OBJECTS = """Our Company proposes to utilize the Net Proceeds towards funding of the following objects:
1. Funding capital expenditure towards setting up a greenfield EHV transformer facility;
Requirement of Funds and Utilization of Net Proceeds
The Net Proceeds are proposed to be utilized in accordance with the details provided in the following table:
(₹ in million)
Particulars Estimated Amount
Funding capital expenditure towards setting up the Proposed Facility 2,433.97
Part funding of the incremental working capital requirements of our Company 1,659.52
General corporate purposes (1)  [●]
Net Proceeds (1) [●]
"""
TOC = "OBJECTS OF THE ISSUE ......................................... 91\n"


class RhpFactsTest(unittest.TestCase):
    def test_peer_pe_with_and_without_names(self):
        self.assertEqual(
            peer_pe(["nothing here", PEERS]),
            {"high": 61.51, "low": 24.61, "average": 40.21, "page": 2,
             "high_name": "Kanohar Electricals Ltd", "low_name": "Shilchar Technologies Ltd"},
        )
        self.assertEqual(peer_pe([PEERS_NO_NAMES]), {"high": 34.93, "low": 12.79, "average": 23.86, "page": 1})

    def test_peer_pe_strips_trailing_face_value_columns(self):
        raw = (
            "Highest 70.36   Jyoti CNC Automation Limited   2.00\n"
            "Lowest 61.90 MacPower CNC Machines Limited 10.00\n"
            "Average 66.13\n"
            "P/E Ratio"
        )
        self.assertEqual(
            peer_pe([raw]),
            {
                "high": 70.36,
                "low": 61.90,
                "average": 66.13,
                "page": 1,
                "high_name": "Jyoti CNC Automation Limited",
                "low_name": "MacPower CNC Machines Limited",
            },
        )

    def test_promoter_cost_is_share_weighted(self):
        got = promoter_cost([PROMOTERS])
        self.assertEqual(got["page"], 1)
        self.assertAlmostEqual(got["average"], (2082860 * 5 + 3197000 * 2) / (2082860 + 3197000), places=2)

    def test_promoter_cost_over_the_page_with_free_shares(self):
        # Shortened from OYO, Atomberg and Govindah Nutrition (Dec 2026).
        oyo = ["""(iii) Details of weighted average cost of acquisition of Equity Shares of our Promoters
Ritesh Agarwal 1,043,643,622 Negligible N.A. (1)
RA Co 3,185,744,464 49.09 N.A. (1)
""", """290
SVF India 6,338,833,159 16.29 N.A. (1)
As certified by A D M S & Co
"""]
        self.assertEqual(promoter_cost(oyo), {"average": 24.57, "page": 1})
        atomberg = """J. Average cost of acquisition of Equity Shares of our Promoters and the Selling Shareholders
Promoters
1.  Manoj Kumar Meena 91,295,318 2.76
2.  Sibabrata Das 50,952,836 4.86
Selling Shareholders
3.  A91 Emerging Fund I LLP 108,430,915 9.07
As certified by Jain & Chopra
"""
        self.assertEqual(promoter_cost([atomberg])["average"], 3.51)
        govindah = """12. The average cost of acquisition of or subscription of shares by our Promoter is set forth:
1 Vishal Jaiswal 87,08,646 5.69
#As certified by Gupta Navin K. & Co.
1 Santosh Jaiswal 4,21,070 Nil
"""
        self.assertEqual(promoter_cost([govindah])["average"], 5.69)

    def test_promoter_cost_footnotes_and_other_peoples_trades(self):
        # Shortened from InCred Holdings and Svatantra Microfin (Dec 2026).
        incred = """6. Details of weighted average cost of acquisition of shares for Promoter and Selling Shareholders
Promoters
Bhupinder Singh  5,061,919 120.00 - -
B Singh Holdings Limited 106,732,000 11.74# - -
*As certified by C A S & Associates
"""
        self.assertEqual(promoter_cost([incred])["average"], 16.64)
        svatantra = """The weighted average cost of acquisition of all Equity Shares transacted by our Promoters, Selling
Shareholders, members of the Promoter Group in the one year preceding this Red Herring Prospectus is as follows:
Last one year 523,018,339 61.01 [x] 52.50
"""
        self.assertIsNone(promoter_cost([svatantra]))
        mixed = """14. Weighted average cost of acquisition of Equity Shares of our Promoters and Selling Shareholders
Name Number of Equity Shares
Ananya Birla 213,289,439 11.48(1) 68.15(1)
Violicina Limited 225,683,915 66.93(2) 52.50
Note: As certified by Manian & Rao
"""
        self.assertIsNone(promoter_cost([mixed]))

    def test_money_use_skips_contents_page_and_blank_amounts(self):
        self.assertEqual(money_use([TOC, OBJECTS]), {"shares": {"factory": 59, "working_capital": 41}, "page": 2, "stated_cr": 409.35})

    def test_money_use_never_drops_a_purpose(self):
        # Shortened from Dasra Healthcare and Ujin Pharma (Dec 2026): amounts without commas, on their own line,
        # and another table right after the last row.
        hospital = """Utilization of Net Proceeds
(₹ in lakhs)
Particulars Amount
Towards the purchase of capital equipment for the Existing
Hospital
1179.53
To undertake renovation and interior of existing Hospital 1027.56
Funding the working capital requirement of the Company  600.00
Pre-payment / repayment of Bank Loans 2,600.00
General corporate purposes (1)  [●]
Total  [●]
"""
        self.assertEqual(money_use([hospital]),
                         {"shares": {"factory": 41, "working_capital": 11, "loans": 48}, "page": 1, "stated_cr": 54.07})
        pharma = """Utilisation of the Net Proceeds
Particulars Estimated Amount
(₹ in million)
Investment in Altra Agro-Chem Private Limited, our Associate Company, for making it our Subsidiary
617.23
Sponsoring a cricket team 80.00
Repayment or pre-payment of certain borrowings 320.00
General Corporate Purposes [●]
Set forth below are details of the net worth of Altra Agro:
Equity Share Capital [A]
405.41 405.41
"""
        self.assertEqual(money_use([pharma])["shares"], {"acquisition": 61, "other": 8, "loans": 31})

    def test_missing_tables_give_nothing(self):
        self.assertEqual(rhp_facts(["Risk factors only.", "Highest 5 Lowest"]), {})

    def test_operating_cash_flow_with_stub_and_units(self):
        cf_page = (
            "RESTATED STATEMENT OF CASH FLOWS\n"
            "(₹ in million, except otherwise stated)\n"
            "Particulars  June 30, 2026  March 31, 2026  March 31, 2025  March 31, 2024\n"
            "Cash flow from operating activities\n"
            "Profit before tax  40.00  320.00  210.00  150.00\n"
            "Net cash flow from / (used in) operating activities (A)  (125.00)  425.50  (92.00)  180.00\n"
        )
        got = operating_cash_flow(["Contents ..... 201", cf_page])
        self.assertEqual(
            got,
            {"year": "FY26", "ocf_cr": 42.55, "series": {"FY26": 42.55, "FY25": -9.2, "FY24": 18.0}, "page": 2},
        )
        # Missing unit cue or column mismatch must return None rather than guessing.
        self.assertIsNone(operating_cash_flow(["Cash flow from operating activities\nParticulars FY26 FY25\nNet cash flow from operating activities 100 50"]))
        self.assertIsNone(operating_cash_flow(["(₹ in crore)\nParticulars FY26 FY25\nCash flow from operating activities\nNet cash flow from operating activities 100"]))


class RhpChecksTest(unittest.TestCase):
    def ipo(self, pe_post, **facts):
        return {"price_max": 42, "profile": {"pe_post": pe_post}, "prospectus": {"facts": facts}}

    def test_rhp_cash_flow_check_uses_matching_pat_year(self):
        ipo = {
            "price_max": 100,
            "profile": {
                "pe_post": 20,
                "financials": {
                    "periods": ["31 Mar 2026", "31 Mar 2025"],
                    "rows": [{"label": "Profit After Tax", "values": [31.0, 20.0]}],
                },
            },
            "prospectus": {
                "facts": {"cash_flow": {"year": "FY26", "ocf_cr": 42.5, "series": {"FY26": 42.5, "FY25": -5.0}, "page": 214}},
            },
        }
        checks = {c["id"]: c for c in analyst_checks(ipo)}
        self.assertEqual(checks["cash_flow"]["tone"], "strong")
        self.assertIn("p. 214", checks["cash_flow"]["text"])
        self.assertIn("42.5 Cr", checks["cash_flow"]["text"])

        ipo["prospectus"]["facts"]["cash_flow"] = {"year": "FY26", "ocf_cr": 15.0, "series": {"FY26": 15.0}, "page": 214}
        checks_mid = {c["id"]: c for c in analyst_checks(ipo)}
        self.assertEqual(checks_mid["cash_flow"]["tone"], "info")

        ipo["prospectus"]["facts"]["cash_flow"] = {"year": "FY26", "ocf_cr": -8.5, "series": {"FY26": -8.5}, "page": 214}
        checks_neg = {c["id"]: c for c in analyst_checks(ipo)}
        self.assertEqual(checks_neg["cash_flow"]["tone"], "watch")

        # Unit outlier (> 5x matching annual revenue) must be suppressed cleanly.
        ipo["profile"]["financials"]["rows"].append({"label": "Total Income", "values": [120.0, 100.0]})
        ipo["prospectus"]["facts"]["cash_flow"] = {"year": "FY26", "ocf_cr": 950.0, "series": {"FY26": 950.0}, "page": 214}
        self.assertNotIn("cash_flow", {c["id"]: c for c in analyst_checks(ipo)})

    def test_pe_against_rivals(self):
        peers = {"high": 34.93, "low": 12.79, "average": 23.86, "page": 113}
        below = [c for c in analyst_checks(self.ipo(9.9, peer_pe=peers)) if c["id"] == "pe"][0]
        self.assertEqual(below["tone"], "info")
        self.assertIn("23.9 on average (12.8 to 34.9, p. 113)", below["text"])
        above = [c for c in analyst_checks(self.ipo(40, peer_pe=peers)) if c["id"] == "pe"][0]
        self.assertEqual(above["tone"], "watch")

    def test_promoter_cost_and_money_use(self):
        checks = {c["id"]: c for c in analyst_checks(self.ipo(
            10, promoter_cost={"average": 5.0, "page": 27},
            money_use={"shares": {"loans": 60, "factory": 40}, "page": 23},
        ))}
        self.assertIn("₹5.00 a share", checks["promoter_cost"]["text"])
        self.assertIn("8.4 times", checks["promoter_cost"]["text"])
        self.assertEqual(checks["money_use"]["tone"], "watch")
        self.assertIn("60% repaying loans, 40% factory", checks["money_use"]["text"])


class LockinTest(unittest.TestCase):
    PAGE = ('\\"timetable_anchor_lockin_end_dt_1\\":\\"2027-01-03T00:00:00.000Z\\",'
            '\\"timetable_anchor_lockin_end_dt_2\\":\\"2027-03-04T00:00:00.000Z\\"')

    def test_parsed_from_ipo_page(self):
        self.assertEqual(parse_ipo_detail(self.PAGE)["anchor_lockin"], {"half": "2027-01-03", "rest": "2027-03-04"})

    def test_backfill_recent_listings_once(self):
        archive = [
            {"id": "new", "dates": {"listing": "2026-12-04"}, "aggregator_url": "https://www.investorgain.com/gmp/x-ipo/1/"},
            {"id": "old", "dates": {"listing": "2026-01-04"}, "aggregator_url": "https://www.investorgain.com/gmp/y-ipo/2/"},
        ]
        items: dict = {}
        _backfill_lockin(archive, items, lambda u: self.PAGE, "2026-12-07")
        self.assertEqual(items, {"new": {"lockin": {"half": "2027-01-03", "rest": "2027-03-04"}}})
        calls = []
        _backfill_lockin(archive, items, lambda u: calls.append(u), "2026-12-07")
        self.assertEqual(calls, [])


class PledgeTest(unittest.TestCase):
    NONE = "None of the Equity Shares held by our Promoters are pledged or encumbered as on date. Next line."

    def test_reads_the_pledged_part_from_the_table(self):  # Atomberg, p. 40
        page = ("Certain Equity Shares held by our Promoters, A and B, had been pledged in favor of lenders. "
                "Set out below are details: Pledgor Number of Equity Shares As a percentage of Promoter shareholding (%) "
                "As a percentage of pre-Offer capital A 10,000,000 7.03 1.94 B 9,169,584 6.45 1.77 Total 19,169,584 13.48 3.71 Note")
        self.assertEqual(promoter_pledge(["x", page]), {"pledged": True, "page": 2, "percent": 13.48})

    def test_one_pledge_outweighs_a_none_line(self):  # OYO: promoter company's shares pledged, others not
        page = "100% of the share capital of one of our Promoters, namely RA Co, held by PHH, has been pledged to a trust. More."
        self.assertEqual(promoter_pledge([self.NONE, page]), {"pledged": True, "page": 2})

    def test_none_pledged(self):
        self.assertEqual(promoter_pledge(["x", self.NONE]), {"pledged": False, "page": 2})

    def test_rules_and_the_locked_in_part_say_nothing(self):
        self.assertIsNone(promoter_pledge([
            "The Equity Shares offered towards Minimum Promoters’ Contribution held by our Promoters are not pledged. Next.",
            "The locked-in Equity Shares held by our Promoters may be pledged only with scheduled commercial banks. Next.",
        ]))

    def test_check_wording(self):
        def check(pledge):
            ipo = {"prospectus": {"facts": {"pledge": pledge}}, "profile": {}}
            return next(c for c in analyst_checks(ipo) if c["id"] == "pledge")
        self.assertEqual(check({"pledged": True, "page": 40, "percent": 13.48})["tone"], "watch")
        self.assertIn("13.48% of the promoters' shares as pledged", check({"pledged": True, "page": 40, "percent": 13.48})["text"])
        self.assertIn("shares linked to the promoters", check({"pledged": True, "page": 67})["text"])
        self.assertEqual(check({"pledged": False, "page": 9})["tone"], "info")


class ReadTablesTest(unittest.TestCase):
    def test_reads_open_first_and_once(self):
        ipos = [
            {"id": "u", "status": "upcoming", "prospectus": {"pdf": "u.pdf"}},
            {"id": "o", "status": "open", "prospectus": {"pdf": "o.pdf"}},
            {"id": "done", "status": "open", "prospectus": {"pdf": "d.pdf", "facts": {}}},
        ]
        fetched = []
        read_rhp_tables(ipos, lambda u: fetched.append(u) or None, deadline=float("inf"), per_run=1)
        self.assertEqual(fetched, ["o.pdf"])
        self.assertEqual(ipos[1]["prospectus"]["read_fails"], 1)  # tried again on a later run
        self.assertNotIn("facts", ipos[0]["prospectus"])


class QualityTest(unittest.TestCase):
    def test_flags_generic_moat_missing_pages_and_dropped_translations(self):
        good = {
            "bottom_line": "b",
            "summary": "s",
            "moat": ["Designs its own thermal imaging chips (p. 12)."],
            "hidden_points": ["Top client 60% (p. 3).", "Fresh money use (stated amounts, p. 23): 58% factory."],
        }
        bad = {"bottom_line": "b", "summary": "s", "moat": ["Employs 1,481 people (p. 40)."], "hidden_points": ["No page here."]}
        ipos = [{"id": "g", "ai": {"en": good, "hi": good, "gu": good}},
                {"id": "b", "ai": {"en": bad, "hi": {"summary": "s", "moat": []}, "gu": bad}}]
        report = quality_report(ipos, {})
        self.assertEqual((report["checked"], report["clean"]), (2, 1))
        text = " | ".join(report["issues"]["b"])
        self.assertIn("looks generic", text)
        self.assertIn("hidden point without page", text)
        self.assertIn("hi moat: 0 points, English has 1", text)


class TestEveryLayout(unittest.TestCase):
    """Rows and sentences as real 2026 prospectuses print them."""

    def test_customer_share(self):
        def share(text):
            got = customer_share(["Revenue from operations \n" + text])
            return got and (got.get("top1"), got["top10"])

        self.assertEqual(share("Top 1 Customer 272.42 15.84% 1,954.63 31.91% 706.31 13.48% 736.80 17.33% \n"
                               "Top 10 Customers 1098.09 63.84% 3,950.67 64.50% 3,046.02 58.14% 2,557.70 60.15% \n"), (31.91, 64.5))
        self.assertEqual(share("Revenue from top \ncustomer – \nGovernment of \nIndia(1) \n1,900.81 85.53 2,465.23 96.83 966.57 93.05 "
                               "327.05 82.80 \nRevenue from top \n10 customers(2) \n2,222.40 99.99 2,545.28 99.98 1,012.56 97.48 378.98 95.94 \n"),
                         (96.83, 99.98))
        self.assertEqual(share("We are dependent on our top ten customers who contribute to 99.33%, 87.97%, 92.87%, and 92.16% of our "
                               "revenue from operations"), (None, 87.97))
        # The number belongs to the largest customer, not to the ten.
        self.assertIsNone(share("from our top 10 customers, with our largest customer \ncontributing 34.85%, 15.52%, 25.53%, and 23.04% of "
                                "our revenue from operations"))
        self.assertIsNone(share("Order Book value \nattributable to our top 10 customers \n6,000 91.1 5,000 76.7 2,900 93.9 2,800 91.2 \n"))
        self.assertIsNone(share("10 Top 10 Customer                   2,462.00  0.45% \n"))

    def test_oldest_year_first_is_not_read(self):
        row = "Fiscal 2024 Fiscal 2025 Fiscal 2026 \nRevenue from top 10 customers 60.15% 58.14% 64.50% \n"
        self.assertIsNone(customer_share([row]))
        self.assertEqual(customer_share([row.replace("2024 Fiscal 2025 Fiscal 2026", "2026 Fiscal 2025 Fiscal 2024")])["top10"], 60.15)

    def test_cash_flow_row_must_be_printed_twice(self):
        summary = ("(₹ in million) \nFiscal 2026 Fiscal 2025 Fiscal 2024 \nNet Cash from/(used in) Operating Activities (A) "
                   "70.98 (525.01) 492.17 168.14 \n")
        self.assertIsNone(cash_flow_seen_twice([summary]))
        got = cash_flow_seen_twice([summary, "net cash used in operating activities was ₹ 525.01 million."])
        self.assertEqual((got["series"], got["page"]), ({"FY26": -52.5, "FY25": 49.22, "FY24": 16.81}, 1))


if __name__ == "__main__":
    unittest.main()
