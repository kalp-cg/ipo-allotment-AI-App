"""Every number in an AI point must be on the page it cites (no network)."""

import copy
import time
import unittest

from collectors.ai_guardrails import drop_unproven, excerpt_pages, page_numbers
from collectors.ai_writer import prove_published

PAGES = {10: "Our top supplier made 76.73% of purchases.", 11: "Revenue was ₹ 7,038.32 million over 2 9 ongoing projects.",
         12: "Market INR. 997. 98 Bn.", 40: "Another page says 55.5%."}


def ai(*risks):
    block = {"risks": list(risks), "strengths": []}
    return {lang: copy.deepcopy(block) for lang in ("en", "hi", "gu")}


class ProofTest(unittest.TestCase):
    def left(self, *risks, facts=None):
        a = ai(*risks)
        proof = drop_unproven(a, PAGES, facts or {})
        self.assertEqual(a["en"]["risks"], a["gu"]["risks"])
        return a["en"]["risks"], proof

    def test_point_stays_when_its_page_has_the_number(self):
        for good in ("One supplier is 76.73% of purchases in FY26 (p. 10).", "Order book of ₹704 Cr in 29 projects (p. 11).",
                     "A ₹997.98 Bn market by FY31 (p. 12).", "One supplier is 76.73% (p. 11)."):  # the next page counts
            self.assertEqual(self.left(good), ([good], {"checked": 1, "removed": 0}), good)

    def test_point_goes_when_the_number_is_elsewhere_or_nowhere(self):
        for bad in ("Supplier share is 55.5% (p. 10).", "Supplier share is 77.5% (p. 10).", "Order book of ₹740 Cr (p. 11).", "55.5% with no page."):
            self.assertEqual(self.left(bad), ([], {"checked": 0, "removed": 1}), bad)

    def test_our_own_facts_need_no_page(self):
        self.assertEqual(self.left("ROE of 28.4%.", facts={"roe": 28.4})[1], {"checked": 0, "removed": 0})
        self.assertEqual(self.left("55.5% margin.", facts={"prospectus_excerpt": "55.5"})[0], [])

    def test_split_numbers_and_pages(self):
        self.assertTrue({29.0, 997.98} <= page_numbers(PAGES[11] + PAGES[12]))
        self.assertNotIn(4181.0, page_numbers("41 81 12"))
        self.assertEqual(excerpt_pages("[page 3]\nabc\n\n[page 7]\nd"), {3: "\nabc\n\n", 7: "\nd"})

    def test_published_analysis_is_checked_once(self):
        ipo = {"id": "x", "status": "open", "prospectus": {"pdf": "u"}, "ai": {**ai("76.73% (p. 1).", "99.9% (p. 1)."), "read_document": True}}
        calls = []
        load = lambda i: (calls.append(i["id"]), ["76.73"])[1]  # noqa: E731
        for _ in range(2):
            self.assertEqual(prove_published([ipo], load, time.monotonic() + 9), [])
        self.assertEqual((calls, ipo["ai"]["proof"], ipo["ai"]["hi"]["risks"]), (["x"], {"checked": 1, "removed": 1}, ["76.73% (p. 1)."]))


if __name__ == "__main__":
    unittest.main()
