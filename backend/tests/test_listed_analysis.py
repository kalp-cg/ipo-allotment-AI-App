import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import run_pipeline
from collectors.listed_analysis import keep_analyses

FIXTURE = (Path(__file__).parent / "fixtures" / "ipo_detail.html").read_text(encoding="utf-8")
ARCHIVE = [{"id": "old", "dates": {"listing": "2026-11-01"}, "aggregator_url": "https://www.investorgain.com/gmp/old-ipo/1/"}]


class TestKeepAnalyses(unittest.TestCase):
    def test_analysis_survives_listing_and_the_newest_one_wins(self):
        live = [{"id": "a", "ai": {"model": "new"}, "checks": [{"id": "debt"}], "prospectus": {"pdf": "p"},
                 "profile": {"anchor_lockin": {"half": "2027-01-15"}}}, {"id": "b"}]
        before = {"items": {"a": {"ai": {"model": "draft"}}, "gone": {"ai": {"model": "x"}}}}
        payload, warnings = keep_analyses(live, [], before, None, "2026-12-12T10:00:00Z")
        self.assertEqual(warnings, [])
        self.assertEqual(payload["items"]["a"]["ai"]["model"], "new")
        self.assertEqual(payload["items"]["a"]["lockin"], {"half": "2027-01-15"})
        self.assertEqual(payload["items"]["gone"], {"ai": {"model": "x"}})
        self.assertNotIn("b", payload["items"])

    def test_lockin_dates_are_read_once_a_day_at_most(self):
        asked = []
        fetch = lambda u: (asked.append(u), "")[1]  # noqa: E731
        payload, _ = keep_analyses([], ARCHIVE, None, fetch, "2026-12-06T10:00:00Z")
        keep_analyses([], ARCHIVE, payload, fetch, "2026-12-06T12:00:00Z")
        self.assertEqual(len(asked), 1)

    def test_ipo_missing_for_one_run_gets_its_analysis_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "listed_analysis.json").write_text(json.dumps({"items": {"x": {"ai": {"model": "kept", "en": {}}}}}))
            (out / "ipos.json").write_text(json.dumps({"ipos": []}))  # the run in which it was missing
            payload = {"schema_version": 1, "data_mode": "live", "ipos": [{"id": "x", "name": "X", "status": "open"}]}
            seen = {}
            with mock.patch.object(run_pipeline, "collect_ipos", return_value=(payload, {"ok": True})), \
                 mock.patch.object(run_pipeline, "write_json_failsafe",
                                   side_effect=lambda p, d, v: (seen.setdefault(p.name, d), (True, []))[1]):
                try:
                    run_pipeline.run_pipeline(out, quick=True)
                except Exception:  # later steps need more than this small payload
                    pass
            self.assertEqual(seen["ipos.json"]["ipos"][0]["ai"]["model"], "kept")


class TestQuotaReset(unittest.TestCase):
    def test_full_run_as_soon_as_the_gemini_quota_is_back(self):
        status = {"full_run_at": "2026-12-12T07:30:00Z",
                  "collectors": {"ai": {"gemini_blocked": {"gemini-3.8-flash": "2026-12-12T08:00:00Z"}}}}
        at = lambda h, m: datetime(2026, 12, 12, h, m, tzinfo=timezone.utc)  # noqa: E731
        self.assertTrue(run_pipeline.should_run_quick(status, at(7, 55)))
        self.assertFalse(run_pipeline.should_run_quick(status, at(8, 5)))
        status["full_run_at"] = "2026-12-12T08:05:00Z"
        self.assertTrue(run_pipeline.should_run_quick(status, at(8, 20)))


if __name__ == "__main__":
    unittest.main()
