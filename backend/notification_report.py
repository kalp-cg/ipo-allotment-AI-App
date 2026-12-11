"""Query and format daily push notification & pipeline timing reports from backend audit logs."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from collectors.base import load_previous_json
from collectors.notification_audit import IST, format_ist, ist_date_of

TYPE_LABELS = {
    "allotment_live": "Allotment Out",
    "market_flows": "FII / DII Net",
    "anchor_list": "Anchor List",
    "new_ipo": "New IPO",
    "important_update": "Important",
}


def _fallback_events_from_push_log(push_log: dict[str, str], target_date: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for key, ts in push_log.items():
        if not isinstance(ts, str) or ist_date_of(ts) != target_date:
            continue
        etype = next((t for t in TYPE_LABELS if key.startswith(f"{t}_")), "other")
        rows.append({
            "key": key,
            "type": etype,
            "ipo_id": key[len(etype) + 1 :] if etype != "other" else key,
            "title": key,
            "body": "",
            "ist_date": target_date,
            "detected_at": ts,
            "detected_ist": format_ist(ts),
            "pushed_at": ts,
            "pushed_ist": format_ist(ts),
            "delivery_status": "sent",
            "wake_sent": False,
            "attempts": 1,
            "last_error": None,
            "source_info": {"note": "legacy push_log.json entry"},
        })
    return rows


def build_date_report(
    audit: dict[str, Any] | None,
    target_date: str | None = None,
    push_log: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Builds a structured summary for one IST date (`YYYY-MM-DD`)."""
    audit = audit if isinstance(audit, dict) else {}
    daily_runs = audit.get("daily_runs") if isinstance(audit.get("daily_runs"), dict) else {}
    events = audit.get("events") if isinstance(audit.get("events"), list) else []

    if not target_date:
        if daily_runs:
            target_date = max(daily_runs.keys())
        else:
            target_date = datetime.now(IST).strftime("%Y-%m-%d")

    day_events = [
        dict(e) for e in events if isinstance(e, dict) and e.get("ist_date") == target_date
    ]
    if not day_events and isinstance(push_log, dict):
        day_events = _fallback_events_from_push_log(push_log, target_date)

    day_events.sort(key=lambda e: str(e.get("pushed_at") or e.get("detected_at") or ""))
    run_info = dict(daily_runs.get(target_date) or {})

    return {
        "date_ist": target_date,
        "generated_at": audit.get("generated_at"),
        "generated_ist": audit.get("generated_ist"),
        "run_summary": run_info,
        "event_count": len(day_events),
        "events": day_events,
    }


def format_date_report(report: dict[str, Any]) -> str:
    """Formats a human-readable IST timing & situation summary for one day."""
    day = report["date_ist"]
    run = report.get("run_summary") or {}
    lines = [f"=== Allotly Notification & Pipeline Report ({day} IST) ==="]
    if run.get("runs"):
        lines.append(
            f"Pipeline runs: {run['runs']} (first: {run.get('first_run_ist')}, last: {run.get('last_run_ist')})"
        )
        reg_ok = run.get("registrar_ok_runs") or {}
        reg_tot = run.get("registrar_total_runs") or {}
        if reg_tot:
            reg_parts = [f"{aid}={reg_ok.get(aid, 0)}/{reg_tot[aid]}" for aid in sorted(reg_tot)]
            lines.append("Registrars ok: " + ", ".join(reg_parts))
        flows = run.get("flows_checks") or {}
        if flows:
            srcs = ", ".join(flows.get("sources") or []) or "none"
            lines.append(
                f"FII/DII checks: runs={flows.get('runs', 0)}, ok={flows.get('ok', 0)}, skipped={flows.get('skipped', 0)} (sources: {srcs})"
            )
    else:
        lines.append("Pipeline runs: no daily_runs audit metadata for this date yet.")

    events = report.get("events") or []
    lines.append(f"Notifications ({len(events)}):")
    if not events:
        lines.append("  - None recorded on this IST date.")
        return "\n".join(lines)

    for ev in events:
        label = TYPE_LABELS.get(str(ev.get("type")), str(ev.get("type")))
        when = ev.get("pushed_ist") or ev.get("detected_ist") or ev.get("detected_at") or "unknown time"
        status = ev.get("delivery_status", "unknown")
        src = ev.get("source_info") or {}
        src_bits = []
        if src.get("source"):
            src_bits.append(f"src={src['source']}")
        if src.get("allotment_sources"):
            src_bits.append(f"detectors={','.join(src['allotment_sources'])}")
        if src.get("combined_net") is not None:
            src_bits.append(f"combined_net={src['combined_net']}")
        if ev.get("wake_sent"):
            src_bits.append("wake=yes")
        if ev.get("last_error"):
            src_bits.append(f"err={ev['last_error']}")
        extra = f" [{' | '.join(src_bits)}]" if src_bits else ""
        lines.append(f"  - [{when}] [{label}] ({status}, attempts={ev.get('attempts', 1)}): {ev.get('title')}{extra}")
        if ev.get("body"):
            lines.append(f"      {ev['body']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect daily notification timings and pipeline health.")
    default_audit = Path(__file__).parent / "data" / "notification_audit.json"
    parser.add_argument("--audit-file", type=Path, default=default_audit)
    parser.add_argument("--push-log", type=Path, default=None)
    parser.add_argument("--date", type=str, default=None, help="IST date YYYY-MM-DD (default: latest recorded)")
    parser.add_argument("--today", action="store_true", help="Query current IST date")
    parser.add_argument("--yesterday", action="store_true", help="Query yesterday IST date")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of formatted text")
    args = parser.parse_args(argv)

    target = args.date
    if args.today:
        target = datetime.now(IST).strftime("%Y-%m-%d")
    elif args.yesterday:
        target = (datetime.now(IST) - timedelta(days=1)).strftime("%Y-%m-%d")

    audit = load_previous_json(args.audit_file, {})
    push_path = args.push_log or (args.audit_file.parent / "push_log.json")
    push_log = load_previous_json(push_path, {})
    report = build_date_report(audit, target_date=target, push_log=push_log)
    print(json.dumps(report, indent=2, ensure_ascii=False) if args.json else format_date_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
