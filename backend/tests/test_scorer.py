"""Listing-gain estimates: counted from real past listings, never rewritten after the result."""

from __future__ import annotations

import unittest

from collectors.prediction_scorer import build_predictions_payload, score_ipo
from collectors.track_record import build_track_record, listed, validate_track_record


def _past(n: int, board: str, gmp: float, gain: float, now: float = 5.0, start: int = 0, lead: int = 7) -> list[dict]:
    return [{"id": f"{board}{gmp}{gain}{k}", "name": f"Co {board} {k + start}", "category": board, "price_max": 100,
             "gmp_inr": gmp, "listing_gain_pct": gain, "ltp_gain_pct": now, "subscription_total": 2,
             "lead_manager": {"id": lead, "name": "Lead Ltd."},
             "dates": {"listing": f"2026-{1 + (k + start) // 28:02d}-{1 + (k + start) % 28:02d}"}} for k in range(n)]


ARCHIVE = (_past(20, "mainboard", 40, 35) + _past(3, "mainboard", 80, 70, start=20)
           + _past(15, "mainboard", 0, -4, start=23) + _past(5, "mainboard", 0, 2, start=38) + _past(35, "sme", 3, -1, start=43))


class TestEstimate(unittest.TestCase):
    def test_compares_with_the_same_board_and_gmp(self) -> None:
        past = listed(ARCHIVE)
        hot = score_ipo({"id": "a", "name": "A", "category": "mainboard", "status": "open", "gmp_pct": 45.0}, past)
        self.assertEqual((hot["track"]["n"], hot["track"]["up"], hot["track"]["median"]), (20, 20, 35))
        self.assertEqual(hot["track"]["label"], "Mainboard IPOs with a GMP of 30 to 60%")
        self.assertTrue(85 < hot["ai_score"] < 100)  # 20 of 20 is still not a certainty
        cold = score_ipo({"id": "b", "name": "B", "category": "mainboard", "status": "allotment_out", "gmp_pct": 0.0}, past)
        self.assertEqual((cold["track"]["n"], cold["track"]["up"]), (20, 5))
        early = score_ipo({"id": "c", "name": "C", "category": "mainboard", "status": "upcoming"}, past)
        self.assertEqual((early["track"]["label"], early["track"]["n"]), ("Mainboard IPOs", 43))  # not quoted yet
        self.assertNotIn("ai_score", early)  # the same for every mainboard IPO: not an estimate of this one
        self.assertNotIn("range", early["track"])

    def test_a_bank_never_gets_another_banks_results(self) -> None:
        def lead(bank, name):
            return {"lead_manager": {"id": bank, "name": name}}
        rows = listed([{**i, **(lead(12, "Kotak" if n % 10 else "JM") if n < 20 else lead(113, "Kotak" if n % 2 else "IIFL"))}
                       for n, i in enumerate(ARCHIVE)])
        self.assertEqual({r["lead"]["name"] for r in rows if r["lead"]}, {"Kotak"})
        self.assertEqual(sum(bool(r["lead"]) for r in rows), 20)

    def test_past_results_by_final_subscription(self) -> None:
        past = listed([{**i, "subscription_total": 3 if n % 2 else 150} for n, i in enumerate(ARCHIVE)] + [{**_past(1, "mainboard", 0, 9, start=99)[0], "subscription_total": 1.5}])
        ipo = {"id": "a", "name": "A", "category": "mainboard", "status": "open"}
        rows = score_ipo(ipo, past)["track"]["demand"]
        self.assertEqual([(r["from"], r["to"]) for r in rows], [(2, 5), (100, None)])  # one IPO at 1.5x is no group
        self.assertEqual(sum(r["n"] for r in rows), 43)
        self.assertNotIn("demand", score_ipo({**ipo, "status": "listed"}, past)["track"])

    def test_few_listings_in_a_band_join_the_next_one(self) -> None:
        t = score_ipo({"id": "a", "name": "A", "category": "mainboard", "status": "open", "gmp_pct": 90.0}, listed(ARCHIVE))["track"]
        self.assertEqual((t["label"], t["n"]), ("Mainboard IPOs with a GMP above 30%", 23))

    def test_no_estimate_without_history_or_for_a_trust(self) -> None:
        self.assertEqual(score_ipo({"id": "a", "name": "A", "category": "mainboard"}, []), {})
        self.assertEqual(score_ipo({"id": "n", "name": "NDR InvIT Trust", "category": "mainboard"}, listed(ARCHIVE)), {})

    def test_lead_manager_record_needs_the_same_manager(self) -> None:
        ipo = {"id": "a", "name": "A", "category": "sme", "status": "open", "profile": {"lead_manager": {"id": 7, "name": "Lead Ltd."}}}
        self.assertEqual(score_ipo(ipo, listed(ARCHIVE))["track"]["lead"]["n"], 35)
        ipo["profile"]["lead_manager"]["id"] = 8
        self.assertNotIn("lead", score_ipo(ipo, listed(ARCHIVE))["track"])


class TestLedger(unittest.TestCase):
    def ledger(self, ipo: dict, previous: dict, today: str, archive: list | None = None) -> dict:
        ipo = {"name": "A", "track": {"chance": 0.8, "label": "x"}, "ai_score": 80, "probability_band": "70-90%", **ipo}
        rows = build_predictions_payload([ipo], False, previous, archive, today)["predictions"]
        return rows[0] if rows else {}

    def test_estimate_is_frozen_on_listing_day(self) -> None:
        old = {"predictions": [{"ipo_id": "a", "ipo_name": "A", "made_at": "2026-12-10T10:00:00Z", "probability": 0.4, "basis": "SME IPOs",
                                "actual_gain": None, "resolved_at": None}]}
        row = self.ledger({"id": "a", "status": "listed", "price_max": 100, "listing_price": 112,
                           "dates": {"listing": "2026-12-11"}}, old, "2026-12-11")
        self.assertEqual((row["probability"], row["actual_gain"], row["resolved_at"]), (0.4, 12.0, "2026-12-11"))
        # Gone from the live list a week later: the row stays.
        kept = build_predictions_payload([], False, {"predictions": [row]}, [], "2026-12-18")["predictions"]
        self.assertEqual(kept, [row])

    def test_estimates_made_after_the_listing_never_count(self) -> None:
        fake = {"predictions": [{"ipo_id": "a", "ipo_name": "A", "made_at": "2026-12-13T10:00:00Z", "probability": 0.9,
                                 "actual_gain": 12.0, "resolved_at": "2026-12-11"}]}
        self.assertEqual(build_predictions_payload([], False, fake, [], "2026-12-13")["predictions"], [])
        self.assertEqual(self.ledger({"id": "a", "status": "listed", "dates": {"listing": "2026-12-11"}}, {}, "2026-12-13"), {})


class TestTrackRecord(unittest.TestCase):
    def test_boards_bands_and_backtest(self) -> None:
        data = build_track_record(ARCHIVE + _past(90, "sme", 20, 10, start=80), "t")
        self.assertEqual(validate_track_record(data), [])
        main = data["boards"]["mainboard"]
        self.assertEqual((main["n"], main["up"], main["recent"]["n"]), (43, 28, 30))
        self.assertEqual([b["label"] for b in main["gmp"]], ["a GMP above 60%", "a GMP of 30 to 60%", "no GMP"])
        self.assertEqual(main["leads"][0]["n"], 43)
        self.assertTrue(data["backtest"])
        self.assertEqual(validate_track_record(build_track_record([], "t")), ["track_record: no listed IPOs to measure"])


if __name__ == "__main__":
    unittest.main()
