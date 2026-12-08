"""Tests for the explainable logistic prediction scorer."""

from __future__ import annotations

import unittest

from collectors.prediction_scorer import score_ipo


class TestPredictionScorer(unittest.TestCase):
    def test_probability_bounds_and_drivers(self) -> None:
        strong_ipo = {
            "gmp_pct": 35.0,
            "pe_ratio": 18.0,
            "sector_pe": 28.0,
            "anchor_pct": 30.0,
            "fresh_issue_pct": 90.0,
            "market_trend_30d": 3.0,
            "subscription": {"retail": 25.0, "nii": 40.0, "qib": 60.0},
        }
        weak_ipo = {
            "gmp_pct": -5.0,
            "pe_ratio": 55.0,
            "sector_pe": 25.0,
            "anchor_pct": 0.0,
            "fresh_issue_pct": 10.0,
            "market_trend_30d": -4.0,
            "subscription": {"retail": 0.4, "nii": 0.2, "qib": 0.1},
        }
        s_res = score_ipo(strong_ipo)
        w_res = score_ipo(weak_ipo)
        self.assertGreater(s_res["probability"], w_res["probability"])
        self.assertTrue(0.0 <= w_res["probability"] <= 1.0)
        self.assertTrue(0.0 <= s_res["probability"] <= 1.0)
        self.assertTrue(0 <= w_res["ai_score"] <= 100)
        self.assertTrue(0 <= s_res["ai_score"] <= 100)
        self.assertGreater(s_res["ai_score"], w_res["ai_score"])
        self.assertEqual(len(s_res["drivers"]), 4)
        self.assertEqual(s_res["label"], "historical-pattern estimate")


if __name__ == "__main__":
    unittest.main()
