import unittest

from collectors.ai_quality import quality_report
from collectors.ipo_checks import analyst_checks
from collectors.ipo_profile import parse_ipo_detail
from collectors.listed_analysis import _backfill_lockin
from collectors.prospectus_reader import read_rhp_tables
from collectors.rhp_facts import money_use, peer_pe, promoter_cost, rhp_facts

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

    def test_promoter_cost_is_share_weighted(self):
        got = promoter_cost([PROMOTERS])
        self.assertEqual(got["page"], 1)
        self.assertAlmostEqual(got["average"], (2082860 * 5 + 3197000 * 2) / (2082860 + 3197000), places=2)

    def test_money_use_skips_contents_page_and_blank_amounts(self):
        self.assertEqual(money_use([TOC, OBJECTS]), {"shares": {"factory": 59, "working_capital": 41}, "page": 2})

    def test_missing_tables_give_nothing(self):
        self.assertEqual(rhp_facts(["Risk factors only.", "Highest 5 Lowest"]), {})


class RhpChecksTest(unittest.TestCase):
    def ipo(self, pe_post, **facts):
        return {"price_max": 42, "profile": {"pe_post": pe_post}, "prospectus": {"facts": facts}}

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
        self.assertEqual(ipos[1]["prospectus"]["facts"], {})
        self.assertNotIn("facts", ipos[0]["prospectus"])


class QualityTest(unittest.TestCase):
    def test_flags_generic_moat_missing_pages_and_dropped_translations(self):
        good = {"bottom_line": "b", "summary": "s", "moat": ["Designs its own thermal imaging chips (p. 12)."], "hidden_points": ["Top client 60% (p. 3)."]}
        bad = {"bottom_line": "b", "summary": "s", "moat": ["Employs 1,481 people (p. 40)."], "hidden_points": ["No page here."]}
        ipos = [{"id": "g", "ai": {"en": good, "hi": good, "gu": good}},
                {"id": "b", "ai": {"en": bad, "hi": {"summary": "s", "moat": []}, "gu": bad}}]
        report = quality_report(ipos, {})
        self.assertEqual((report["checked"], report["clean"]), (2, 1))
        text = " | ".join(report["issues"]["b"])
        self.assertIn("looks generic", text)
        self.assertIn("hidden point without page", text)
        self.assertIn("hi moat: 0 points, English has 1", text)


if __name__ == "__main__":
    unittest.main()
