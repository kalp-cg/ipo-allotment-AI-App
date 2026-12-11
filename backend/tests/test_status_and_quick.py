"""Right tab for every IPO (dates decide), final subscription numbers, and the quick market-hours run."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import run_pipeline as rp
from collectors.base import FetchResult
from collectors.gmp_collector import parse_gmp_report
from collectors.ipo_collector import effective_lifecycle_status
from collectors.prediction_scorer import build_predictions_payload, score_ipo
from collectors.rhp_facts import promoter_cost
from collectors.subscription_collector import attach_subscriptions

FIXTURES = Path(__file__).parent / "fixtures"
PAGE = (FIXTURES / "subscription_encube.html").read_text(encoding="utf-8")


def ist(day: int, hour: int, minute: int = 0) -> datetime:
    """December 2026 IST wall-clock time, as UTC."""
    total = hour * 60 + minute - 330
    return datetime(2026, 12, day, total // 60, total % 60, tzinfo=timezone.utc)


class TestStatusFromDates(unittest.TestCase):
    DATES = {"open": "2026-12-03", "close": "2026-12-07"}

    def status(self, raw: str, now: datetime, dates=None) -> str:
        return effective_lifecycle_status({"status": raw, "dates": dates or self.DATES}, now_utc=now)

    def test_dates_decide_between_upcoming_and_open(self) -> None:
        self.assertEqual(self.status("upcoming", ist(7, 10)), "open")  # last day: the reported bug
        self.assertEqual(self.status("upcoming", ist(3, 9)), "open")
        self.assertEqual(self.status("open", ist(2, 23)), "upcoming")  # source flipped early
        self.assertEqual(self.status("upcoming", ist(7, 17)), "allotment_pending")
        self.assertEqual(self.status("upcoming", ist(9, 10)), "allotment_pending")

    def test_later_stages_and_missing_dates_keep_the_source_status(self) -> None:
        for raw in ("allotment_pending", "allotment_out", "listed"):
            self.assertEqual(self.status(raw, ist(5, 12)), raw)
        self.assertEqual(self.status("upcoming", ist(5, 12), {"open": ""}), "upcoming")
        self.assertEqual(self.status("upcoming", ist(5, 12), {"open": "2026-12-03"}), "open")  # close not announced

    def test_closing_today_badge_is_open(self) -> None:
        page = (FIXTURES / "gmp_report.html").read_text(encoding="utf-8")
        at = page.index("Encube Ethicals")
        i = page.index(">O<", at)
        page = page[:i] + ">CT<" + page[i + 3:]
        rows = {r["name"]: r for r in parse_gmp_report(page, now_utc=ist(7, 10))}
        self.assertEqual(rows["Encube Ethicals"]["status"], "open")


class TestSubscriptionFinal(unittest.TestCase):
    def run_at(self, ts: str) -> bool:
        ipo = {"id": "e", "status": "allotment_pending", "dates": {"close": "2026-12-04"}, "sources": {},
               "aggregator_url": "https://www.investorgain.com/gmp/e-ipo/1/"}
        attach_subscriptions([ipo], lambda u: FetchResult(ok=True, text=PAGE), {}, [], ts)
        return ipo["subscription_final"]

    def test_numbers_right_after_5pm_are_not_final(self) -> None:
        self.assertFalse(self.run_at("2026-12-04T11:35:00Z"))  # 5:05 PM IST, closing day
        self.assertTrue(self.run_at("2026-12-04T14:35:00Z"))  # 8:05 PM IST
        self.assertTrue(self.run_at("2026-12-05T04:00:00Z"))

    def test_soonest_to_close_is_read_first(self) -> None:
        asked = []
        ipos = [{"id": f"i{n}", "status": "open", "dates": {"close": f"2026-12-{30 - n:02d}"}, "sources": {},
                 "aggregator_url": f"https://www.investorgain.com/gmp/i{n}/1/"} for n in range(25)]
        attach_subscriptions(ipos, lambda u: asked.append(u) or FetchResult(ok=False), {}, [], "2026-12-04T05:00:00Z")
        self.assertIn("/i24/", asked[0])


class TestScoreAndFacts(unittest.TestCase):
    def test_offer_for_sale_is_not_scored_as_fresh_money(self) -> None:
        ofs = {"profile": {"ofs_cr": 2830.79}}
        fresh = {"profile": {"fresh_issue_cr": 100.0}}
        self.assertNotIn("Fresh issue %", [d["factor"] for d in score_ipo(ofs)["drivers"] if d["weight"]])
        self.assertGreater(score_ipo(fresh)["probability"], score_ipo(ofs)["probability"])

    def test_no_sample_track_record_in_live_data(self) -> None:
        self.assertEqual(build_predictions_payload([], include_samples=False)["predictions"], [])

    def test_promoter_cost_never_mixes_in_investors(self) -> None:
        mixed = ("9. Details of weighted average cost of acquisition of equity shares of our Promoter (also the Promoter\n"
                 "Selling Shareholder) and Investor Selling Shareholder\nMehul Shah\n186,476,100 0.08\n"
                 "Frontier Holdings\n45,789,990 199.31\nAs certified by X\n")
        self.assertIsNone(promoter_cost([mixed]))


class TestQuickRun(unittest.TestCase):
    def test_quick_after_a_recent_full_run_at_any_hour(self) -> None:
        full = {"full_run_at": "2026-12-07T04:30:00Z"}  # Monday 10:00 IST
        self.assertTrue(rp.should_run_quick(full, ist(7, 11)))
        self.assertFalse(rp.should_run_quick({**full, "collectors": {"ai": {"waiting": 3}}}, ist(7, 11, 45)))
        self.assertTrue(rp.should_run_quick({**full, "collectors": {"ai": {"waiting": 0}}}, ist(7, 11)))
        self.assertFalse(rp.should_run_quick(full, ist(7, 12, 30)))  # full run too old
        late = {"full_run_at": "2026-12-07T15:00:00Z"}  # 8:30 PM IST
        self.assertTrue(rp.should_run_quick(late, ist(7, 21, 15)))  # allotments come out at night
        midnight = {"full_run_at": "2026-12-07T18:00:00Z"}  # 11:30 PM IST
        self.assertTrue(rp.should_run_quick(midnight, ist(7, 24, 10)))  # and after midnight (Swara Baby, 12:04 AM)
        self.assertFalse(rp.should_run_quick({}, ist(7, 11)))
        saturday = {"full_run_at": "2026-12-05T05:00:00Z"}  # 10:30 AM IST
        self.assertTrue(rp.should_run_quick(saturday, ist(5, 11)))
        self.assertFalse(rp.should_run_quick(saturday, ist(5, 13)))
        # Weekday 17:50–18:46 IST stays quick even if full_run_at is >2h old; resumes full at 18:47.
        morning = {"full_run_at": "2026-12-07T04:30:00Z", "collectors": {"ai": {"waiting": 2}}}  # 10:00 IST
        self.assertTrue(rp.should_run_quick(morning, ist(7, 18, 5)))
        self.assertTrue(rp.should_run_quick(morning, ist(7, 18, 37)))
        self.assertFalse(rp.should_run_quick(morning, ist(7, 18, 47)))
        self.assertFalse(rp.should_run_quick(morning, ist(12, 18, 5)))  # Saturday evening: not rush

    def test_quick_run_keeps_slow_work_and_refreshes_ipos(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            rp.run_pipeline(out)
            ipos = json.loads((out / "ipos.json").read_text())
            ipos["ipos"][0].update(ai={"facts_hash": "x"}, prospectus={"pdf": "p"}, logo="logos/a.png")
            (out / "ipos.json").write_text(json.dumps(ipos))
            news = (out / "news.json").read_text()
            full_at = json.loads((out / "status.json").read_text())["full_run_at"]
            with mock.patch.object(rp, "collect_news", side_effect=AssertionError("slow work in a quick run")):
                ok, status = rp.run_pipeline(out, quick=True)
            self.assertTrue(ok)
            self.assertEqual(status["full_run_at"], full_at)
            self.assertIn("news", status["collectors"])  # last known state, not dropped
            first = json.loads((out / "ipos.json").read_text())["ipos"][0]
            self.assertEqual(first["prospectus"], {"pdf": "p"})
            self.assertEqual(first["logo"], "logos/a.png")
            self.assertEqual((out / "news.json").read_text(), news)


class TestWatchNow(unittest.TestCase):
    def test_watches_only_what_is_due_and_sees_it_come_out(self) -> None:
        from datetime import datetime, timezone
        from unittest import mock
        import watch_now
        from collectors import ipo_collector
        from collectors.base import FetchResult

        now = datetime.now(timezone.utc)
        today = now.astimezone(watch_now.IST).date().isoformat()
        waiting = {"id": "swara", "status": "allotment_pending", "dates": {"allotment": today}}
        anchor = {"id": "mother", "status": "upcoming", "profile": {"anchor": {"date": today}}}
        ipos = [waiting, anchor, dict(waiting, id="later", dates={"allotment": "9999-01-01"}),
                dict(anchor, id="linked", anchor_file="x"), {"id": "open", "status": "open"}]
        self.assertEqual([i["id"] for i in watch_now.due_now(ipos, now)], ["swara", "mother"])

        def out(ipo, page):
            res = mock.Mock(return_value=FetchResult(ok=True, text=page))
            with mock.patch.object(ipo_collector, "polite_fetch", res):
                return watch_now.is_out(ipo, None, None)

        self.assertTrue(out(waiting, '<s data-ipo-slug="swara-ipo" data-ipo-status="Allotment Out">'))
        self.assertFalse(out(waiting, '<s data-ipo-slug="swara-ipo" data-ipo-status="Allotment Awaited">'))
        self.assertTrue(out(anchor, "https://nsearchives.nseindia.com/content/ipo/ANCHOR_MOTHER.zip"))
        self.assertFalse(out(anchor, "nothing"))
        self.assertEqual(waiting["status"], "allotment_pending")

    def test_watches_the_registrars_own_list(self) -> None:
        import io
        from datetime import datetime, timezone
        from unittest import mock
        import watch_now

        today = datetime.now(timezone.utc).astimezone(watch_now.IST).date().isoformat()
        encube = {"id": "encube_ethicals", "name": "Encube Ethicals", "status": "allotment_pending",
                  "adapter_id": "mufg_intime", "dates": {"allotment": today}}

        def out(ipo, names):
            rows = "".join(f"<company_id>1</company_id><companyname>{n}</companyname>" for n in names)
            with mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: io.BytesIO(json.dumps({"d": rows}).encode())) as net:
                return watch_now.out_at_registrar([ipo]), net.call_count

        self.assertEqual(out(encube, ["Swara Baby Products Limited - IPO"]), ([], 1))
        self.assertEqual(out(encube, ["Encube Ethicals Limited - IPO"]), (["encube_ethicals"], 1))
        self.assertEqual(encube["status"], "allotment_pending")
        self.assertEqual(out(dict(encube, adapter_id="bigshare"), []), ([], 0))  # refuses us: left alone

        mehta = {"id": "mehta_hitech", "name": "Mehta Hitech", "status": "allotment_pending", "adapter_id": "kfintech", "dates": {"allotment": today}}
        kfin_js = "JSON.parse('[{\"clientId\":\"89811721760\",\"name\":\"MEHTA HITECH INDUSTRIES LIMITED\"}]')"
        def fake_kfin_open(req, timeout=8):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            body = json.dumps({"files": {"main.js": "./static/js/main.js"}}) if "asset-manifest.json" in url else kfin_js
            return io.BytesIO(body.encode())
        with mock.patch("urllib.request.urlopen", side_effect=fake_kfin_open):
            self.assertEqual(watch_now.out_at_registrar([mehta]), ["mehta_hitech"])

    def test_anchor_list_on_ipo_premium(self) -> None:
        from unittest import mock
        from collectors import ipo_collector
        from collectors.base import FetchResult

        page = "https://www.ipopremium.in/view/ipo/1468/aditya-creative-ornaments-ltd"
        pdf = "https://assets.ipopremium.in/images/ipo/aditya_creative_ornaments_ltd_nse_sme_anchor_1796735398.pdf"
        site = {ipo_collector.IPOPREMIUM_HOME: f'<a href="{page}">', page: f'<a href="{pdf}" class="ip-btn">Anchor List</a>'}

        def fetch(url, **_kwargs):
            return FetchResult(ok=True, text=site.get(url, ""))

        with mock.patch.object(ipo_collector, "polite_fetch", side_effect=fetch):
            self.assertEqual(ipo_collector.find_anchor_file({"id": "aditya_creative_ornaments"}, None, None), pdf)
            self.assertIsNone(ipo_collector.find_anchor_file({"id": "aditya_birla"}, None, None))
            site[page] = "<td>Anchor</td>"
            self.assertIsNone(ipo_collector.find_anchor_file({"id": "aditya_creative_ornaments"}, None, None))

    def test_watches_flows_in_evening_window(self) -> None:
        from collectors import market_flows
        from collectors.base import FetchResult
        import watch_now

        # Fri 11 Dec 2026 18:05 IST, flows still on Dec 10
        fri_1805 = ist(11, 18, 5)
        stale_flows = {"days": [{"date": "2026-12-10", "fii": {"net": -100}, "dii": {"net": 200}}], "checked_at": "2026-12-11T12:34:55Z"}
        self.assertTrue(watch_now.flows_due_now(stale_flows, fri_1805))
        self.assertFalse(watch_now.flows_due_now({"days": [{"date": "2026-12-11", "fii": {"net": 1}, "dii": {"net": 2}}]}, fri_1805))
        self.assertFalse(watch_now.flows_due_now(stale_flows, ist(11, 17, 0)))
        self.assertFalse(watch_now.flows_due_now(stale_flows, ist(12, 18, 5)))  # Saturday

        row = "<tr><th>11 Dec 2026</th>" + "".join(f"<td>{n}</td>" for n in ("13,120.6", "13,565.1", "-444.4", "15,314.1", "14,041.8", "1,272.3")) + "</tr>"
        with mock.patch.object(market_flows, "polite_fetch", return_value=FetchResult(ok=True, text=row)):
            with mock.patch.dict("os.environ", {"UPSTOX_ANALYTICS_TOKEN": ""}):
                self.assertTrue(watch_now.is_flows_out(stale_flows, mock.Mock(), mock.Mock(), now=fri_1805))


if __name__ == "__main__":
    unittest.main()
