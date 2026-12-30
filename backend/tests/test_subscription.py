"""Day-wise category subscription (no network)."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from collectors.base import FetchResult
from collectors.subscription_collector import (
    attach_subscriptions,
    parse_day_wise,
    parse_groww_detail,
    parse_groww_index,
    subscription_url,
)

PAGE = (Path(__file__).parent / "fixtures" / "subscription_encube.html").read_text(encoding="utf-8")


def encube(**kw):
    ipo = {"id": "encube", "name": "Encube Ethicals", "status": "open", "dates": {"close": "2026-12-04"},
           "aggregator_url": "https://www.investorgain.com/gmp/encube-ethicals-ipo/2365/",
           "subscription": {"retail": 0.0, "nii": 0.0, "qib": 0.0, "total": 2.0}, "sources": {}}
    ipo.update(kw)
    return ipo


class TestSubscription(unittest.TestCase):
    def test_parse_day_rows(self) -> None:
        days = parse_day_wise(PAGE)
        self.assertEqual([d["day"] for d in days], ["Day 1", "Day 2"])
        self.assertEqual({k: days[1][k] for k in ("qib", "nii", "retail", "total")},
                         {"qib": 1.48, "nii": 5.68, "retail": 1.42, "total": 2.35})
        self.assertEqual(parse_day_wise("<html/>"), [])
        self.assertEqual(subscription_url("https://www.investorgain.com/gmp/x-ipo/1/"), "https://www.investorgain.com/subscription/x-ipo/1/")

    def test_attach_open_every_run_closed_once(self) -> None:
        asked = []
        def fetch(u):
            asked.append(u)
            return FetchResult(ok=True, text=PAGE)
        ipos = [encube()]
        attach_subscriptions(ipos, fetch, {}, [], "2026-12-05T04:00:00Z")
        self.assertEqual(ipos[0]["subscription"], {"retail": 1.42, "nii": 5.68, "qib": 1.48, "total": 2.35})
        self.assertFalse(ipos[0]["subscription_final"])
        closed = [encube(status="allotment_pending")]
        attach_subscriptions(closed, fetch, {}, [], "2026-12-05T04:00:00Z")
        self.assertTrue(closed[0]["subscription_final"])
        again = [encube(status="allotment_pending", subscription={"total": 2.35})]
        attach_subscriptions(again, fetch, {"encube": closed[0]}, [], "2026-12-05T04:00:00Z")
        self.assertEqual(len(asked), 2)  # final numbers kept, not fetched again
        self.assertEqual(again[0]["subscription"]["qib"], 1.48)

    def test_lost_bids_of_a_listed_ipo_are_read_again_once_a_day(self) -> None:
        asked = []
        def fetch(text):
            return lambda u: asked.append(u) or FetchResult(ok=True, text=text)
        groww = lambda u: self.fail("not needed for a finished IPO")  # noqa: E731
        lost = [encube(id=f"i{n}", status="listed") for n in range(7)]
        attach_subscriptions(lost, fetch(PAGE), {}, [], "2026-12-30T04:00:00Z", groww_fetch=groww)
        self.assertEqual(len(asked), 5)
        self.assertEqual(lost[0]["subscription"]["qib"], 1.48)
        self.assertTrue(lost[0]["subscription_final"])
        # The rest follow in the next run, and what was found is not asked again.
        again = [encube(id=f"i{n}", status="listed") for n in range(7)]
        attach_subscriptions(again, fetch(PAGE), {i["id"]: i for i in lost}, [], "2026-12-30T04:05:00Z", groww_fetch=groww)
        self.assertEqual(len(asked), 7)
        self.assertTrue(all(i["day_wise_subscription"] for i in again))
        # A page without a table is asked once a day, not every run.
        asked.clear()
        prev = {}
        for ts in ("2026-12-30T04:00:00Z", "2026-12-30T04:05:00Z", "2026-12-31T04:00:00Z"):
            ipo = encube(status="listed")
            attach_subscriptions([ipo], fetch("<html/>"), prev, [], ts, groww_fetch=groww)
            prev = {"encube": ipo}
        self.assertEqual(len(asked), 2)

    def test_groww_newer_timestamp_overrides_stale_investorgain_and_preserves_older(self) -> None:
        groww_index = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps({
            "props": {"pageProps": {"openDataList": [
                {"searchId": "encube-ethicals-ipo", "symbol": "ENCUBE", "companyName": "Encube Ethicals Ltd", "isSme": False, "overallSubscription": 4.5},
                {"searchId": "incred-holdings-ipo", "symbol": "INCRDFIN", "companyName": "Incred Holdings", "isSme": False, "overallSubscription": 8.1},
            ]}}
        }) + "</script>"

        def make_groww_detail(sym: str, updated_at: str, qib: float, total: float) -> str:
            return '<script id="__NEXT_DATA__" type="application/json">' + json.dumps({
                "props": {"pageProps": {"ipoData": {
                    "symbol": sym,
                    "subscriptionUpdatedAt": updated_at,
                    "subscriptionRates": [
                        {"category": "QIB", "subscriptionRate": qib},
                        {"category": "NII", "subscriptionRate": 6.123},
                        {"category": "RETAIL", "subscriptionRate": 1.888},
                        {"category": "TOTAL", "subscriptionRate": total},
                    ],
                }}}
            }) + "</script>"

        self.assertEqual(len(parse_groww_index(groww_index)), 2)
        parsed = parse_groww_detail(make_groww_detail("ENCUBE", "2026-12-03T18:10:00", 8.456, 4.5))
        self.assertEqual(parsed["rates"]["qib"], 8.46)

        # Fixture Day 2 date is "4th Dec 2026 17:10"; Groww at 18:10 is newer, Groww at 16:00 is older.
        encube_newer = encube()
        incred_older = encube(id="incred_holdings", name="InCred Holdings", aggregator_url=None)
        groww_urls: list[str] = []

        def fake_groww(u: str) -> FetchResult:
            groww_urls.append(u)
            if u == "https://groww.in/ipo":
                return FetchResult(ok=True, text=groww_index)
            if "encube-ethicals-ipo" in u:
                return FetchResult(ok=True, text=make_groww_detail("ENCUBE", "2026-12-04T18:10:00", 8.456, 4.5))
            if "incred-holdings-ipo" in u:
                return FetchResult(ok=True, text=make_groww_detail("INCRDFIN", "2026-12-03T16:00:00", 3.5, 1.2))
            return FetchResult(ok=False, error="404")

        errors: list[str] = []
        attach_subscriptions(
            [encube_newer, incred_older],
            lambda _u: FetchResult(ok=True, text=PAGE),
            {},
            errors,
            "2026-12-04T12:45:00Z",
            groww_fetch=fake_groww,
        )
        self.assertEqual(errors, [])
        self.assertEqual(groww_urls.count("https://groww.in/ipo"), 1)
        self.assertEqual(encube_newer["symbol"], "ENCUBE")
        self.assertEqual(encube_newer["subscription"]["qib"], 8.46)
        self.assertEqual(encube_newer["subscription"]["total"], 4.5)
        self.assertEqual(encube_newer["day_wise_subscription"][-1]["date"], "4th Dec 2026 18:10")
        self.assertIn("Groww", encube_newer["sources"]["subscription"]["name"])
        # New IPO without InvestorGain URL still gets Groww rates & ordinal timestamp
        self.assertEqual(incred_older["symbol"], "INCRDFIN")
        self.assertEqual(incred_older["subscription"]["qib"], 3.5)
        self.assertEqual(incred_older["day_wise_subscription"][-1]["date"], "3rd Dec 2026 16:00")

        # When Groww is older than InvestorGain ("4th Dec 2026 17:10"), InvestorGain stays untouched
        encube_keep_ig = encube()
        attach_subscriptions(
            [encube_keep_ig],
            lambda _u: FetchResult(ok=True, text=PAGE),
            {},
            errors,
            "2026-12-04T12:45:00Z",
            groww_fetch=lambda u: FetchResult(ok=True, text=groww_index if u == "https://groww.in/ipo" else make_groww_detail("ENCUBE", "2026-12-04T16:00:00", 1.1, 1.0)),
        )
        self.assertEqual(encube_keep_ig["subscription"]["qib"], 1.48)
        self.assertEqual(encube_keep_ig["day_wise_subscription"][-1]["date"], "4th Dec 2026 17:10")

        # Cross-day Groww update appends Day 3 instead of leaving day_wise_subscription stale on Day 2
        encube_cross_day = encube()
        attach_subscriptions(
            [encube_cross_day],
            lambda _u: FetchResult(ok=True, text=PAGE),
            {},
            errors,
            "2026-12-05T09:00:00Z",
            groww_fetch=lambda u: FetchResult(ok=True, text=groww_index if u == "https://groww.in/ipo" else make_groww_detail("ENCUBE", "2026-12-05T14:30:00", 11.2, 5.4)),
        )
        self.assertEqual(len(encube_cross_day["day_wise_subscription"]), 3)
        self.assertEqual(encube_cross_day["day_wise_subscription"][-1]["day"], "Day 3")
        self.assertEqual(encube_cross_day["day_wise_subscription"][-1]["date"], "5th Dec 2026 14:30")
        self.assertEqual(encube_cross_day["day_wise_subscription"][-1]["qib"], 11.2)

        # Finalized prev restoration preserves Groww total & source over stale GMP seed
        finalized_prev = dict(encube_cross_day, subscription_final=True)
        restored = [encube(status="allotment_pending", subscription={"total": 2.35}, sources={"subscription": {"name": "stale"}})]
        attach_subscriptions(restored, lambda _u: FetchResult(ok=False), {"encube": finalized_prev}, errors, "2026-12-05T14:00:00Z")
        self.assertEqual(restored[0]["subscription"]["total"], 5.4)
        self.assertIn("Groww", restored[0]["sources"]["subscription"]["name"])

    def test_rates_of_a_thousand_times_have_a_comma(self) -> None:
        self.assertEqual(parse_day_wise(PAGE.replace("2.35x", "1,037.57x"))[-1]["total"], 1037.57)

    def _groww(self, at: str, total: float):
        def page(props):
            return FetchResult(ok=True, text='<script id="__NEXT_DATA__" type="application/json">'
                               + json.dumps({"props": {"pageProps": props}}) + "</script>")
        rates = [{"category": c, "subscriptionRate": total} for c in ("QIB", "NII", "RETAIL", "TOTAL")]
        return lambda u: page({"openDataList": [{"searchId": "e", "symbol": "E", "companyName": "Encube Ethicals"}]}) \
            if u.endswith("/ipo") else page({"ipoData": {"symbol": "E", "subscriptionUpdatedAt": at, "subscriptionRates": rates}})

    def test_groww_never_leaves_old_demand_beside_its_rates(self) -> None:
        table = [{"category": "Total", "offered_shares": 100, "applied_shares": 235, "times": 2.35, "demand_cr": 1.0}]
        prev = encube()
        attach_subscriptions([prev], lambda _u: FetchResult(ok=True, text=PAGE), {}, [], "2026-12-04T12:00:00Z")
        prev["subscription_detail"] = table
        down = lambda _u: FetchResult(ok=False, error="down")
        # A little newer: InvestorGain's complete numbers stay, the list page's total does not mix in.
        kept = encube(subscription={"total": 9.0})
        attach_subscriptions([kept], down, {"encube": prev}, [], "2026-12-04T12:00:00Z", groww_fetch=self._groww("2026-12-04T17:30:00", 3.0))
        self.assertEqual((kept["subscription"]["total"], kept["subscription_detail"]), (2.35, table))
        # The next day: a new day, and no old demand.
        moved = encube()
        attach_subscriptions([moved], down, {"encube": prev}, [], "2026-12-05T06:00:00Z", groww_fetch=self._groww("2026-12-05T10:16:00", 5.0))
        self.assertEqual([d["total"] for d in moved["day_wise_subscription"]][1:], [2.35, 5.0])
        self.assertNotIn("subscription_detail", moved)

    def test_mismatched_final_numbers_are_read_again(self) -> None:
        # 30 Dec 2026: 5.38x beside a table saying 0.33x was marked final.
        wrong = encube(status="allotment_pending", subscription_final=True, subscription={"total": 5.38},
                       day_wise_subscription=[{"day": "Day 1", "date": "4th Dec 2026 16:56", "total": 5.38}],
                       subscription_detail=[{"category": "Total", "times": 0.33, "demand_cr": 116.01}])
        now = encube(status="allotment_pending", aggregator_url=None)  # the link is remembered too
        attach_subscriptions([now], lambda _u: FetchResult(ok=True, text=PAGE), {"encube": wrong}, [], "2026-12-04T14:00:00Z")
        self.assertEqual(now["subscription"]["total"], 2.35)
        self.assertEqual(len(now["day_wise_subscription"]), 2)
        self.assertTrue(now["subscription_final"])


if __name__ == "__main__":
    unittest.main()
