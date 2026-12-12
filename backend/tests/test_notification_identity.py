"""One company, one IPO, one alert: the real faults of 11-12 Dec 2026, replayed."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import run_pipeline as rp
from collectors.alerts_builder import build_alerts_payload
from collectors.ipo_aggregator_sync import _keep_missing
from collectors.ipo_ipoji_sync import apply_ipoji_list_badges, merge_ipoji_cards
from collectors.push_notifier import detect_events

TS = "2026-12-12T04:00:00Z"
NOW = datetime(2026, 12, 12, 4, 0, tzinfo=timezone.utc)


def _card(slug: str, name: str, opens: str, closes: str, price: float = 0.0, out: bool = False) -> dict:
    return {"slug": slug, "name": name, "open": opens, "close": closes, "category": "mainboard",
            "listing_exchanges": "NSE, BSE", "price_min": price, "price_max": price, "lot_size": 0,
            "issue_size_cr": None, "allotment_out": out, "detail_url": f"https://www.ipoji.com/ipo/{slug}"}


def _ipo(ipo_id: str, name: str, opens: str, closes: str, price: float = 0.0, **kw) -> dict:
    return {"id": ipo_id, "name": name, "aliases": [name], "category": "mainboard", "status": "upcoming",
            "data_origin": "live", "price_min": price, "price_max": price, "adapter_id": "mufg_intime",
            "dates": {"open": opens, "close": closes, "allotment": "2026-12-16", "listing": "2026-12-18"}, **kw}


def _main_source() -> list[dict]:
    return [
        _ipo("oyo", "OYO", "2026-12-11", "2026-12-15", 13.0),
        _ipo("social_worth_technologies", "Social Worth Technologies", "2026-12-10", "2026-12-14", 179.0),
        _ipo("lalbaba_engineering", "Lalbaba Engineering", "2026-12-10", "2026-12-14", 422.0),
        _ipo("ndr_invit_trust_invit", "NDR InvIT Trust InvIT", "2026-12-18", "2026-12-22"),
    ]


def _cards(out: bool = False) -> list[dict]:
    return [
        _card("oyo-ipo", "Oravel Stays (OYO IPO)", "2026-12-11", "2026-12-15", 13.0, out),
        _card("fibe-ipo", "Fibe", "2026-12-10", "2026-12-14", 179.0, out),
        _card("lalbaba-engineering-ipo", "Lalbaba Engineering", "2026-12-10", "2026-12-14", 422.0),
        _card("ndr-invit-trust-invit", "NDR InvIT Trust InvIT Details", "2026-12-18", "2026-12-22"),
    ]


class TestOneCompanyOneIpo(unittest.TestCase):
    def test_other_names_join_the_ipo_we_have(self) -> None:
        ipos = _main_source()
        merge_ipoji_cards(ipos, _cards(), TS, now_utc=NOW)
        self.assertEqual(len(ipos), 4)
        self.assertEqual(ipos[0]["ipoji_url"], "https://www.ipoji.com/ipo/oyo-ipo")
        self.assertIn("Fibe", ipos[1]["aliases"])

    def test_same_dates_and_price_twice_is_not_guessed(self) -> None:
        ipos = [_ipo("a_one", "Alpha One", "2026-12-17", "2026-12-21", 100.0), _ipo("b_two", "Beta Two", "2026-12-17", "2026-12-21", 100.0)]
        merge_ipoji_cards(ipos, [_card("gamma-ipo", "Gamma Three", "2026-12-17", "2026-12-21", 100.0)], TS, now_utc=NOW)
        self.assertEqual([i["id"] for i in ipos], ["a_one", "b_two", "gamma_three"])

    def test_allotment_label_reaches_ipos_with_another_name(self) -> None:
        ipos = _main_source()
        for ipo in ipos[:2]:
            ipo["status"] = "allotment_pending"
        later = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)
        merge_ipoji_cards(ipos, _cards(out=True), TS, now_utc=later)
        self.assertEqual(apply_ipoji_list_badges(ipos, _cards(out=True), TS, now_utc=later), 2)
        self.assertEqual([i["status"] for i in ipos[:2]], ["allotment_out", "allotment_out"])

    def test_old_duplicates_go_away_and_nobody_is_alerted(self) -> None:
        before = _main_source() + [_ipo("fibe", "Fibe", "2026-12-10", "2026-12-14", 179.0, status="open")]
        previous = {i["id"]: i for i in before}
        ipos = _main_source()
        merge_ipoji_cards(ipos, _cards(), TS, now_utc=NOW, previous_by_id=previous)
        _keep_missing(ipos, previous, TS, [], NOW)
        self.assertNotIn("fibe", {i["id"] for i in ipos})
        # First seen as "Fibe", later listed under its legal name: still the same IPO.
        self.assertEqual(detect_events({"ipos": [before[-1]]}, {"ipos": [ipos[1]]}), [])

    def test_main_source_down_keeps_registrar_and_allotment_date(self) -> None:
        known = _main_source()
        merge_ipoji_cards(known, _cards(), TS, now_utc=NOW)
        ipos: list[dict] = []
        merge_ipoji_cards(ipos, _cards(), TS, now_utc=NOW, previous_by_id={i["id"]: i for i in known})
        self.assertEqual({i["id"] for i in ipos}, {i["id"] for i in known})
        oyo = next(i for i in ipos if i["id"] == "oyo")
        self.assertEqual((oyo["adapter_id"], oyo["dates"]["allotment"], oyo["status"]), ("mufg_intime", "2026-12-16", "open"))


class TestAlertTimes(unittest.TestCase):
    def test_a_missed_run_does_not_make_old_allotments_new(self) -> None:
        ipo = {"id": "x", "name": "X", "status": "listed", "allotment_live": True, "detected_at": "2026-12-11T16:54:11Z", "dates": {}}
        log = {"allotment_live_x": "2026-12-09T15:56:21Z"}
        wrong = {"alerts": [{"id": "allot_x", "detected_at": "2026-12-11T16:54:11Z"}]}  # also repairs what is published
        [alert] = build_alerts_payload([ipo], now_utc=NOW, push_log=log, previous_alerts=wrong)["alerts"]
        self.assertEqual(alert["detected_at"], "2026-12-09T15:56:21Z")


class TestAlertsBeforeSlowWork(unittest.TestCase):
    def _main(self, sent: int) -> list[bool]:
        runs: list[bool] = []

        def fake_run(*_a, quick=False, **_kw):
            runs.append(quick)
            return True, {"collectors": {"push": {"sent": sent}}}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(rp, "run_pipeline", fake_run), \
             mock.patch("sys.argv", ["run_pipeline.py", "--live", "--auto", "--output-dir", str(Path(tmp))]):
            self.assertEqual(rp.main(), 0)
        return runs

    def test_full_run_sends_first(self) -> None:
        self.assertEqual(self._main(sent=1), [True])  # published at once; the next run does the slow work
        self.assertEqual(self._main(sent=0), [True, False])


if __name__ == "__main__":
    unittest.main()
