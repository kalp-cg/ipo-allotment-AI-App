"""Architecture, clock determinism, facade mock seam, and retry/circuit-breaker contract tests."""

from __future__ import annotations

import io
import json
import os
import unittest
import urllib.error
from datetime import datetime, timezone
from unittest import mock

from collectors import ai_guardrails, ai_writer, alerts_builder, base, ipo_collector, ipo_history, market_flows, news_collector
from collectors.ai_prompts import GROQ_EXCERPT_CHARS
from collectors.ai_providers import GROQ_FALLBACK_EXCERPT_CHARS, free_caller, groq_caller, sample_excerpt_blocks
from collectors.base import FetchResult
from collectors.ipo_registrar_sync import _sync_live_registrar_dropdowns


class TestClockDeterminism(unittest.TestCase):
    def test_utc_now_iso_respects_injected_clock(self) -> None:
        fixed = datetime(2026, 12, 8, 12, 34, 56, tzinfo=timezone.utc)
        self.assertEqual(base.utc_now_iso(fixed), "2026-12-08T12:34:56Z")
        naive = datetime(2026, 12, 8, 12, 34, 56)
        self.assertEqual(base.utc_now_iso(naive), "2026-12-08T12:34:56Z")

    def test_collectors_stamp_generated_at_from_now_utc(self) -> None:
        fixed = datetime(2026, 12, 8, 13, 0, 0, tzinfo=timezone.utc)
        expected = "2026-12-08T13:00:00Z"

        ipos_payload, _ = ipo_collector.collect_ipos(use_live_network=False, now_utc=fixed)
        self.assertEqual(ipos_payload["generated_at"], expected)

        alerts_payload = alerts_builder.build_alerts_payload([], now_utc=fixed)
        self.assertEqual(alerts_payload["generated_at"], expected)

        flows_payload, _ = market_flows.collect_flows(None, use_live_network=False, now_utc=fixed)
        self.assertEqual(flows_payload["generated_at"], expected)

        hist_payload, _ = ipo_history.collect_history(None, use_live_network=False, now_utc=fixed)
        self.assertEqual(hist_payload["generated_at"], expected)

        news_payload, _ = news_collector.collect_news([], use_live_network=False, now_utc=fixed)
        self.assertEqual(news_payload["generated_at"], expected)


class TestCollectorFacadeAndSyncContracts(unittest.TestCase):
    def test_facade_forwards_polite_fetch_monkeypatch(self) -> None:
        seen_urls: list[str] = []

        def fake_fetch(url: str, **_kwargs: object) -> FetchResult:
            seen_urls.append(url)
            if "ipoji.com" in url:
                return FetchResult(ok=True, text='<s data-ipo-slug="alpha-ltd-ipo" data-ipo-status="Allotment Out">')
            return FetchResult(ok=False, error="offline")

        ipo = {
            "id": "alpha_ltd",
            "name": "Alpha Ltd",
            "status": "allotment_pending",
            "dates": {"allotment": "2026-12-08"},
            "sources": {},
        }
        now = datetime(2026, 12, 8, 14, 0, tzinfo=timezone.utc)
        with mock.patch.object(ipo_collector, "polite_fetch", fake_fetch):
            ipo_collector._check_allotment_badges([ipo], mock.Mock(), mock.Mock(), "2026-12-08T14:00:00Z", {}, now_utc=now)
        self.assertTrue(ipo["allotment_live"])
        self.assertEqual(seen_urls, ["https://www.ipoji.com/ipo/alpha-ltd-ipo"])

    def test_sync_registrar_dropdowns_reports_kfintech_parse_failure_cleanly(self) -> None:
        ipos = [{"id": "alpha_ltd", "name": "Alpha Ltd", "status": "allotment_pending", "adapter_id": "bigshare", "dates": {"allotment": "2026-12-08"}}]
        health: dict[str, dict[str, object]] = {}
        errors: list[str] = []

        def fake_get(url: str, _headers=None, _data=None) -> str:
            if "bigshareonline" in url:
                return '<select id="ddlCompany"><option value="99">Alpha Ltd</option></select>'
            if "mufg.com" in url:
                return json.dumps({"d": ""})
            if "skylinerta" in url:
                return '<select id="company"></select>'
            if "asset-manifest.json" in url:
                return json.dumps({"files": {"main.js": "main.js"}})
            return "console.log('no clientId payload')"

        now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        _sync_live_registrar_dropdowns(ipos, "2026-12-08T12:00:00Z", health, errors, now_utc=now, fetch_fn=fake_get)
        self.assertEqual(ipos[0]["registrar_company_id"], "99")
        self.assertTrue(ipo_collector.keep_allotment_out is not None)
        self.assertTrue(health["bigshare"]["ok"])
        self.assertFalse(health["kfintech"]["ok"])
        self.assertIn("clientId list not found", str(health["kfintech"]["error"]))

    def test_kfintech_html_script_fallback_and_corporate_token_matching(self) -> None:
        from datetime import datetime, timezone
        from collectors.ipo_registrar_sync import _sync_live_registrar_dropdowns

        ipos = [
            {"id": "mehta_hitech", "name": "Mehta Hitech", "status": "allotment_pending", "adapter_id": "kfintech", "dates": {"allotment": "2026-12-11"}},
            {"id": "gujarat_victory_forging", "name": "Gujarat Victory Forging", "status": "allotment_pending", "adapter_id": "kfintech", "dates": {"allotment": "2026-12-11"}},
            {"id": "aditya_birla", "name": "Aditya Birla", "status": "allotment_pending", "adapter_id": "kfintech", "dates": {"allotment": "2026-12-11"}},
        ]
        health: dict[str, dict[str, object]] = {}
        errors: list[str] = []

        def fake_get(url: str, headers=None, _data=None) -> str:
            if "asset-manifest.json" in url:
                self.assertEqual((headers or {}).get("Accept"), "*/*")
                return '<html><script defer="defer" src="./static/js/main.e2346476.js"></script></html>'
            if "static/js/main.e2346476.js" in url:
                rows = [
                    {"clientId": "89811721760", "name": "MEHTA HITECH INDUSTRIES LIMITED"},
                    {"clientId": "98290530980", "name": "GUJARAT VICTORY FORGINGS LIMITED"},
                    {"clientId": "111", "name": "ADITYA CREATIVE ORNAMENTS LIMITED"},
                ]
                return f"const rf=JSON.parse('{json.dumps(rows)}')"
            raise RuntimeError("offline")

        now = datetime(2026, 12, 11, 15, 6, tzinfo=timezone.utc)
        _sync_live_registrar_dropdowns(ipos, "2026-12-11T15:06:00Z", health, errors, now_utc=now, fetch_fn=fake_get, only={"kfintech"})
        self.assertTrue(health["kfintech"]["ok"])
        self.assertEqual((ipos[0]["status"], ipos[0]["registrar_company_id"]), ("allotment_out", "89811721760"))
        self.assertEqual((ipos[1]["status"], ipos[1]["registrar_company_id"]), ("allotment_out", "98290530980"))
        self.assertEqual(ipos[2]["status"], "allotment_pending")  # Aditya Birla must not match Aditya Creative

    def test_single_token_long_name_binds_without_false_positive(self) -> None:
        ipos = [
            {"id": "wakefit", "name": "Wakefit", "status": "allotment_pending", "adapter_id": "kfintech", "dates": {"allotment": "2026-12-11"}},
            {"id": "sagility", "name": "Sagility India", "status": "allotment_pending", "adapter_id": "kfintech", "dates": {"allotment": "2026-12-11"}},
            {"id": "zenith", "name": "Zenith", "status": "allotment_pending", "adapter_id": "kfintech", "dates": {"allotment": "2026-12-11"}},
        ]
        health: dict[str, dict[str, object]] = {}
        errors: list[str] = []

        def fake_get(url: str, _headers=None, _data=None) -> str:
            if url.endswith("asset-manifest.json"):
                return json.dumps({"files": {"main.js": "main.js"}})
            if url.endswith("main.js"):
                rows = [
                    {"clientId": "111", "name": "WAKEFIT INNOVATIONS LIMITED"},
                    {"clientId": "222", "name": "SAGILITYX CORP"},
                    {"clientId": "333", "name": "SAGILITY HEALTHCARE LIMITED"},
                    {"clientId": "444", "name": "ZENITH CAPITAL SERVICES"},
                ]
                return f"JSON.parse('{json.dumps(rows)}')"
            raise RuntimeError("offline")

        now = datetime(2026, 12, 11, 15, 6, tzinfo=timezone.utc)
        _sync_live_registrar_dropdowns(ipos, "2026-12-11T15:06:00Z", health, errors, now_utc=now, fetch_fn=fake_get, only={"kfintech"})
        self.assertTrue(health["kfintech"]["ok"])
        self.assertEqual((ipos[0]["status"], ipos[0]["registrar_company_id"]), ("allotment_out", "111"))
        self.assertEqual((ipos[1]["status"], ipos[1]["registrar_company_id"]), ("allotment_out", "333"))
        self.assertEqual(ipos[2]["status"], "allotment_pending")  # 6-char single token must not match Zenith Capital


class TestAiProviderReliabilityAndGuardrails(unittest.TestCase):
    def test_groq_retries_transient_429_then_succeeds(self) -> None:
        calls = 0
        sleeps: list[float] = []

        def fake_post(url: str, _body, _headers, timeout: float = 90) -> dict[str, object]:
            nonlocal calls
            if url.endswith("/models"):
                return {"data": [{"id": "llama-3.3-70b-versatile"}]}
            calls += 1
            if calls < 3:
                raise urllib.error.HTTPError(url, 429, "rate limit", None, io.BytesIO(b""))
            content = json.dumps({"en": {"summary": "ok"}, "hi": {"summary": "ok"}, "gu": {"summary": "ok"}})
            return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}

        with mock.patch.dict("os.environ", {"GROQ_API_KEY": "k"}), mock.patch.object(ai_writer, "_post_json", fake_post):
            caller = ai_writer.groq_caller(sleep_fn=sleeps.append)
            self.assertIsNotNone(caller)
            out = caller({"name": "Alpha"})
        self.assertEqual(calls, 3)
        self.assertEqual(sleeps, [2.0, 5.0])
        self.assertEqual(out["en"]["summary"], "ok")

    def test_free_caller_circuit_breaker_skips_after_threshold(self) -> None:
        primary_calls = 0

        def broken_primary(_facts):
            nonlocal primary_calls
            primary_calls += 1
            raise RuntimeError("503 down")

        def healthy_backup(_facts):
            return {"en": {}, "hi": {}, "gu": {}, "_model": "backup"}

        caller = free_caller(
            gemini_factory=lambda: broken_primary,
            groq_factory=lambda: healthy_backup,
            claude_factory=lambda: None,
            trip_threshold=2,
        )
        assert caller is not None
        for _ in range(4):
            res = caller({"name": "Alpha"})
            self.assertEqual(res["_model"], "backup")
        self.assertEqual(primary_calls, 2)

    def test_banned_regex_blocks_subscribe_to_this(self) -> None:
        res = {"en": {"summary": "Investors can subscribe to this issue cleanly."}, "hi": {}, "gu": {}}
        self.assertTrue(ai_writer.violations(res))

    def test_sample_excerpt_blocks_preserves_back_chapter_market_share_within_limit(self) -> None:
        p27 = "[page 27]\n" + ("Amounts are rounded to two decimals. " * 250)
        p28 = "[page 28]\n" + ("Currency figures are in million unless stated otherwise. " * 200)
        p140 = "[page 140]\nOUR BUSINESS\nMehta Hitech delivered 6,500 CNC machines across 29 countries."
        p182 = "[page 182]\nINDUSTRY OVERVIEW\nThe company holds 14.5% market share in industrial laser cutting in FY26."
        full = "\n\n".join([p27, p28, p140, p182])
        sampled = sample_excerpt_blocks(full, limit=3000)
        self.assertLessEqual(len(sampled), 3000)
        self.assertIn("[page 140]", sampled)
        self.assertIn("[page 182]", sampled)
        self.assertIn("14.5% market share", sampled)

        study_block = {
            "product": "Industrial CNC routers and laser cutting systems.",
            "demand": "Delivered 6,500 CNC machines across 29 countries (p. 140).",
            "market_share": "Holds 14.5% market share in industrial laser cutting in FY26 (p. 182).",
            "future_growth": "Expanding into 29 countries (p. 140).",
            "promoters": "Promoter background not verified in excerpt.",
        }
        ai_payload = {
            "en": {"summary": "CNC maker", "study": study_block},
            "hi": {"summary": "CNC", "study": dict(study_block)},
            "gu": {"summary": "CNC", "study": dict(study_block)},
        }
        cleaned = ai_guardrails.clean_study(ai_payload, {"prospectus_excerpt": sampled})
        self.assertIn("market_share", cleaned["en"]["study"])
        self.assertIn("14.5%", cleaned["en"]["study"]["market_share"])
        self.assertIn("demand", cleaned["en"]["study"])

    def test_sample_excerpt_blocks_newline_table_and_markerless_fallback(self) -> None:
        table = "CAPACITY\nFY24\n1,950.30\nFY25\n3,291.45"
        trimmed = sample_excerpt_blocks(table, limit=30)
        self.assertEqual(trimmed, "CAPACITY\nFY24\n1,950.30\nFY25")
        self.assertNotIn("3,29", trimmed)

        spaced_and_table = "Capacity table\nFY24\n82.5%\nFY25\n86.4%"
        trimmed2 = sample_excerpt_blocks(spaced_and_table, limit=32)
        self.assertIn("82.5%", trimmed2)
        self.assertNotIn("86.4", trimmed2)

    def test_groq_caller_samples_oversized_prospectus_excerpt(self) -> None:
        captured: list[dict] = []

        def fake_post(url: str, body: dict | None, headers: dict, timeout: float = 90):
            if url.endswith("/models"):
                return {"data": [{"id": "openai/gpt-oss-120b"}]}
            captured.append(body or {})
            payload = {
                lang: {
                    "bottom_line": "Wait and watch.",
                    "summary": "Summary",
                    "business": "Business",
                    "strengths": ["s"],
                    "risks": ["r"],
                    "beginner_note": "note",
                    "hidden_points": ["h"],
                    "moat": ["m"],
                    "long_term_positives": ["p"],
                    "long_term_concerns": ["c"],
                    "study": {
                        "product": "CNC",
                        "demand": "Growing",
                        "market_share": "14.5% (p. 182)",
                        "future_growth": "Exports",
                        "promoters": "Promoters",
                    },
                }
                for lang in ("en", "hi", "gu")
            }
            return {"choices": [{"message": {"content": json.dumps(payload)}}]}

        p27 = "[page 27]\n" + ("Amounts are rounded to two decimals. " * 450)
        p182 = "[page 182]\nOUR BUSINESS\nHolds 14.5% market share in FY26."
        big_excerpt = f"{p27}\n\n{p182}"
        self.assertGreater(len(big_excerpt), GROQ_EXCERPT_CHARS)

        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}):
            caller = groq_caller(post_json_fn=fake_post)
            assert caller is not None
            caller({"name": "Mehta Hitech", "prospectus_excerpt": big_excerpt})

        sent_user = json.loads(captured[0]["messages"][1]["content"])
        sent_excerpt = sent_user["prospectus_excerpt"]
        self.assertLessEqual(len(sent_excerpt), GROQ_EXCERPT_CHARS)
        self.assertIn("[page 182]", sent_excerpt)
        self.assertIn("14.5% market share", sent_excerpt)

    def test_groq_caller_steps_down_excerpt_on_413_and_400(self) -> None:
        sent_bodies: list[dict] = []
        calls = 0

        def flaky_post(url: str, body: dict | None, headers: dict, timeout: float = 90):
            nonlocal calls
            if url.endswith("/models"):
                return {"data": [{"id": "openai/gpt-oss-120b"}]}
            calls += 1
            sent_bodies.append(dict(body or {}))
            if calls == 1:
                raise urllib.error.HTTPError(url, 413, "payload too large", headers, io.BytesIO(b""))
            if calls == 2:
                raise urllib.error.HTTPError(url, 400, "unsupported param", headers, io.BytesIO(b""))
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                "en": {"summary": "ok"}, "hi": {"summary": "ok"}, "gu": {"summary": "ok"}
            })}}]}

        p27 = "[page 27]\n" + ("Rounding note. " * 1100)
        p182 = "[page 182]\nOUR BUSINESS\nMarket share is 14.5% in FY26."
        huge_excerpt = f"{p27}\n\n{p182}"
        self.assertGreater(len(huge_excerpt), GROQ_EXCERPT_CHARS)

        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}):
            caller = groq_caller(post_json_fn=flaky_post)
            assert caller is not None
            res = caller({"name": "Mehta Hitech", "prospectus_excerpt": huge_excerpt})

        self.assertEqual(res["en"]["summary"], "ok")
        self.assertEqual(len(sent_bodies), 3)
        self.assertIn("max_completion_tokens", sent_bodies[0])
        self.assertNotIn("max_completion_tokens", sent_bodies[2])
        self.assertNotIn("response_format", sent_bodies[2])
        fallback_excerpt = json.loads(sent_bodies[2]["messages"][1]["content"])["prospectus_excerpt"]
        self.assertLessEqual(len(fallback_excerpt), GROQ_FALLBACK_EXCERPT_CHARS)
        self.assertIn("[page 182]", fallback_excerpt)


class TestHealthBackfillAndSmallerRegistrars(unittest.TestCase):
    def test_data_health_flags_schema_drops_and_degraded_registrars(self) -> None:
        from collectors.ipo_lifecycle import compute_data_health

        live_broken = [{"id": "a", "data_origin": "live", "profile": {}}]
        reg_bad = {"mufg_intime": {"ok": True}, "bigshare": {"ok": False}, "skyline": {"ok": False}, "kfintech": {"ok": False}}
        health = compute_data_health(live_broken, reg_bad)
        self.assertFalse(health["ok"])
        self.assertEqual(health["quotas_pct"], 0)
        self.assertEqual(health["financials_pct"], 0)
        joined = " | ".join(health["warnings"])
        self.assertIn("reservation quotas", joined)
        self.assertIn("financials tables", joined)
        self.assertIn("Registrar sync degraded", joined)

        live_ok = [{
            "id": "b",
            "data_origin": "live",
            "reservation": [{"category": "Retail", "pct": 35.0}],
            "profile": {"financials": {"rows": [{"label": "Total Income", "values": [100]}]}},
            "prospectus": {"facts": {"peer_pe": {"average": 20.0}}},
            "ai": {"en": {"study": {"a": "1", "b": "2", "c": "3", "d": "4"}}},
        }]
        reg_ok = {"mufg_intime": {"ok": True}, "skyline": {"ok": True}}
        healthy = compute_data_health(live_ok, reg_ok)
        self.assertTrue(healthy["ok"])
        self.assertEqual(healthy["quotas_pct"], 100)
        self.assertEqual(healthy["ai_study_pct"], 100)

    def test_kfintech_fallback_host_and_manual_adapters(self) -> None:
        from collectors.adapters_builder import build_adapters_payload, validate_adapters_payload
        from collectors.ipo_lifecycle import REGISTRAR_LIST_ENDPOINTS

        payload = build_adapters_payload()
        self.assertEqual(validate_adapters_payload(payload), [])
        for aid in ("purva", "maashitla", "integrated"):
            self.assertIn(aid, payload["adapters"])
            self.assertIn(aid, REGISTRAR_LIST_ENDPOINTS)
            self.assertTrue(payload["adapters"][aid]["needs_manual_default"])

        ipos = [{"id": "beta_india", "name": "Beta India Ltd", "status": "allotment_pending", "adapter_id": "kfintech", "dates": {"allotment": "2026-12-08"}}]
        health: dict[str, dict[str, object]] = {}
        errors: list[str] = []

        def fake_get(url: str, _headers=None, _data=None) -> str:
            if "ipostatus.kfintech.com" in url:
                raise RuntimeError("HTTP 403")
            if "ris.kfintech.com/ipostatus/asset-manifest.json" in url:
                return json.dumps({"files": {"main.js": "main.js"}})
            if "ris.kfintech.com/ipostatus/main.js" in url:
                return """JSON.parse('[{"clientId":"12345","name":"Beta India Ltd"}]')"""
            return ""

        now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        _sync_live_registrar_dropdowns(ipos, "2026-12-08T12:00:00Z", health, errors, now_utc=now, fetch_fn=fake_get)
        self.assertTrue(health["kfintech"]["ok"])
        self.assertEqual(ipos[0]["registrar_company_id"], "12345")

    def test_backfill_flag_overrides_quick_cooldown_and_expands_caps(self) -> None:
        import tempfile
        from pathlib import Path
        import run_pipeline as rp

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            seen_max_calls: list[int] = []
            seen_per_run: list[int] = []

            def fake_write(ipos, prev, ts, caller=None, max_calls=4, excerpt_loader=None, blocked=None):
                seen_max_calls.append(max_calls)
                return []

            def fake_rhp(ipos, fetch_pdf, deadline, per_run=3):
                seen_per_run.append(per_run)
                return []

            with mock.patch.object(rp, "write_ai_summaries", fake_write), mock.patch.object(rp, "read_rhp_tables", fake_rhp):
                ok, status = rp.run_pipeline(out, use_live_network=False, quick=True, backfill=True)
                self.assertTrue(ok)
                self.assertEqual(seen_max_calls, [100])
                self.assertIn("data_health", status["collectors"])
                rp._slow_work(out, {"ipos": []}, {}, {}, {}, use_live_network=False, ts="2026-12-08T12:00:00Z",
                              analysed_by_id={}, blocked={}, backfill=True)
                self.assertEqual(seen_max_calls, [100, 100])

    def test_ipoji_discovery_parses_dates_and_skips_tba(self) -> None:
        from datetime import datetime, timezone
        from collectors.ipo_ipoji_sync import apply_ipoji_list_badges, merge_ipoji_cards, parse_ipoji_list_cards

        html_doc = """
        <article class="card ipo-card" id="ipo-card-ipo-list-sillverton-industries-ipo"
          data-agent-href="/ipo/sillverton-industries-ipo" data-ipo-board="mainboard">
          <h3 class="ipo-card-name" title="Sillverton Industries Limited IPO">Sillverton Industries</h3>
          <div class="ipo-card-date"><time datetime="2026-12-16">Dec 16, 2026</time> – <time datetime="2026-12-18">Dec 18, 2026</time></div>
          <span class="ipo-card-market-badge" data-ipotype="Mainboard">Mainboard</span>
          <span class="ipo-card-secondary-label">Offer Price</span><span class="ipo-card-body-value">₹68-72</span>
          <span class="ipo-card-secondary-label">Lot Size</span><span class="ipo-card-body-value">208</span>
          <span class="ipo-card-secondary-label">Issue Size</span><span class="ipo-card-body-value">₹425 Cr</span>
        </article>
        <article class="card ipo-card" id="ipo-card-ipo-list-hotel-polo-towers-ipo"
          data-agent-href="/ipo/hotel-polo-towers-ipo" data-ipo-board="mainboard">
          <h3 class="ipo-card-name" title="Hotel Polo Towers Limited IPO">Hotel Polo Towers</h3>
          <div class="ipo-card-date"><time datetime="2050-01-01">TBA</time> – <time datetime="2050-01-01">TBA</time></div>
          <span class="ipo-card-market-badge" data-ipotype="Mainboard">Mainboard</span>
        </article>
        <article class="card ipo-card" id="ipo-card-ipo-list-old-closed-ipo"
          data-agent-href="/ipo/old-closed-ipo" data-ipo-board="sme">
          <h3 class="ipo-card-name">Old Closed</h3>
          <div class="ipo-card-date"><time datetime="2026-12-01">Dec 1, 2026</time> – <time datetime="2026-12-03">Dec 3, 2026</time></div>
          <span class="ipo-card-market-badge" data-ipotype="NSE SME">NSE SME</span>
          <span class="ipo-card-status-badge">Allotment Out</span>
        </article>
        """
        cards = parse_ipoji_list_cards(html_doc)
        self.assertEqual([c["slug"] for c in cards], ["sillverton-industries-ipo", "old-closed-ipo"])

        ipos: list[dict] = []
        now = datetime(2026, 12, 11, 5, 0, tzinfo=timezone.utc)
        merge_ipoji_cards(ipos, cards, "2026-12-11T05:00:00Z", now_utc=now)
        self.assertEqual([i["id"] for i in ipos], ["sillverton_industries"])
        sill = ipos[0]
        self.assertEqual((sill["price_min"], sill["price_max"], sill["lot_size"], sill["issue_size_cr"]), (68.0, 72.0, 208, 425.0))
        self.assertEqual(sill["dates"], {"open": "2026-12-16", "close": "2026-12-18"})

        existing_gmp = [{"id": "sillverton_ltd", "name": "Sillverton Industries", "price_min": 72.0, "price_max": 72.0, "lot_size": 208, "dates": {"allotment": "2026-12-19"}}]
        merge_ipoji_cards(existing_gmp, cards, "2026-12-11T05:00:00Z", now_utc=now, previous_by_id={"sillverton_ltd": {"name": "Sillverton Industries"}})
        self.assertEqual(len(existing_gmp), 1)
        self.assertEqual((existing_gmp[0]["price_min"], existing_gmp[0]["price_max"], existing_gmp[0]["dates"]["allotment"]), (68.0, 72.0, "2026-12-19"))

        pending = [{"id": "old_closed", "name": "Old Closed", "status": "allotment_pending", "dates": {"allotment": "2026-12-04"}}]
        self.assertEqual(apply_ipoji_list_badges(pending, cards, "2026-12-11T05:00:00Z", now_utc=now), 1)
        self.assertEqual(pending[0]["status"], "allotment_out")

    def test_integrated_registry_polling_and_preserved_detected_at(self) -> None:
        from datetime import datetime, timezone
        from collectors import ipo_collector
        from collectors.base import FetchResult
        from collectors.ipo_registrar_sync import _sync_live_registrar_dropdowns

        ipos = [
            {"id": "yogiraj_powertech", "name": "Yogiraj Powertech", "status": "allotment_pending", "adapter_id": "integrated", "dates": {"allotment": "2026-12-10"}},
            {"id": "compliance_dummy", "name": "Compliance Calendar", "status": "allotment_pending", "adapter_id": "integrated", "dates": {"allotment": "2026-12-10"}},
            # Only advertised so far: announced as out by mistake at midnight on 2026-12-14.
            {"id": "aditya", "name": "Aditya Creative Ornaments", "status": "allotment_pending", "adapter_id": "integrated", "dates": {"allotment": "2026-12-11"}},
        ]

        def slide(image: str, alt: str, button: str) -> str:
            return (f'<div class="wn-slide" role="group"><img src="Images/{image}" class="wn-slide-img" alt="{alt}">'
                    f'<button type="button" class="wn-info-cta" onclick="RedirectoSTA(1)"> {button} <svg></svg></button></div>')
        health: dict[str, dict[str, object]] = {}
        errors: list[str] = []

        def fake_get(url: str, _headers=None, _data=None) -> str:
            if "RegistrarsToSTALink.aspx" in url:
                return (
                    slide("YOGIRAJ_POWERTECH.jpeg", "YOGIRAJ POWERTECH LIMITED", "<!--Offer Document-->Check Allotment")
                    + slide("Aditya.jpeg", "Aditya_Creative_Ornaments_limited", "<!--Check Allotment-->Offer Document")
                    + slide("Compliance_Simp_20260119.jpeg", "Compliance Calendar", "View Calendar")
                    + '<a href="#">Check Allotment</a>'
                )
            if "RegistrarsToSTANew.aspx" in url:
                return '<select id="CompDdl2"><option value="0">--select--</option><option value="DENTA">DENTA WATER</option></select>'
            return ""

        now = datetime(2026, 12, 11, 4, 0, tzinfo=timezone.utc)
        _sync_live_registrar_dropdowns(ipos, "2026-12-11T04:00:00Z", health, errors, now_utc=now, fetch_fn=fake_get, only={"integrated"})
        self.assertTrue(health["integrated"]["ok"])
        self.assertEqual(ipos[0]["status"], "allotment_out")
        self.assertEqual([i["status"] for i in ipos[1:]], ["allotment_pending"] * 2)

        gmp_html = (
            '<table><tr>'
            '<td data-label="Name"><a href="/gmp/shreyas-fabtech-ipo/1/" title="Shreyas Fabtech">Shreyas Fabtech</a>'
            '<span class="badge">Allotted</span></td>'
            '<td data-label="Price (₹)">100</td><td data-label="Lot">1000</td>'
            '<td data-label="Open">7-Dec</td><td data-label="Close">9-Dec</td>'
            '<td data-label="BoA Dt">10-Dec</td><td data-label="Listing">14-Dec</td>'
            '</tr></table>'
        )
        prev = {
            "ipos": [
                {
                    "id": "shreyas_fabtech",
                    "name": "Shreyas Fabtech",
                    "data_origin": "live",
                    "status": "allotment_out",
                    "allotment_live": True,
                    "detected_at": "2026-12-10T14:40:00Z",
                    "allotment_sources": ["ipoji_status"],
                    "dates": {"open": "2026-12-07", "close": "2026-12-09", "allotment": "2026-12-10", "listing": "2026-12-14"},
                }
            ]
        }

        def fake_fetch(url: str, **_kwargs):
            if "ipo-gmp-live" in url:
                return FetchResult(ok=True, text=gmp_html)
            return FetchResult(ok=False, error="offline")

        with mock.patch.object(ipo_collector, "polite_fetch", side_effect=fake_fetch), mock.patch.object(
            ipo_collector, "_sync_live_registrar_dropdowns"
        ):
            payload, _ = ipo_collector.collect_ipos(use_live_network=True, previous_payload=prev, now_utc=now)
        shreyas = next(i for i in payload["ipos"] if i["id"] == "shreyas_fabtech")
        self.assertEqual(shreyas["detected_at"], "2026-12-10T14:40:00Z")
        self.assertIn("ipoji_status", shreyas["allotment_sources"])

    def test_adapters_v9_includes_mufg_webnew_and_integrated_ipostatus(self) -> None:
        from collectors.adapters_builder import build_adapters_payload, validate_adapters_payload

        payload = build_adapters_payload()
        self.assertEqual(payload["version"], 9)
        self.assertEqual(validate_adapters_payload(payload), [])
        self.assertIn("webnew.in.mpms.mufg.com", payload["adapters"]["mufg_intime"]["hosts"])
        self.assertIn("ipostatus.integratedregistry.in", payload["adapters"]["integrated"]["hosts"])


if __name__ == "__main__":
    unittest.main()
