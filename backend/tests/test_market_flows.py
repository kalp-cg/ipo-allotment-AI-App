"""FII/DII flows and hand-written announcements (fixture-based, no network)."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from collectors import market_flows
from collectors.alerts_builder import active_announcements, build_alerts_payload, validate_alerts_payload
from collectors.base import FetchResult
from collectors.market_flows import collect_flows, parse_flows, validate_flows_payload
from collectors.push_notifier import flows_event

PAGE = (Path(__file__).parent / "fixtures" / "fii_dii_groww.html").read_text(encoding="utf-8")
DAYS = parse_flows(PAGE)


def utc(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


class TestFlows(unittest.TestCase):
    def test_parses_rows_newest_first(self) -> None:
        self.assertEqual(len(DAYS), 10)
        self.assertEqual(DAYS[0], {"date": "2026-12-04", "fii": {"buy": 12452.48, "sell": 12908.79, "net": -456.31},
                                   "dii": {"buy": 16147.01, "sell": 15403.82, "net": 743.19}})
        self.assertEqual(validate_flows_payload({"days": DAYS}), [])

    def run_at(self, previous, now, page=PAGE):
        with mock.patch.object(market_flows, "polite_fetch", return_value=FetchResult(ok=True, text=page)) as fetch:
            payload, status = collect_flows(previous, True, robots=mock.Mock(), limiter=mock.Mock(), now_utc=now)
        return payload, status, fetch.call_count

    def test_schedule(self) -> None:
        prev = {"days": DAYS[1:], "checked_at": "2026-12-04T11:00:00Z"}  # latest 03 Dec
        # Fri 04 Dec, 4 PM IST: too early.
        self.assertEqual(self.run_at(prev, utc(2026, 12, 4, 10, 30))[2], 0)
        # Fri 04 Dec, 6:15 PM IST: due; today's row arrives.
        payload, status, calls = self.run_at(prev, utc(2026, 12, 4, 12, 45))
        self.assertEqual((calls, payload["days"][0]["date"], status["ok"]), (1, "2026-12-04", True))
        # Same evening after today's row: never asked again.
        self.assertEqual(self.run_at(payload, utc(2026, 12, 4, 14, 0))[2], 0)
        # Saturday evening: markets shut.
        self.assertEqual(self.run_at(prev, utc(2026, 12, 5, 13, 0))[2], 0)
        # Asked 3 minutes ago without today's row: wait CHECK_EVERY.
        recent = dict(prev, checked_at="2026-12-04T12:42:00Z")
        self.assertEqual(self.run_at(recent, utc(2026, 12, 4, 12, 45))[2], 0)
        # First run ever: fetch at any time.
        self.assertEqual(self.run_at(None, utc(2026, 12, 6, 3, 0))[2], len(market_flows.SOURCES))  # Sunday: no row for today, so every source

    def test_reads_5paisa_first_and_never_goes_back_a_day(self) -> None:
        row = "<tr><th scope='row'>07 Dec 2026</th>" + "".join(f"<td><span>{n}</span></td>" for n in (
            "12,305.20", "11,621.60", "683.60", "16,205.40", "12,860.80", "3,344.60")) + "</tr>"
        now = utc(2026, 12, 7, 12, 45)
        payload, _, calls = self.run_at({"days": DAYS, "checked_at": "2026-12-07T12:00:00Z"}, now, page=row)
        self.assertEqual((calls, payload["days"][0]["fii"]["net"], payload["days"][0]["dii"]["net"]), (1, 683.6, 3344.6))
        self.assertIn("5paisa", payload["sources"]["flows"]["name"])
        later, status, _ = self.run_at(dict(payload, checked_at="2026-12-08T12:00:00Z"), utc(2026, 12, 8, 12, 45))  # both sites still on 04 Dec
        self.assertEqual((later["days"], status["ok"]), (payload["days"], False))

    def test_niftytrader_fills_in_when_the_others_are_late(self) -> None:
        # 8 Dec 2026, 6:22 PM: 5paisa and Groww were still on 7 Dec, so nobody was notified.
        def page(*rows):
            series = [{"created_at": f"{d}T00:00:00", "fii_net_value": f, "dii_net_value": i} for d, f, i in rows]
            return ('<script id="__NEXT_DATA__" type="application/json">'
                    + json.dumps({"props": {"pageProps": {"series": series}}}) + "</script>")

        monday = ("2026-12-07", 683.64, 3344.6)
        nifty = page(monday, ("2026-12-08", -10230.39, 14879.4))

        def fetch(url, *args, **kwargs):
            return FetchResult(ok=True, text=nifty if "niftytrader" in url else PAGE)

        prev = {"days": [{"date": "2026-12-07", "fii": {"net": 683.6}, "dii": {"net": 3344.6}}], "checked_at": "2026-12-08T12:40:00Z"}
        with mock.patch.object(market_flows, "polite_fetch", side_effect=fetch):
            payload, _ = collect_flows(prev, True, robots=mock.Mock(), limiter=mock.Mock(), now_utc=utc(2026, 12, 8, 12, 52))
        self.assertEqual(payload["days"][0], {"date": "2026-12-08", "fii": {"net": -10230.39}, "dii": {"net": 14879.4}})
        self.assertEqual(validate_flows_payload(payload), [])
        [event] = flows_event(prev, payload)
        self.assertEqual(event["body"], "🌍 FII sold ₹10,230 Cr · 🇮🇳 DII bought ₹14,879 Cr")
        # Placeholder rows are never sent as the day's figures.
        for fake in (("2026-12-08", 0, 0), ("2026-12-08", 683.64, 3344.6), ("2026-12-08", None, None)):
            self.assertNotIn("2026-12-08", [d["date"] for d in parse_flows(page(monday, fake))])

    def test_failure_keeps_previous(self) -> None:
        prev = {"days": DAYS[1:], "checked_at": "2026-12-04T11:00:00Z"}
        payload, status, _ = self.run_at(prev, utc(2026, 12, 4, 12, 45), page="<html>changed</html>")
        self.assertEqual(payload["days"], DAYS[1:])
        self.assertFalse(status["ok"])
        self.assertNotEqual(payload["checked_at"], prev["checked_at"])  # waits before asking again


class TestAnnouncements(unittest.TestCase):
    def test_active_and_in_feed(self) -> None:
        raw = {"announcements": [
            {"id": "matangi", "title": "Matangi Rubber: wrong status", "body": "Check again later.", "ipo_id": "matangi_rubber", "until": "2026-12-08"},
            {"id": "old", "title": "Old", "body": "x", "until": "2026-12-01"},
            {"id": "broken", "title": "", "body": "x", "until": "2026-12-30"},
        ]}
        notes = active_announcements(raw, utc(2026, 12, 6, 6))
        self.assertEqual([n["id"] for n in notes], ["matangi"])
        self.assertEqual(active_announcements({}, utc(2026, 12, 6, 6)), [])
        payload = build_alerts_payload([], announcements=notes, flows={"days": DAYS}, now_utc=utc(2026, 12, 6, 6))
        self.assertEqual(validate_alerts_payload(payload), [])
        by_type = {a["type"]: a for a in payload["alerts"]}
        self.assertEqual(by_type["important_update"]["id"], "important_matangi")
        self.assertEqual(by_type["market_flows"]["body"], "🌍 FII sold ₹456 Cr net · 🇮🇳 DII bought ₹743 Cr net (provisional).")
        self.assertEqual(by_type["market_flows"]["flows"], {"date": "2026-12-04", "fii_net": -456.31, "dii_net": 743.19})


class TestAlertTimes(unittest.TestCase):
    def test_first_seen_time_kept_and_allotment_date_attached(self) -> None:
        from collectors.alerts_builder import build_alerts_payload
        ipo = {"id": "aj", "name": "A J Packaging", "category": "sme", "status": "allotment_out",
               "allotment_live": True, "dates": {"allotment": "2026-12-04"}}
        prev = {"alerts": [{"id": "allot_aj", "detected_at": "2026-12-04T13:05:00Z"}]}
        [a] = [x for x in build_alerts_payload([ipo], previous_alerts=prev)["alerts"] if x["id"] == "allot_aj"]
        self.assertEqual(a["detected_at"], "2026-12-04T13:05:00Z")
        self.assertEqual(a["event_date"], "2026-12-04")

    def test_listed_ipo_is_in_the_bell_only_if_the_phone_was_told(self) -> None:
        # 8 Dec 2026: the GMP report added weeks-old listed IPOs, and all showed as fresh "Allotment out".
        ipo = lambda i, st: {"id": i, "name": i, "category": "sme", "status": st, "allotment_live": True,  # noqa: E731
                             "dates": {"allotment": "2026-12-04"}}
        now = datetime.now(timezone.utc)
        ago = lambda days: (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        log = {"allotment_live_told": ago(1), "allotment_live_stale": ago(9)}
        payload = build_alerts_payload(
            [ipo("out", "allotment_out"), ipo("told", "listed"), ipo("stale", "listed"), ipo("ajwa", "listed")],
            push_log=log, previous_alerts={"alerts": [{"id": "allot_ajwa", "detected_at": ago(0.1)}]})
        self.assertEqual({a["id"] for a in payload["alerts"]}, {"allot_out", "allot_told"})


class NewIpoInBellTest(unittest.TestCase):
    def test_new_ipo_is_listed_until_it_closes_or_a_week_passes(self) -> None:
        from datetime import datetime, timedelta, timezone
        ago = lambda days: (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        ipo = lambda i, st="upcoming": {"id": i, "name": i.title(), "category": "mainboard", "status": st,  # noqa: E731
                                        "dates": {"open": "2026-12-11", "close": "2026-12-15"}}
        log = {"new_ipo_atomberg": ago(0.1), "new_ipo_old": ago(9), "new_ipo_shut": ago(1)}
        payload = build_alerts_payload([ipo("atomberg"), ipo("old"), ipo("shut", "allotment_pending"), ipo("unseen")], push_log=log)
        [a] = payload["alerts"]
        self.assertEqual((a["id"], a["title"], a["body"], a["detected_at"], a["action"]),
                         ("new_atomberg", "New IPO: Atomberg (Mainboard)", "Open 11 Dec to 15 Dec. Tap for details.", log["new_ipo_atomberg"], "open_detail"))
        self.assertEqual(validate_alerts_payload(payload), [])

    def test_new_ipo_alert_includes_price_and_lot_when_available(self) -> None:
        sill = {
            "id": "sillverton_industries",
            "name": "Sillverton Industries",
            "category": "mainboard",
            "status": "upcoming",
            "price_min": 68,
            "price_max": 72,
            "lot_size": 208,
            "dates": {"open": "2026-12-16", "close": "2026-12-18"},
        }
        single = {
            "id": "single_price",
            "name": "Single Price",
            "category": "sme",
            "status": "open",
            "price_min": 0,
            "price_max": 100,
            "lot_size": 0,
            "dates": {"open": "2026-12-16"},
        }
        now = datetime.now(timezone.utc)
        now_s = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        payload = build_alerts_payload(
            [sill, single],
            push_log={"new_ipo_sillverton_industries": now_s, "new_ipo_single_price": now_s},
            now_utc=now,
        )
        by_id = {a["id"]: a for a in payload["alerts"]}
        self.assertEqual(by_id["new_sillverton_industries"]["body"], "₹68 – ₹72/share · 208 shares/lot\nOpen 16 Dec to 18 Dec")
        self.assertEqual(by_id["new_single_price"]["body"], "₹100/share\nOpens 16 Dec")
        self.assertEqual(validate_alerts_payload(payload), [])


if __name__ == "__main__":
    unittest.main()
