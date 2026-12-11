import time
import unittest
from pathlib import Path

from collectors.listed_analysis import analyse_listed

FIXTURE = (Path(__file__).parent / "fixtures" / "ipo_detail.html").read_text(encoding="utf-8")


def _block():
    return {"bottom_line": "bl", "summary": "s", "business": "b", "strengths": [], "risks": [], "beginner_note": "n",
            "hidden_points": [], "moat": [], "long_term_positives": [], "long_term_concerns": []}


ARCHIVE = [
    {"id": "old", "name": "Old Ltd", "dates": {"listing": "2026-05-01"}, "price_max": 100,
     "aggregator_url": "https://www.investorgain.com/gmp/old-ipo/1/", "listing_gain_pct": 10, "ltp": 500},
    {"id": "new", "name": "New Ltd", "dates": {"listing": "2026-11-01"}, "price_max": 100,
     "aggregator_url": "https://www.investorgain.com/gmp/new-ipo/2/", "listing_gain_pct": 65, "ltp": 216},
]


class TestListed(unittest.TestCase):
    def test_newest_first_without_prices_then_written_once(self):
        sent = []
        caller = lambda facts: (sent.append(facts), {"en": _block(), "hi": _block(), "gu": _block()})[1]  # noqa: E731
        payload, warnings = analyse_listed(ARCHIVE, None, lambda u: FIXTURE, caller, None,
                                           "2026-12-06T10:00:00Z", deadline=time.monotonic() + 600, per_run=1)
        self.assertEqual(warnings, [])
        self.assertIn("ai", payload["items"]["new"])
        self.assertNotIn("old", payload["items"])
        self.assertTrue(payload["items"]["new"]["checks"])
        text = str(sent[0])
        self.assertNotIn("216", text)  # the model never sees market prices
        self.assertNotIn("listing_gain", text)

        payload, _ = analyse_listed(ARCHIVE, payload, lambda u: FIXTURE, caller, None,
                                    "2026-12-06T10:10:00Z", deadline=time.monotonic() + 600, per_run=2)
        self.assertEqual(len(sent), 2)  # only "old" was new work
        self.assertIn("ai", payload["items"]["old"])

    def test_failure_retried_next_day_and_deadline_respected(self):
        caller = lambda facts: None  # noqa: E731
        payload, _ = analyse_listed(ARCHIVE[:1], None, lambda u: FIXTURE, caller, None,
                                    "2026-12-06T10:00:00Z", deadline=time.monotonic() + 600)
        self.assertEqual(payload["items"]["old"], {"tried_on": "2026-12-06", "checks": payload["items"]["old"]["checks"],
                                                    "prospectus": payload["items"]["old"]["prospectus"], "lockin": {}})
        seen = []
        fetch = lambda u: (seen.append(u), FIXTURE)[1]  # noqa: E731
        analyse_listed(ARCHIVE[:1], payload, fetch, caller, None, "2026-12-06T11:00:00Z", deadline=time.monotonic() + 600)
        self.assertEqual(seen, [])  # same day: not retried
        calls = []
        analyse_listed(ARCHIVE, None, fetch, lambda f: calls.append(f), None, "2026-12-07T10:00:00Z",
                       deadline=time.monotonic() + 10)
        self.assertEqual(calls, [])  # not enough time left for an analysis (lock-in page reads still happen)


if __name__ == "__main__":
    unittest.main()
