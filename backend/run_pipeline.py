"""Main entry point for the Allotly static JSON pipeline."""

from __future__ import annotations

import argparse
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from collectors.adapters_builder import build_adapters_payload, validate_adapters_payload
from collectors.ai_quality import quality_report
from collectors.about_translator import attach as attach_about_translations
from collectors.ai_writer import MAX_CALLS_PER_RUN, ai_facts, can_analyse, drafts_to_rewrite, facts_hash, free_caller, prove_published, write_ai_summaries
from collectors.alerts_builder import active_announcements, build_alerts_payload, validate_alerts_payload
from collectors.base import (
    DomainRateLimiter,
    RobotsChecker,
    load_previous_json,
    polite_fetch,
    polite_fetch_bytes,
    utc_now_iso,
    write_json_failsafe,
)
from collectors.glossary_builder import build_glossary_payload, validate_glossary_payload
from collectors.ipo_checks import analyst_checks, full_year_pe
from collectors.ipo_collector import collect_ipos, compute_data_health, keep_allotment_out, validate_ipos_payload
from collectors.gmp_collector import SHOW_GMP, drop_gmp, keep_last_gmp
from collectors.ipo_aggregator_sync import NO_LINKS
from collectors.ipo_history import backfill_logo_urls, carry_registrar_metadata, collect_history, fill_archive_gmp, validate_history_payload
from collectors.logo_mirror import mirror_logos
from collectors.news_collector import collect_news, validate_news_payload
from collectors.listed_analysis import keep_analyses, validate_listed_payload
from collectors.prospectus_reader import FACTS_PER_RUN, MAX_PDF_BYTES, attach_prospectus_links, load_excerpt, load_pages, read_rhp_tables
from collectors.prediction_scorer import build_predictions_payload, score_ipo, validate_predictions_payload
from collectors.market_flows import collect_flows, validate_flows_payload
from collectors.notification_audit import record_audit_run, validate_notification_audit
from collectors.push_notifier import (
    ai_ready_events,
    announcement_events,
    detect_events,
    event_key,
    fcm_sender,
    flows_event,
    last_day_event,
    push_events,
)
from collectors.track_record import build_track_record, listed, validate_track_record


PROOF_S = 60  # no new document is opened after this to check already published analyses
RHP_TABLES_S = 150  # time for downloading offer documents just to read their tables
IST = timezone(timedelta(hours=5, minutes=30))
AI_WAITING_EVERY = timedelta(hours=1)  # sooner while open or upcoming IPOs wait for their AI analysis
AI_REWRITE_EVERY = timedelta(minutes=30)  # and while there is quota to turn first versions into full ones
FULL_RUN_EVERY = timedelta(hours=2)
EVENING_RUSH = ((17, 50), (18, 46))  # keep slow RHP/AI work out of FII/DII watch window (+CI buffer)


def should_run_quick(status: dict[str, Any], now_utc: datetime) -> bool:
    """Whenever the last full run is recent, or during peak evening flow release (IST)."""
    try:
        last_full = datetime.fromisoformat(str(status.get("full_run_at")).replace("Z", "+00:00"))
    except ValueError:
        return False
    ist = now_utc.astimezone(IST)
    if ist.weekday() < 5 and EVENING_RUSH[0] <= (ist.hour, ist.minute) <= EVENING_RUSH[1]:
        return True
    ai = (status.get("collectors") or {}).get("ai") or {}
    waiting = ai.get("waiting")
    if any(last_full < datetime.fromisoformat(t) <= now_utc for t in (ai.get("gemini_blocked") or {}).values()):
        return False  # Gemini's daily quota just came back: rewrite what the backup models wrote
    every = AI_REWRITE_EVERY if ai.get("rewrites") else AI_WAITING_EVERY if waiting else FULL_RUN_EVERY
    return now_utc - last_full < every


def _slow_work(
    output_dir: Path,
    ipos_payload: dict[str, Any],
    ipos_status: dict[str, Any],
    previous_by_id: dict[str, dict[str, Any]],
    collectors_status: dict[str, Any],
    use_live_network: bool,
    ts: str,
    analysed_by_id: dict[str, dict[str, Any]],
    blocked: dict[str, str],
    backfill: bool = False,
) -> None:
    """History, logos, offer documents and AI: minutes of work that changes slowly."""
    # One year of listed IPOs (searchable history; rebuilt at most daily, logos filled in a few per run)
    archive_path = output_dir / "ipos_archive.json"
    archive_payload, archive_status = collect_history(load_previous_json(archive_path, None), use_live_network)
    if use_live_network:
        robots, limiter = RobotsChecker(), DomainRateLimiter()
        archive_status.setdefault("warnings", []).extend(
            backfill_logo_urls(archive_payload["ipos"], lambda u: polite_fetch(u, robots, limiter, timeout=10.0))
        )
        # One call for live + history: mirror_logos prunes every logo file it is not given.
        ipos_status.setdefault("warnings", []).extend(
            mirror_logos(ipos_payload.get("ipos", []) + archive_payload["ipos"], output_dir)
        )
    carry_registrar_metadata(archive_payload["ipos"], ipos_payload.get("ipos", []), list(previous_by_id.values()))
    if SHOW_GMP:
        fill_archive_gmp(archive_payload["ipos"], ipos_payload.get("ipos", []), _gmp_last_seen("archive"))
    else:
        drop_gmp(archive_payload["ipos"])
    excerpt_loader = None
    if use_live_network:
        # Offer-document links (once a day per IPO until found); the PDF itself is read only
        # when an IPO's analysis is being written.
        robots, limiter = RobotsChecker(), DomainRateLimiter()
        ipos_status.setdefault("warnings", []).extend(
            attach_prospectus_links(
                ipos_payload.get("ipos", []),
                previous_by_id,
                lambda u: polite_fetch(u, robots, limiter, timeout=20.0).text,
                ts[:10],
            )
        )
        fetch_pdf = lambda u: polite_fetch_bytes(u, robots, limiter, max_bytes=MAX_PDF_BYTES, timeout=120.0)[0]  # noqa: E731
        excerpt_loader = lambda ipo: load_excerpt(ipo, fetch_pdf)  # noqa: E731
        # Rivals' P/E, promoters' cost, use of money and cash flow read from offer document tables.
        ipos_status.setdefault("warnings", []).extend(
            read_rhp_tables(
                ipos_payload.get("ipos", []),
                fetch_pdf,
                deadline=time.monotonic() + RHP_TABLES_S,
                per_run=100 if backfill else FACTS_PER_RUN,
            )
        )
        for ipo in ipos_payload.get("ipos", []):
            ipo["checks"] = analyst_checks(ipo)
    caller = free_caller(blocked) if use_live_network else None
    ai_warnings = write_ai_summaries(
        ipos_payload.get("ipos", []),
        analysed_by_id,
        ts,
        caller=caller,
        max_calls=100 if backfill else MAX_CALLS_PER_RUN,
        excerpt_loader=excerpt_loader,
        blocked=blocked,
    )
    if use_live_network:
        ai_warnings += prove_published(
            ipos_payload.get("ipos", []),
            lambda ipo: load_pages(ipo["prospectus"]["pdf"], fetch_pdf),
            deadline=time.monotonic() + PROOF_S,
            per_run=100 if backfill else 3,
        )
    collectors_status["ai"] = {
        "ok": not ai_warnings,
        "summaries": sum(1 for i in ipos_payload.get("ipos", []) if i.get("ai")),
        "waiting": sum(
            1 for i in ipos_payload.get("ipos", [])
            if i.get("status") in ("open", "upcoming") and can_analyse(i)
            and (i.get("ai") or {}).get("facts_hash") != facts_hash(ai_facts(i))
        ),
        "drafts": {i["id"]: i["ai"].get("why") or "" for i in ipos_payload.get("ipos", []) if (i.get("ai") or {}).get("draft")},
        "rewrites": drafts_to_rewrite(ipos_payload.get("ipos", []), ts, blocked),
        "gemini_blocked": blocked,
        "warnings": ai_warnings,
    }
    listed_path = output_dir / "listed_analysis.json"
    listed_payload, listed_warnings = keep_analyses(
        ipos_payload.get("ipos", []),
        archive_payload.get("ipos", []),
        load_previous_json(listed_path, None),
        (lambda u: polite_fetch(u, robots, limiter, timeout=20.0).text) if use_live_network else None,
        ts,
    )
    ok_listed, listed_errs = write_json_failsafe(listed_path, listed_payload, validate_listed_payload)
    collectors_status["listed_ai"] = {
        "ok": ok_listed and not listed_warnings,
        "analysed": sum(1 for v in listed_payload["items"].values() if v.get("ai")),
        "warnings": listed_warnings + listed_errs,
    }
    collectors_status["ai_quality"] = quality_report(ipos_payload.get("ipos", []), listed_payload["items"])
    # Publish the history collected above
    ok_archive, archive_errs = write_json_failsafe(archive_path, archive_payload, validate_history_payload)
    if not ok_archive:
        archive_status = {"ok": False, "errors": archive_errs, "last_attempt_at": ts}
    collectors_status["history"] = archive_status


def write_app_files(output_dir: Path, ipos_payload: dict[str, Any]) -> list[str]:
    """What the app downloads: ipos_app.json is ipos.json without the AI write-ups in Hindi and Gujarati,
    which were two thirds of it and each reader needs only one language; those go to ai_hi.json and
    ai_gu.json, fetched by readers of that language. ipos.json stays whole for app versions before this.
    No timestamp in the language files, so they change, and are downloaded again, only when the text does.
    """
    app = {**ipos_payload, "ipos": []}
    by_lang: dict[str, dict[str, Any]] = {lang: {} for lang in ("hi", "gu")}
    for ipo in ipos_payload.get("ipos", []):
        ai = ipo.get("ai")
        if isinstance(ai, dict):
            for lang, items in by_lang.items():
                if isinstance(ai.get(lang), dict):
                    items[ipo["id"]] = ai[lang]
            ipo = {**ipo, "ai": {k: v for k, v in ai.items() if k not in by_lang}}
        app["ipos"].append(ipo)
    errors = write_json_failsafe(output_dir / "ipos_app.json", app, validate_ipos_payload)[1]
    for lang, items in by_lang.items():
        errors += write_json_failsafe(output_dir / f"ai_{lang}.json", {"schema_version": 1, "items": dict(sorted(items.items()))},
                                      lambda d: [] if isinstance(d.get("items"), dict) else ["no items"])[1]
    return errors


def _gmp_last_seen(part: str) -> dict[str, Any]:
    return load_previous_json(Path(__file__).parent / "gmp_last_seen.json", {}).get(part) or {}


WATCH_FIELDS = ("id", "name", "aliases", "status", "category", "dates", "data_origin", "allotment_live", "adapter_id",
                "registrar_url", "registrar_company_id", "lot_size", "listing_price")


def run_pipeline(
    output_dir: Path,
    use_live_network: bool = False,
    include_samples: bool | None = None,
    quick: bool = False,
    backfill: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """quick: status, GMP, subscription and alerts only (about 1 minute instead of 7).

    AI, offer documents, history, logos and news keep their last published state.
    """
    if backfill:
        quick = False
    output_dir.mkdir(parents=True, exist_ok=True)
    ts = utc_now_iso()
    previous_status = load_previous_json(output_dir / "status.json", {})
    collectors_status: dict[str, Any] = dict(previous_status.get("collectors") or {}) if quick else {}
    all_ok = True

    # 1. IPOs (enriched with explainable AI score + drivers)
    ipos_path = output_dir / "ipos.json"
    previous_ipos = load_previous_json(ipos_path, {})
    previous_by_id = {i["id"]: i for i in previous_ipos.get("ipos", []) if isinstance(i, dict) and i.get("id")}
    ipos_payload, ipos_status = collect_ipos(
        use_live_network=use_live_network,
        include_samples=include_samples,
        previous_payload=previous_ipos,
        backfill=backfill,
    )
    keep_allotment_out(ipos_payload.get("ipos", []), previous_by_id, datetime.now(IST).date())
    archive = (load_previous_json(output_dir / "ipos_archive.json", None) or {}).get("ipos") or []
    if SHOW_GMP:
        keep_last_gmp(ipos_payload.get("ipos", []), previous_by_id, _gmp_last_seen("live"))
        fill_archive_gmp(archive, [], _gmp_last_seen("archive"))
    else:
        drop_gmp(ipos_payload.get("ipos", []) + archive)
    past = listed(archive)
    for ipo in ipos_payload.get("ipos", []):
        for key in ("track", "ai_score", "probability_band", "ai_label"):  # an IPO kept from the last file has old ones
            ipo.pop(key, None)
        ipo.update(score_ipo(ipo, past))
        if quick:
            old = previous_by_id.get(ipo["id"], {})
            ipo.update({k: old[k] for k in ("prospectus", "logo") if k in old})
        full_year_pe(ipo.get("profile") or {})
        ipo["checks"] = analyst_checks(ipo)
    # An IPO missing from the source for one run must not lose its analysis.
    kept = load_previous_json(output_dir / "listed_analysis.json", {}).get("items") or {}
    analysed_by_id = {**kept, **{k: v for k, v in previous_by_id.items() if v.get("ai")}}
    blocked = ((previous_status.get("collectors") or {}).get("ai") or {}).get("gemini_blocked") or {}
    blocked = {m: until for m, until in blocked.items() if until > ts}
    if quick:
        write_ai_summaries(ipos_payload.get("ipos", []), analysed_by_id, ts)  # no caller: reuses what is published
    else:
        _slow_work(output_dir, ipos_payload, ipos_status, previous_by_id, collectors_status, use_live_network, ts, analysed_by_id, blocked, backfill=backfill)
    for ipo in ipos_payload.get("ipos", []):
        if pdf := (ipo.get("prospectus") or {}).get("pdf"):
            ipo["rhp_url"] = pdf  # this IPO's own document, not SEBI's general list
    # Company text in Hindi and Gujarati, written by translate_about.py (its own job).
    about_tr = (load_previous_json(output_dir / "about_translations.json", {}) or {}).get("items") or {}
    attach_about_translations(ipos_payload.get("ipos", []), about_tr)
    ok_ipos, ipos_errs = write_json_failsafe(ipos_path, ipos_payload, validate_ipos_payload)
    if not ok_ipos:
        all_ok = False
        ipos_status = {"ok": False, "errors": ipos_errs, "last_attempt_at": ts}
        ipos_payload = load_previous_json(ipos_path, {"ipos": []})
    collectors_status["ipos"] = ipos_status
    if any(w.startswith(NO_LINKS) for w in ipos_status.get("warnings") or []):
        all_ok = False  # 28 Dec 2026: this went unnoticed for two days and bids went stale
    if app_errors := write_app_files(output_dir, ipos_payload):
        ipos_status.setdefault("warnings", []).extend(f"app files: {e}" for e in app_errors[:5])
    # What phones need for their 15-minute background check: about 1 KB instead of 100+.
    watch = {"ipos": [{k: i[k] for k in WATCH_FIELDS if k in i} for i in ipos_payload.get("ipos", [])]}
    write_json_failsafe(output_dir / "watch.json", watch, lambda d: [] if d["ipos"] else ["no IPOs"])

    # 1b. FII / DII daily cash flows (weekday evenings until today's row is out)
    flows_path = output_dir / "market_flows.json"
    previous_flows = load_previous_json(flows_path, None)
    flows_payload, flows_status = collect_flows(previous_flows, use_live_network)
    ok_flows, flows_errs = write_json_failsafe(flows_path, flows_payload, validate_flows_payload)
    if not ok_flows:
        flows_status = {"ok": False, "errors": flows_errs, "last_attempt_at": ts}
        flows_payload = previous_flows or {"days": []}
    collectors_status["flows"] = flows_status

    # Hand-written Important updates (backend/announcements.json)
    alerts_path = output_dir / "alerts.json"
    previous_alerts = load_previous_json(alerts_path, {})
    announcements = active_announcements(load_previous_json(Path(__file__).parent / "announcements.json", {}))

    # 1c. Push: allotment out, new IPO, FII/DII, important updates (each once, see push_log.json)
    events = ((previous_status.get("collectors") or {}).get("push") or {}).get("retry") or []
    events = events + announcement_events(previous_alerts, announcements)
    push_log_path = output_dir / "push_log.json"
    push_log = load_previous_json(push_log_path, {})
    last_day: list[dict[str, Any]] = []
    if ok_ipos:
        events += detect_events(previous_ipos, ipos_payload)
        # These hold for hours, not for one run, so the log says what is already sent.
        now = datetime.now(timezone.utc)
        last_day = last_day_event(ipos_payload["ipos"], now)
        events += [e for e in last_day + ai_ready_events(ipos_payload["ipos"], now) if event_key(e) not in push_log]
    if ok_flows:
        events += flows_event(previous_flows, flows_payload)
    delivery_details: dict[str, dict[str, Any]] = {}
    collectors_status["push"] = push_events(
        events,
        fcm_sender() if use_live_network else None,
        push_log,
        ts,
        include_wake=True,
        delivery_details=delivery_details,
        now=datetime.now(timezone.utc),
    )
    write_json_failsafe(push_log_path, push_log, lambda d: [] if isinstance(d, dict) else ["invalid push log"])
    audit_path = output_dir / "notification_audit.json"
    previous_audit = load_previous_json(audit_path, {})
    audit_payload = record_audit_run(
        previous_audit,
        ts,
        events,
        delivery_details,
        push_log,
        ipos_payload=ipos_payload,
        flows_payload=flows_payload,
        ipos_status=ipos_status,
        flows_status=flows_status,
    )
    ok_audit, audit_errs = write_json_failsafe(audit_path, audit_payload, validate_notification_audit)
    collectors_status["notification_audit"] = {
        "ok": ok_audit,
        "last_success_at": ts if ok_audit else None,
        "errors": audit_errs,
        "events_tracked": len(audit_payload.get("events", [])),
    }

    if not quick:
        # 2. News
        news_path = output_dir / "news.json"
        previous_news = (load_previous_json(news_path, None) or {}).get("items", [])
        news_payload, news_status = collect_news(
            ipos_payload.get("ipos", []), use_live_network=use_live_network, include_samples=include_samples,
            previous=previous_news,
        )
        ok_news, news_errs = write_json_failsafe(news_path, news_payload, validate_news_payload)
        if not ok_news:
            all_ok = False
            news_status = {"ok": False, "errors": news_errs, "last_attempt_at": ts}
        collectors_status["news"] = news_status

        # 3. Adapters
        adapters_path = output_dir / "adapters.json"
        adapters_payload = build_adapters_payload()
        ok_adapters, adapters_errs = write_json_failsafe(adapters_path, adapters_payload, validate_adapters_payload)
        if not ok_adapters:
            all_ok = False
        collectors_status["adapters"] = {"ok": ok_adapters, "last_success_at": ts if ok_adapters else None, "errors": adapters_errs}

        # 4. Glossary
        glossary_path = output_dir / "glossary.json"
        glossary_payload = build_glossary_payload()
        ok_glossary, glossary_errs = write_json_failsafe(glossary_path, glossary_payload, validate_glossary_payload)
        if not ok_glossary:
            all_ok = False
        collectors_status["glossary"] = {"ok": ok_glossary, "last_success_at": ts if ok_glossary else None, "errors": glossary_errs}

        # 5. Predictions
        predictions_path = output_dir / "predictions.json"
        archive_ipos = (load_previous_json(output_dir / "ipos_archive.json", None) or {}).get("ipos") or []
        predictions_payload = build_predictions_payload(
            ipos_payload.get("ipos", []),
            include_samples=ipos_payload.get("data_mode") != "live",
            previous=load_previous_json(predictions_path, {}),
            archive=archive_ipos,
            today=datetime.now(IST).date().isoformat(),
        )
        ok_pred, pred_errs = write_json_failsafe(predictions_path, predictions_payload, validate_predictions_payload)
        if not ok_pred:
            all_ok = False
        collectors_status["predictions"] = {"ok": ok_pred, "last_success_at": ts if ok_pred else None, "errors": pred_errs}

        # 5b. What happened to the past year's IPOs ("Reality check" in the app)
        ok_track, track_errs = write_json_failsafe(
            output_dir / "track_record.json", build_track_record(archive_ipos, ts), validate_track_record
        )
        collectors_status["track_record"] = {"ok": ok_track, "errors": track_errs}

    # 6. Alerts
    alerts_payload = build_alerts_payload(
        ipos_payload.get("ipos", []),
        announcements=announcements,
        flows=flows_payload,
        previous_alerts=previous_alerts,
        push_log=push_log,
        last_day=last_day,
    )
    ok_alerts, alerts_errs = write_json_failsafe(alerts_path, alerts_payload, validate_alerts_payload)
    if not ok_alerts:
        all_ok = False
    collectors_status["alerts"] = {"ok": ok_alerts, "last_success_at": ts if ok_alerts else None, "errors": alerts_errs}
    collectors_status["data_health"] = compute_data_health(
        ipos_payload.get("ipos", []), ipos_status.get("registrar_health")
    )

    # 7. Status health file
    status_payload = {
        "schema_version": 1,
        "generated_at": ts,
        "full_run_at": previous_status.get("full_run_at") if quick else ts,
        "overall_ok": all_ok,
        "data_mode": ipos_payload.get("data_mode", "sample"),
        "collectors": collectors_status,
    }
    write_json_failsafe(output_dir / "status.json", status_payload, lambda d: [] if isinstance(d, dict) else ["invalid status"])
    return all_ok, status_payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Allotly static JSON pipeline.")
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).parent / "data")
    parser.add_argument("--live", action="store_true", help="Enable polite live HTTP fetches (respecting robots.txt)")
    parser.add_argument(
        "--include-samples",
        action="store_true",
        default=None,
        help="Also publish the labelled sample fixtures (default: only when not --live)",
    )
    parser.add_argument("--auto", action="store_true", help="Quick run when a full run is recent")
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="Bypass cooldown and expand per-run caps to refresh profiles, RHP facts, and AI summaries",
    )
    args = parser.parse_args()

    quick = (not args.backfill) and args.auto and should_run_quick(
        load_previous_json(args.output_dir / "status.json", {}), datetime.now(timezone.utc)
    )
    if args.auto and args.live and not quick and not args.backfill:
        # A full run takes minutes and would hold back its alerts: look for news first. If something was
        # sent, publish now and leave the slow work to the next run.
        ok, status = run_pipeline(args.output_dir, use_live_network=True, include_samples=args.include_samples, quick=True)
        if ok and status["collectors"]["push"]["sent"]:
            return 0
    ok, _ = run_pipeline(
        args.output_dir,
        use_live_network=args.live,
        include_samples=args.include_samples,
        quick=quick,
        backfill=args.backfill,
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
