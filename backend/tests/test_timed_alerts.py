"""'Closes today' and 'AI has read the prospectus' notifications."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from collectors.alerts_builder import build_alerts_payload, validate_alerts_payload
from collectors.push_notifier import CHANNELS, TTL_HOURS, ai_ready_events, build_message, event_key, last_day_event, ttl

AI = {"read_document": True, "en": {"bottom_line": "The main attraction is growth. The main worry is debt."}}


def ipo(iid: str, **over) -> dict:
    return {"id": iid, "name": iid.upper(), "status": "open", "data_origin": "live", "issue_size_cr": 100, "category": "mainboard",
            "dates": {"open": "2026-12-11", "close": "2026-12-15"}, "subscription": {"total": 2.0, "qib": 0.66, "retail": 4.92}, **over}


def utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)


class TestLastDay(unittest.TestCase):
    def test_one_push_for_all_that_close_today(self) -> None:
        ipos = [ipo("small", issue_size_cr=20, subscription={}), ipo("big"), ipo("later", dates={"open": "2026-12-14", "close": "2026-12-16"})]
        (event,) = last_day_event(ipos, utc(15, 8, 45))  # 2:15 PM IST
        self.assertEqual(event["title"], "Closes today: BIG, SMALL")
        self.assertIn("BIG: total 2.0x · QIB 0.66x · retail 4.9x", event["body"])
        self.assertIn("SMALL: no bid numbers yet", event["body"])
        self.assertEqual(event_key(event), "last_day_2026-12-15")
        self.assertEqual(build_message(event)["android"]["notification"]["channel_id"], CHANNELS["last_day"])

    def test_only_in_the_afternoon_window(self) -> None:
        self.assertEqual(last_day_event([ipo("a")], utc(15, 8, 15)), [])  # 1:45 PM
        self.assertEqual(last_day_event([ipo("a")], utc(15, 10, 45)), [])  # 4:15 PM: too late to act
        self.assertEqual(last_day_event([ipo("a")], utc(14, 9)), [])

    def test_bell_keeps_what_was_sent_until_midnight(self) -> None:
        sent = last_day_event([ipo("a")], utc(15, 9))
        log = {"last_day_2026-12-15": "2026-12-15T09:00:00Z"}
        bell = build_alerts_payload([ipo("a")], utc(15, 9), push_log=log, last_day=sent)
        self.assertEqual(validate_alerts_payload(bell), [])
        self.assertEqual([a["id"] for a in bell["alerts"]], ["last_2026-12-15"])
        evening = build_alerts_payload([ipo("a")], utc(15, 15), previous_alerts=bell, push_log=log)
        self.assertEqual(evening["alerts"], bell["alerts"])
        self.assertEqual(build_alerts_payload([], utc(16, 5), previous_alerts=bell, push_log=log)["alerts"], [])


class TestAiReady(unittest.TestCase):
    def test_only_a_full_analysis_close_to_opening_and_by_day(self) -> None:
        soon = {"open": "2026-12-14", "close": "2026-12-16"}
        ipos = [
            ipo("full", ai=AI), ipo("draft", ai={**AI, "draft": True}), ipo("unread", ai={**AI, "read_document": False}),
            ipo("tomorrow", status="upcoming", dates=soon, ai=AI),
            ipo("far", status="upcoming", dates={"open": "2026-12-20"}, ai=AI), ipo("undated", status="upcoming", dates={}, ai=AI),
        ]
        self.assertEqual([e["ipo_id"] for e in ai_ready_events(ipos, utc(13, 6))], ["full", "tomorrow"])
        self.assertEqual(ai_ready_events(ipos, utc(13, 18)), [])  # 11:30 PM IST
        self.assertIn("main worry", ai_ready_events(ipos, utc(13, 6))[0]["body"])
        bell = build_alerts_payload(ipos, utc(13, 6), push_log={"ai_ready_full": "2026-12-13T06:00:00Z"})
        self.assertEqual([(a["type"], a["ipo_id"]) for a in bell["alerts"]], [("ai_ready", "full")])



class TestTtl(unittest.TestCase):
    """A phone offline overnight gets what still matters in the morning, not what has gone stale."""

    def test_every_push_type_has_one(self) -> None:
        self.assertEqual(set(CHANNELS) - {"last_day"}, set(TTL_HOURS))

    def test_closes_today_expires_at_the_5_pm_cut_off(self) -> None:
        (event,) = last_day_event([ipo("a")], utc(15, 8, 45))  # 2:15 PM IST
        self.assertEqual(build_message(event, utc(15, 8, 45))["android"]["ttl"], "9900s")  # 2 h 45 min
        self.assertEqual(ttl("last_day", utc(15, 12)), "0s")  # 5:30 PM IST: now or never

    def test_others_keep_for_hours(self) -> None:
        self.assertEqual(ttl("market_flows"), "43200s")
        self.assertEqual(ttl("allotment_live"), "259200s")


if __name__ == "__main__":
    unittest.main()
