"""Logo mirror, Claude summary writer and FCM push detection (no network, no API key)."""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from datetime import date
from pathlib import Path

from collectors.ai_writer import ai_facts, facts_hash, violations, write_ai_summaries
from collectors.logo_mirror import MAX_LOGO_BYTES, image_ext, mirror_logos
from collectors.ipo_profile import parse_anchor
from collectors.market_flows import parse_flows
from collectors.ipo_collector import keep_allotment_out
from collectors.push_notifier import (
    ALL_ALLOTMENTS_TOPIC,
    FLOWS_TOPIC,
    IMPORTANT_TOPIC,
    NEW_IPO_TOPIC,
    announcement_events,
    build_message,
    build_wake_message,
    detect_events,
    flows_event,
    push_events,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

FIXTURES = Path(__file__).parent / "fixtures"


def _ipo(**kw):
    base = {
        "id": "encube", "name": "Encube Ethicals", "category": "mainboard", "status": "open",
        "price_min": 625, "price_max": 657, "lot_size": 22, "data_origin": "live",
        "profile": {"about": "Topical generics maker.", "logo_url": "https://cdn/x.png", "sector": "Pharma"},
    }
    base.update(kw)
    return base


def _summary(text="Neutral fact."):
    block = {"bottom_line": text, "summary": text, "business": text, "strengths": [text], "risks": [text], "beginner_note": text}
    return {"en": block, "hi": block, "gu": block}


class TestLogoMirror(unittest.TestCase):
    def test_downloads_once_validates_and_prunes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            (out / "logos").mkdir()
            (out / "logos" / "gone_ipo.png").write_bytes(PNG)
            calls = []
            fetch = lambda url: (calls.append(url), (PNG, "image/png", None))[1]  # noqa: E731
            ipos = [_ipo(), _ipo(id="bad", profile={"logo_url": "https://cdn/bad"})]
            warnings = mirror_logos(ipos, out, fetch=lambda u: (PNG, "image/png", None) if "x.png" in u else (b"<html>", "text/html", None))
            self.assertEqual(ipos[0]["logo"], "logos/encube.png")
            self.assertNotIn("logo", ipos[1])
            self.assertTrue(any("not an image" in w for w in warnings))
            self.assertFalse((out / "logos" / "gone_ipo.png").exists())
            again = [_ipo()]
            mirror_logos(again, out, fetch=fetch)
            self.assertEqual(calls, [])  # already mirrored: no second download
            self.assertEqual(again[0]["logo"], "logos/encube.png")

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow not installed")
    def test_big_logo_is_shrunk_not_skipped(self) -> None:
        import io
        import os

        from PIL import Image

        # Noise does not compress: a real 2000 x 600 PNG of about 3.6 MB (Sillverton's logo is 1.1 MB).
        buf = io.BytesIO()
        Image.frombytes("RGB", (2000, 600), os.urandom(2000 * 600 * 3)).save(buf, "PNG")
        big = buf.getvalue()
        self.assertGreater(len(big), MAX_LOGO_BYTES)
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            ipos = [_ipo()]
            warnings = mirror_logos(ipos, out, fetch=lambda u: (big, "image/png", None))
            self.assertEqual(warnings, [])
            self.assertEqual(ipos[0]["logo"], "logos/encube.png")
            saved = (out / "logos" / "encube.png").read_bytes()
            self.assertLessEqual(len(saved), MAX_LOGO_BYTES)
            with Image.open(io.BytesIO(saved)) as img:
                self.assertEqual(img.size, (512, 154))  # same shape, 512 px wide

    def test_big_download_that_is_not_an_image_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            ipos = [_ipo()]
            warnings = mirror_logos(ipos, Path(d), fetch=lambda u: (b"<html>" * 100_000, "text/html", None))
            self.assertNotIn("logo", ipos[0])
            self.assertTrue(any("too large" in w for w in warnings))

    def test_image_sniffing(self) -> None:
        self.assertEqual(image_ext(PNG), "png")
        self.assertEqual(image_ext(b"\xff\xd8\xff\xe0rest"), "jpg")
        self.assertIsNone(image_ext(b"<!doctype html>"))


class TestAiWriter(unittest.TestCase):
    def test_writes_once_then_reuses_while_facts_unchanged(self) -> None:
        calls = []
        caller = lambda facts: (calls.append(facts), _summary())[1]  # noqa: E731
        first = [_ipo(gmp_inr=200)]
        write_ai_summaries(first, {}, "t1", caller=caller)
        self.assertEqual(first[0]["ai"]["en"]["summary"], "Neutral fact.")
        self.assertNotIn("gmp_inr", calls[0])  # live numbers are not AI input
        self.assertFalse(first[0]["sources"]["ai"]["official"])
        second = [_ipo(gmp_inr=250)]  # GMP moved, company facts did not
        write_ai_summaries(second, {"encube": first[0]}, "t2", caller=caller)
        self.assertEqual(len(calls), 1)
        self.assertEqual(second[0]["ai"]["generated_at"], "t1")

    def test_advice_wording_is_never_published(self) -> None:
        ipos = [_ipo()]
        warnings = write_ai_summaries(ipos, {}, "t", caller=lambda f: _summary("You should apply now."))
        self.assertNotIn("ai", ipos[0])
        self.assertTrue(any("advice wording" in w for w in warnings))
        self.assertTrue(violations(_summary("ગેરંટી નફો")))

    def test_skips_samples_ungrounded_and_failures(self) -> None:
        ipos = [_ipo(data_origin="sample"), _ipo(id="thin", profile={}), _ipo(id="boom")]
        def caller(facts):
            raise TimeoutError("slow")
        warnings = write_ai_summaries(ipos, {}, "t", caller=caller)
        self.assertTrue(all("ai" not in i for i in ipos))
        self.assertEqual(len(warnings), 1)

    def test_no_key_means_no_calls_but_keeps_previous(self) -> None:
        prev = {"encube": {"ai": {"facts_hash": "old", "en": {}}}}
        ipos = [_ipo()]
        write_ai_summaries(ipos, prev, "t", caller=None)
        self.assertEqual(ipos[0]["ai"]["facts_hash"], "old")
        self.assertEqual(facts_hash(ai_facts(ipos[0])), facts_hash(ai_facts(_ipo())))


class TestPush(unittest.TestCase):
    def test_allotment_flip_notifies_once(self) -> None:
        prev = {"ipos": [_ipo(status="allotment_pending", allotment_live=False)]}
        cur = {"ipos": [_ipo(status="allotment_out", allotment_live=True), _ipo(id="new", status="allotment_out", allotment_live=True)]}
        events = detect_events(prev, cur)
        self.assertEqual([e["type"] for e in events], ["allotment_live"])
        self.assertEqual(events[0]["topics"], [ALL_ALLOTMENTS_TOPIC])
        self.assertEqual(detect_events(cur, cur), [])  # unchanged republish: silent
        msg = build_message(events[0])
        self.assertEqual(msg["topic"], "allotment_all")  # switching "Allotment out" off must silence it
        self.assertEqual(msg["data"], {"type": "allotment_live", "ipo_id": "encube"})
        self.assertEqual(msg["android"]["priority"], "high")
        self.assertEqual(msg["android"]["notification"]["channel_id"], "allotment_out")

    def test_opening_listing_and_samples_are_silent(self) -> None:
        prev = {"ipos": [_ipo(status="upcoming"), _ipo(id="l", status="allotment_out"), _ipo(id="s", status="upcoming", data_origin="sample")]}
        cur = {"ipos": [_ipo(status="open"), _ipo(id="l", status="listed", listing_price=700), _ipo(id="s", status="open", data_origin="sample")]}
        self.assertEqual([e["type"] for e in detect_events(prev, cur)], [])

    def test_new_ipo_once_and_not_on_first_run(self) -> None:
        prev = {"ipos": [_ipo()]}
        cur = {"ipos": [_ipo(), _ipo(id="veritas", name="Veritas Finance", status="upcoming", price_max=90,
                                     dates={"open": "2026-12-09"}),
                        _ipo(id="old_listed", status="listed", listing_price=50)]}
        events = detect_events(prev, cur)
        self.assertEqual([(e["type"], e["topics"]) for e in events], [("new_ipo", [NEW_IPO_TOPIC])])
        self.assertEqual((events[0]["title"], events[0]["body"]), ("New IPO: Veritas Finance", "Mainboard · Price ₹90 · opens 09 Dec"))
        self.assertEqual(detect_events({}, cur), [])  # first run: no flood
        self.assertEqual(detect_events(cur, cur), [])
        self.assertEqual(build_message(events[0])["android"]["notification"]["channel_id"], "new_ipo")

    def test_anchor_list_notifies_once_when_published(self) -> None:
        anchor = parse_anchor((FIXTURES / "ipo_detail_anchor_published.html").read_text(encoding="utf-8"))
        pending = parse_anchor((FIXTURES / "ipo_detail_anchor_pending.html").read_text(encoding="utf-8"))
        self.assertEqual(pending, {"date": "2026-12-08"})
        self.assertEqual((anchor["shares"], anchor["price"], anchor["amount_cr"], anchor["investors"]), (12885843, 657.0, 846.6, 86))
        prev = {"ipos": [_ipo(status="upcoming", profile={"anchor": pending})]}
        cur = {"ipos": [_ipo(status="upcoming", profile={"anchor": anchor})]}
        [event] = detect_events(prev, cur)
        self.assertEqual((event["type"], event["topics"], event["body"]),
                         ("anchor_list", ["anchor_list"], "₹846.60 Cr at ₹657 a share · 86 investors"))
        self.assertEqual(build_message(event)["android"]["notification"]["channel_id"], "anchor_list")
        self.assertEqual(detect_events(cur, cur), [])
        self.assertEqual(detect_events({"ipos": [_ipo(status="upcoming")]}, cur), [])  # page read for the first time
        from collectors.alerts_builder import build_alerts_payload, validate_alerts_payload
        from collectors.push_notifier import event_key
        bell = build_alerts_payload(cur["ipos"], push_log={event_key(event): "2026-12-07T12:46:00Z"})
        self.assertEqual([a["type"] for a in bell["alerts"]], ["anchor_list"])
        self.assertEqual(validate_alerts_payload(bell), [])

    def test_anchor_file_link_notifies_before_the_names_are_known(self) -> None:
        from collectors.ipo_profile import anchor_file_url
        url = "https://nsearchives.nseindia.com/content/ipo/ANCHOR_MEHTAHITEC.zip"
        self.assertEqual(anchor_file_url(f'<a href="{url}">Anchor</a>'), url)
        bse = "https://www.bseindia.com/downloads/UploadDocs/Notices/Attach/Anchor_Allocation_MAFL$46622e76-9b51-427f-9cf1-5c641de76746.pdf"
        self.assertEqual(anchor_file_url(f'<a href="{bse}">Anchor</a>'), bse)
        self.assertIsNone(anchor_file_url('<a href="https://evil.example/ANCHOR_X.zip">'))
        wait, out = {"anchor": {"date": "2026-12-07"}}, {"anchor": {"date": "2026-12-07", "published": True, "amount_cr": 5.0, "price": 10.0}}
        before, linked = _ipo(status="upcoming", profile=wait), _ipo(status="upcoming", profile=wait, anchor_file=url)
        [event] = detect_events({"ipos": [before]}, {"ipos": [linked]})
        self.assertEqual(event["body"], "The official list is on this IPO's page")
        named = _ipo(status="open", profile=out, anchor_file=url)
        self.assertEqual(detect_events({"ipos": [linked]}, {"ipos": [named]}), [])  # names later: no second alert

    def test_flows_pushed_once_per_new_day(self) -> None:
        days = parse_flows((FIXTURES / "fii_dii_groww.html").read_text(encoding="utf-8"))
        prev, cur = {"days": days[1:]}, {"days": days}
        [event] = flows_event(prev, cur)
        self.assertEqual(event["title"], "FII / DII today (04 Dec)")
        self.assertEqual(event["body"], "🌍 FII sold ₹456 Cr · 🇮🇳 DII bought ₹743 Cr · Net +₹287 Cr")
        self.assertEqual(build_message(event)["topic"], FLOWS_TOPIC)
        self.assertEqual(flows_event(cur, cur), [])
        self.assertEqual(flows_event(None, cur), [])  # first run

    def test_announcement_pushed_once(self) -> None:
        note = {"id": "matangi_status", "title": "Matangi Rubber: wrong status on registrar site", "body": "Some applicants see 'Not applied'. Check again later."}
        [event] = announcement_events({"alerts": []}, [note])
        self.assertEqual((event["topics"], event["title"]), ([IMPORTANT_TOPIC], note["title"]))
        self.assertEqual(announcement_events({"alerts": [{"id": "important_matangi_status"}]}, [note]), [])

    def test_sender_errors_are_reported_not_raised(self) -> None:
        events = detect_events({"ipos": [_ipo(allotment_live=False)]}, {"ipos": [_ipo(allotment_live=True)]})
        def sender(message):
            raise RuntimeError("FCM 401")
        log = {}
        report = push_events(events, sender, log, "t")
        self.assertEqual((report["sent"], len(report["errors"]), log), (0, 1, {}))
        self.assertEqual(push_events(events, None, log, "t"), {"configured": False, "events": 1, "sent": 0, "errors": []})

    def test_failed_push_is_sent_by_the_next_run_once(self) -> None:
        events = detect_events({"ipos": [_ipo(id="a")]}, {"ipos": [_ipo(id="a"), _ipo(status="upcoming")]})
        def down(message):
            raise RuntimeError("FCM 503")
        log, out = {}, []
        failed = push_events(events, down, log, "2026-12-07T05:00:00Z")["retry"]
        report = push_events(failed + failed, out.append, log, "2026-12-07T05:05:00Z")
        self.assertEqual((len(out), report["sent"], "retry" in report), (1, 1, False))
        self.assertEqual(push_events(failed, out.append, {}, "2026-12-08T05:00:00Z")["sent"], 0)  # too late

    def test_flapping_source_pushes_once(self) -> None:
        """Matangi, 2026-12-07: Bigshare answered every few runs, so 'allotment out' was pushed again and again."""
        out, log = [], {}
        for _ in range(3):
            events = detect_events({"ipos": [_ipo(allotment_live=False)]}, {"ipos": [_ipo(allotment_live=True)]})
            push_events(events, out.append, log, "t")
        self.assertEqual(len(out), 1)
        self.assertEqual(log, {"allotment_live_encube": "t"})

    def test_wake_message_is_data_only_and_opt_in(self) -> None:
        events = detect_events({"ipos": [_ipo(allotment_live=False)]}, {"ipos": [_ipo(allotment_live=True)]})
        wake = build_wake_message(events[0])
        self.assertNotIn("notification", wake)
        self.assertEqual(wake["data"], {"type": "allotment_check", "ipo_id": "encube"})
        self.assertEqual(wake["android"]["priority"], "high")
        out, log = [], {}
        push_events(events, out.append, log, "t", include_wake=True)
        self.assertEqual(len(out), 2)
        self.assertIn("notification", out[0])
        self.assertNotIn("notification", out[1])

    def test_allotment_stays_out_when_registrar_stops_answering(self) -> None:
        prev = {"encube": _ipo(status="allotment_out", allotment_live=True, detected_at="t", allotment_sources=["x"])}
        now = _ipo(status="allotment_pending", allotment_live=False, dates={"allotment": "2026-12-04"})
        keep_allotment_out([now], prev, date(2026, 12, 7))
        self.assertEqual((now["status"], now["allotment_live"], now["detected_at"]), ("allotment_out", True, "t"))
        moved = _ipo(status="allotment_pending", allotment_live=False, dates={"allotment": "2026-12-09"})
        keep_allotment_out([moved], prev, date(2026, 12, 7))
        self.assertFalse(moved["allotment_live"])


if __name__ == "__main__":
    unittest.main()
