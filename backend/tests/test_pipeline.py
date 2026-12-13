"""End-to-end tests for run_pipeline.py output JSONs and news deduplication."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from collectors.base import contains_pan
from collectors.news_collector import deduplicate_and_cluster
from run_pipeline import run_pipeline


class TestPipeline(unittest.TestCase):
    def test_full_pipeline_generates_valid_zero_pan_jsons(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            ok, status = run_pipeline(out, use_live_network=False)
            self.assertTrue(ok)
            self.assertTrue(status["overall_ok"])
            for fname in ("ipos.json", "news.json", "adapters.json", "glossary.json", "status.json", "predictions.json"):
                fpath = out / fname
                self.assertTrue(fpath.exists(), f"Missing {fname}")
                data = json.loads(fpath.read_text(encoding="utf-8"))
                self.assertFalse(contains_pan(data), f"PAN found in {fname}")
            ipos_data = json.loads((out / "ipos.json").read_text(encoding="utf-8"))
            self.assertTrue(any(i["id"] == "mehta_hitech_2026" for i in ipos_data["ipos"]))
            self.assertTrue(any(i["id"] == "foodlink_fb_2026" for i in ipos_data["ipos"]))
            self.assertTrue(any(i["id"] == "mahanadi_coalfields_2026" for i in ipos_data["ipos"]))
            for ipo in ipos_data["ipos"]:
                self.assertNotIn("ai_score", ipo)  # no history to compare with: no estimate
                self.assertTrue(len(ipo.get("gmp_history", [])) >= 2)

    def test_news_dedup_and_clustering_prefers_official(self) -> None:
        items = [
            {
                "id": "1",
                "headline": "Bharat Grid Energy IPO allotment status out on KFinTech",
                "source": "Blog",
                "official": False,
                "url": "https://blog.example.com/a?utm_source=x",
                "tag": "Allotment",
            },
            {
                "id": "2",
                "headline": "Bharat Grid Energy IPO allotment status live on NSE",
                "source": "NSE",
                "official": True,
                "url": "https://nseindia.com/a",
                "tag": "Allotment",
            },
        ]
        clustered = deduplicate_and_cluster(items)
        self.assertEqual(len(clustered), 1)
        self.assertTrue(clustered[0]["official"])
        self.assertEqual(clustered[0]["cluster_count"], 2)


if __name__ == "__main__":
    unittest.main()
