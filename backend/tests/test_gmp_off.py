"""GMP is off (SEBI PR 75/2026): nothing the pipeline publishes may carry it."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import run_pipeline
from collectors import ipo_aggregator_sync
from collectors.base import FetchResult
from collectors.gmp_collector import GMP_REPORT_URL
from collectors.news_collector import _GMP_NEWS

FIELDS = ('"gmp_inr"', '"gmp_pct"', '"gmp_history"', '"gmp_updated_at"', '"gmp_backfilled_on"', '"gmp": {')


class GmpOffTest(unittest.TestCase):
    def test_published_files_have_no_gmp(self) -> None:
        archive = {"schema_version": 1, "generated_at": "2026-12-24T00:00:00Z", "ipos": [
            {"id": f"x{n}", "name": f"X {n}", "category": "mainboard", "price_max": 100, "gmp_inr": 9.0, "gmp_pct": 9.0,
             "listing_gain_pct": 5.0, "dates": {"listing": "2026-12-01"}} for n in range(40)]}
        for quick in (False, True):
            with self.subTest(quick=quick), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                (out / "ipos_archive.json").write_text(json.dumps(archive), encoding="utf-8")
                run_pipeline.run_pipeline(out, include_samples=True, quick=quick)
                names = ["ipos.json", "ipos_app.json"] + ([] if quick else ["ipos_archive.json"])
                for name in names:
                    text = (out / name).read_text(encoding="utf-8")
                    self.assertTrue(json.loads(text)["ipos"])
                    self.assertEqual([f for f in FIELDS if f in text], [], name)

    def test_an_ipo_kept_from_the_last_file_loses_its_old_score(self) -> None:
        kept = {"id": "u", "name": "U", "category": "sme", "status": "upcoming", "ai_score": 54, "probability_band": "49-59%", "track": {"range": "x"}}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(run_pipeline, "collect_ipos", return_value=({"ipos": [kept]}, {"ok": True})):
            run_pipeline.run_pipeline(Path(tmp), include_samples=True, quick=True)
        self.assertFalse({"ai_score", "probability_band", "track"} & kept.keys())

    def test_only_the_shared_report_is_fetched(self) -> None:
        page = (Path(__file__).parent / "fixtures" / "gmp_report.html").read_text(encoding="utf-8")
        urls: list[str] = []

        def fetch(url, **_):
            urls.append(url)
            return FetchResult(ok=True, text=page)

        ipos: list[dict] = []
        ipo_aggregator_sync._merge_live_gmp(ipos, mock.Mock(), mock.Mock(), "2026-12-07T00:00:00Z", [], {}, fetch_fn=fetch)
        self.assertEqual(urls, [GMP_REPORT_URL])
        self.assertTrue(ipos)  # the IPO list itself still comes through

    def test_gmp_headlines_are_left_out_but_not_sebi_warnings(self) -> None:
        self.assertTrue(_GMP_NEWS.search("Carlsberg India IPO GMP jumps to Rs 110"))
        self.assertTrue(_GMP_NEWS.search("Grey market premium hints at strong debut"))
        self.assertFalse(_GMP_NEWS.search("SEBI warns investors about grey market premium"))
        self.assertFalse(_GMP_NEWS.search("Carlsberg India IPO subscribed 64 times"))


if __name__ == "__main__":
    unittest.main()
