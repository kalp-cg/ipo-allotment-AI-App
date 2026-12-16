"""End-to-end 1-day multi-run simulation & audit tracking tests for Allotly backend notifications."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import notification_report as nr
import run_pipeline as rp
from collectors.base import make_source, write_json_failsafe
from collectors.notification_audit import MAX_AUDIT_DAYS, MAX_AUDIT_EVENTS, record_audit_run, validate_notification_audit
from collectors.push_notifier import push_events


def _live_ipo(ipo_id: str, name: str, status: str = "upcoming", **kw) -> dict[str, object]:
    ipo: dict[str, object] = {
        "id": ipo_id,
        "name": name,
        "category": "mainboard",
        "status": status,
        "data_origin": "live",
        "lot_size": 100,
        "price_min": 100.0,
        "price_max": 110.0,
        "dates": {"open": "2026-12-14", "close": "2026-12-16", "allotment": "2026-12-17", "listing": "2026-12-19"},
        "subscription": {"retail": 0.0, "nii": 0.0, "qib": 0.0, "total": 0.0},
        "profile": {"anchor": {"date": "2026-12-13", "published": False}},
        "allotment_live": False,
        "sources": {"price_band": make_source("InvestorGain", False, "2026-12-13T04:00:00Z")},
    }
    ipo.update(kw)
    return ipo


class TestNotificationAuditAndE2EDay(unittest.TestCase):
    def test_one_day_e2e_simulation_with_retry_flows_anchor_and_allotment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            sent_messages: list[dict[str, object]] = []
            fcm_down = False
            ts_box = ["2026-12-13T03:35:00Z"]  # 09:05:00 AM IST Sunday

            state: dict[str, object] = {
                "ipos": [
                    _live_ipo("incred_holdings", "InCred Holdings", status="allotment_pending"),
                    _live_ipo("alpha_corp", "Alpha Corp", status="upcoming"),
                ],
                "reg_health": {
                    "kfintech": {"name": "KFin Technologies", "ok": True, "error": None, "at": "2026-12-13T03:35:00Z"},
                    "skyline": {"name": "Skyline", "ok": True, "error": None, "at": "2026-12-13T03:35:00Z"},
                },
                "flows": {
                    "schema_version": 1,
                    "days": [{"date": "2026-12-11", "fii": {"net": -444.4}, "dii": {"net": 1272.3}}],
                    "sources": {"flows": make_source("5paisa FII/DII", False, "2026-12-11T12:48:00Z")},
                },
                "flows_status": {"ok": True, "skipped": "not due"},
                "announcements": [],
            }

            def fake_collect_ipos(**_kw):
                ts = ts_box[0]
                return (
                    {"schema_version": 2, "generated_at": ts, "data_mode": "live", "ipos": json.loads(json.dumps(state["ipos"]))},
                    {"ok": True, "last_success_at": ts, "warnings": [], "registrar_health": dict(state["reg_health"]), "count": len(state["ipos"])},
                )

            def fake_collect_flows(prev, _live):
                return json.loads(json.dumps(state["flows"])), dict(state["flows_status"])

            def fake_sender():
                def send(msg: dict[str, object]) -> None:
                    if fcm_down:
                        raise RuntimeError("FCM 503 unavailable")
                    sent_messages.append(msg)
                return send

            class SimulatedClock(datetime):
                """The pipeline's datetime.now() follows the simulated run time, not the real clock: run at
                2-4 PM IST on the day Alpha Corp closes (2026-12-16), this test sent a 'closes today' push."""

                @classmethod
                def now(cls, tz=None):
                    at = datetime.fromisoformat(ts_box[0].replace("Z", "+00:00"))
                    return at.astimezone(tz) if tz else at.replace(tzinfo=None)

            with mock.patch.object(rp, "datetime", SimulatedClock), \
                 mock.patch.object(rp, "collect_ipos", fake_collect_ipos), \
                 mock.patch.object(rp, "collect_flows", fake_collect_flows), \
                 mock.patch.object(rp, "active_announcements", side_effect=lambda *_: list(state["announcements"])), \
                 mock.patch.object(rp, "fcm_sender", fake_sender), \
                 mock.patch.object(rp, "utc_now_iso", side_effect=lambda *_: ts_box[0]):
                # Run 1: Sunday 09:05 IST baseline (no alerts yet)
                ok1, _ = rp.run_pipeline(out, use_live_network=True, quick=True)
                self.assertTrue(ok1)
                self.assertEqual(sent_messages, [])

                # Run 2: Sunday 11:20 IST -> new IPO + anchor list out, FCM temporarily fails!
                ts_box[0] = "2026-12-13T05:50:00Z"
                fcm_down = True
                state["ipos"] = [
                    _live_ipo("incred_holdings", "InCred Holdings", status="allotment_pending"),
                    _live_ipo(
                        "alpha_corp",
                        "Alpha Corp",
                        status="open",
                        profile={"anchor": {"date": "2026-12-13", "published": True, "amount_cr": 420.5, "price": 110.0, "investors": 18}},
                        sources={"profile": make_source("IPO detail page", False, ts_box[0])},
                    ),
                    _live_ipo("beta_sme", "Beta SME", status="upcoming", category="sme"),
                ]
                rp.run_pipeline(out, use_live_network=True, quick=True)
                audit2 = json.loads((out / "notification_audit.json").read_text(encoding="utf-8"))
                self.assertEqual(audit2["daily_runs"]["2026-12-13"]["failed_count"], 2)
                self.assertEqual(audit2["daily_runs"]["2026-12-13"]["sent_count"], 0)
                self.assertEqual(len(sent_messages), 0)

                # Run 3: Sunday 11:25 IST -> FCM recovers, retries succeed once!
                ts_box[0] = "2026-12-13T05:55:00Z"
                fcm_down = False
                rp.run_pipeline(out, use_live_network=True, quick=True)
                self.assertEqual(len(sent_messages), 2)
                audit3 = json.loads((out / "notification_audit.json").read_text(encoding="utf-8"))
                self.assertEqual(audit3["daily_runs"]["2026-12-13"]["sent_count"], 2)
                self.assertEqual(audit3["daily_runs"]["2026-12-13"]["failed_count"], 0)
                by_key = {e["key"]: e for e in audit3["events"]}
                self.assertEqual(by_key["anchor_list_alpha_corp"]["attempts"], 2)
                self.assertEqual(by_key["anchor_list_alpha_corp"]["delivery_status"], "sent")
                self.assertEqual(by_key["anchor_list_alpha_corp"]["pushed_ist"], "13 Dec 2026, 11:25:00 AM IST")
                self.assertEqual(by_key["anchor_list_alpha_corp"]["detected_ist"], "13 Dec 2026, 11:20:00 AM IST")
                self.assertIsNone(by_key["anchor_list_alpha_corp"]["last_error"])

                # Run 4: Monday 18:10 IST -> FII/DII Combined Net + InCred allotment out (+ wake push)
                ts_box[0] = "2026-12-14T12:40:00Z"
                state["ipos"][0] = _live_ipo(
                    "incred_holdings",
                    "InCred Holdings",
                    status="allotment_out",
                    allotment_live=True,
                    adapter_id="mufg_intime",
                    allotment_sources=["registrar_api_dropdown"],
                    sources={"allotment_live": make_source("MUFG Intime dropdown", True, ts_box[0])},
                )
                state["flows"] = {
                    "schema_version": 1,
                    "days": [
                        {"date": "2026-12-14", "fii": {"buy": 10000.0, "sell": 10400.0, "net": -400.0}, "dii": {"buy": 9500.0, "sell": 8300.0, "net": 1200.0}},
                        {"date": "2026-12-11", "fii": {"net": -444.4}, "dii": {"net": 1272.3}},
                    ],
                    "sources": {"flows": make_source("Trendlyne FII/DII data (unofficial)", False, ts_box[0])},
                }
                state["flows_status"] = {"ok": True, "latest": "2026-12-14", "last_success_at": ts_box[0]}
                state["announcements"] = [
                    {
                        "id": "sunday_maint",
                        "ipo_id": "",
                        "title": "Maintenance Window",
                        "body": "Registrar portal maintenance scheduled tonight.",
                        "until": "2026-12-20",
                        "at": ts_box[0],
                    }
                ]
                rp.run_pipeline(out, use_live_network=True, quick=True)
                # 2 earlier + 1 important_update + 1 flows + 1 allotment notification + 1 wake push = 6 messages
                self.assertEqual(len(sent_messages), 6)

                # Run 5: Duplicate steady-state re-run at 18:15 IST emits ZERO new pushes
                ts_box[0] = "2026-12-14T12:45:00Z"
                state["flows_status"] = {"ok": True, "skipped": "not due"}
                rp.run_pipeline(out, use_live_network=True, quick=True)
                self.assertEqual(len(sent_messages), 6)

                final_audit = json.loads((out / "notification_audit.json").read_text(encoding="utf-8"))
                self.assertEqual(validate_notification_audit(final_audit), [])
                final_by_key = {e["key"]: e for e in final_audit["events"]}
                self.assertIn("important_update_sunday_maint", final_by_key)
                self.assertEqual(final_by_key["important_update_sunday_maint"]["delivery_status"], "sent")
                self.assertTrue(final_by_key["allotment_live_incred_holdings"]["wake_sent"])
                self.assertEqual(final_by_key["allotment_live_incred_holdings"]["source_info"]["allotment_sources"], ["registrar_api_dropdown"])
                self.assertEqual(final_by_key["market_flows_2026-12-14"]["source_info"]["combined_net"], 800.0)
                self.assertEqual(final_audit["daily_runs"]["2026-12-13"]["runs"], 3)
                self.assertEqual(final_audit["daily_runs"]["2026-12-14"]["runs"], 2)

                # Query both Sunday (2026-12-13) and Monday (2026-12-14) through notification_report
                sun_report = nr.build_date_report(final_audit, target_date="2026-12-13")
                sun_text = nr.format_date_report(sun_report)
                self.assertIn("Alpha Corp", sun_text)
                self.assertIn("Beta SME", sun_text)
                self.assertIn("13 Dec 2026, 11:25:00 AM IST", sun_text)

                mon_report = nr.build_date_report(final_audit, target_date="2026-12-14")
                mon_text = nr.format_date_report(mon_report)
                self.assertIn("combined_net=800.0", mon_text)
                self.assertIn("registrar_api_dropdown", mon_text)
                self.assertIn("wake=yes", mon_text)
                self.assertIn("[Important]", mon_text)

    def test_dry_run_wake_error_waiting_flows_and_pan_guard(self) -> None:
        # 1. Dry-run (use_live_network=False / sender=None) records dry_run and sent_count == 0
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            state_ipos = [_live_ipo("incred_holdings", "InCred Holdings", status="allotment_pending")]

            def fake_collect_ipos(**_kw):
                return (
                    {"schema_version": 2, "generated_at": "2026-12-13T05:00:00Z", "data_mode": "live", "ipos": list(state_ipos)},
                    {"ok": True, "last_success_at": "2026-12-13T05:00:00Z", "warnings": [], "registrar_health": {}, "count": len(state_ipos)},
                )

            with mock.patch.object(rp, "collect_ipos", fake_collect_ipos), \
                 mock.patch.object(rp, "collect_flows", return_value=({"schema_version": 1, "days": []}, {"ok": True, "skipped": "waiting for buy/sell"})), \
                 mock.patch.object(rp, "active_announcements", return_value=[]), \
                 mock.patch.object(rp, "utc_now_iso", return_value="2026-12-13T05:00:00Z"):
                rp.run_pipeline(out, use_live_network=False, quick=True)
                state_ipos.append(_live_ipo("beta_sme", "Beta SME", status="upcoming", category="sme"))
                rp.run_pipeline(out, use_live_network=False, quick=True)

            dry_audit = json.loads((out / "notification_audit.json").read_text(encoding="utf-8"))
            self.assertEqual(dry_audit["daily_runs"]["2026-12-13"]["sent_count"], 0)
            self.assertEqual(dry_audit["daily_runs"]["2026-12-13"]["flows_checks"]["skipped"], 2)
            self.assertEqual(dry_audit["daily_runs"]["2026-12-13"]["flows_checks"]["ok"], 0)
            by_key = {e["key"]: e for e in dry_audit["events"]}
            self.assertEqual(by_key["new_ipo_beta_sme"]["delivery_status"], "dry_run")

            # 4. contains_pan refuses writing a PAN-like string into notification_audit.json
            bad_audit = json.loads(json.dumps(dry_audit))
            bad_audit["events"][0]["body"] = "Applicant ABCPK1234F check"
            ok_write, write_errs = write_json_failsafe(out / "bad_audit.json", bad_audit, validate_notification_audit)
            self.assertFalse(ok_write)
            self.assertTrue(any("pan" in err.lower() for err in write_errs))

        # 2. Main allotment push succeeds while wake push fails -> wake_sent=False and last_error preserved
        wake_event = {
            "type": "allotment_live",
            "ipo_id": "incred_holdings",
            "topics": ["allotment_mainboard"],
            "title": "Allotment Out",
            "body": "Tap to check allotment.",
        }
        calls = 0

        def send_main_ok_wake_fails(_msg: dict[str, object]) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("FCM wake 503")

        details: dict[str, dict[str, object]] = {}
        log: dict[str, str] = {}
        push_events([wake_event], send_main_ok_wake_fails, log, "2026-12-13T15:00:00Z", include_wake=True, delivery_details=details)
        audit = record_audit_run({}, "2026-12-13T15:00:00Z", [wake_event], details, log)
        ev = audit["events"][0]
        self.assertEqual(ev["delivery_status"], "sent")
        self.assertFalse(ev["wake_sent"])
        self.assertEqual(ev["last_error"], "FCM wake 503")

    def test_audit_retention_caps_and_push_log_fallback(self) -> None:
        audit: dict[str, object] = {}
        for day_idx in range(35):
            day = f"2026-11-{day_idx + 1:02d}" if day_idx < 30 else f"2026-12-{day_idx - 29:02d}"
            ts = f"{day}T10:00:00Z"
            audit = record_audit_run(audit, ts, [], {}, {})
        self.assertEqual(len(audit["daily_runs"]), MAX_AUDIT_DAYS)

        many_events = [{"type": "new_ipo", "ipo_id": f"ipo_{i}", "title": f"IPO {i}", "body": "b"} for i in range(MAX_AUDIT_EVENTS + 25)]
        details = {f"new_ipo_ipo_{i}": {"status": "dry_run", "wake_sent": False, "error": None, "event": many_events[i]} for i in range(len(many_events))}
        capped = record_audit_run({}, "2026-12-13T10:00:00Z", many_events, details, {})
        self.assertEqual(len(capped["events"]), MAX_AUDIT_EVENTS)

        # Legacy push_log fallback resolves UTC -> IST date cleanly (15:09Z + 5:30 = 20:39 IST same day)
        report = nr.build_date_report({}, target_date="2026-12-11", push_log={"allotment_live_mehta_hitech": "2026-12-11T15:09:36Z"})
        self.assertEqual(report["event_count"], 1)
        self.assertEqual(report["events"][0]["pushed_ist"], "11 Dec 2026, 08:39:36 PM IST")


if __name__ == "__main__":
    unittest.main()
