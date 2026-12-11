"""Persistent daily audit log of pipeline runs, registrar/flow checks, and push notification timings."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .push_notifier import event_key

IST = timezone(timedelta(hours=5, minutes=30))
MAX_AUDIT_EVENTS = 300
MAX_AUDIT_DAYS = 30


def _parse_utc(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def format_ist(raw: Any) -> str | None:
    dt = _parse_utc(raw)
    if dt is None:
        return None
    ist = dt.astimezone(IST)
    return ist.strftime("%d %b %Y, %I:%M:%S %p IST")


def ist_date_of(raw: Any) -> str:
    dt = _parse_utc(raw) or datetime.now(timezone.utc)
    return dt.astimezone(IST).strftime("%Y-%m-%d")


def _extract_source_info(
    event: dict[str, Any],
    ipos_by_id: dict[str, dict[str, Any]],
    flows_payload: dict[str, Any] | None,
) -> dict[str, Any]:
    etype = event.get("type", "")
    ipo = ipos_by_id.get(event.get("ipo_id") or "")
    if etype == "allotment_live" and ipo:
        src = (ipo.get("sources") or {}).get("allotment_live") or {}
        return {
            "source": src.get("name"),
            "allotment_sources": list(ipo.get("allotment_sources") or []),
            "adapter_id": ipo.get("adapter_id"),
            "source_at": src.get("at"),
        }
    if etype == "anchor_list" and ipo:
        anchor = (ipo.get("profile") or {}).get("anchor") or {}
        src = (ipo.get("sources") or {}).get("profile") or {}
        return {
            "source": src.get("name"),
            "anchor_file": ipo.get("anchor_file"),
            "published": bool(anchor.get("published")),
            "amount_cr": anchor.get("amount_cr"),
            "investors": anchor.get("investors"),
        }
    if etype == "new_ipo" and ipo:
        src = (ipo.get("sources") or {}).get("price_band") or {}
        return {
            "source": src.get("name"),
            "category": ipo.get("category"),
            "open_date": (ipo.get("dates") or {}).get("open"),
            "close_date": (ipo.get("dates") or {}).get("close"),
        }
    if etype == "market_flows":
        days = (flows_payload or {}).get("days") or []
        latest = days[0] if days and isinstance(days[0], dict) else {}
        src = ((flows_payload or {}).get("sources") or {}).get("flows") or {}
        fii_net = (latest.get("fii") or {}).get("net")
        dii_net = (latest.get("dii") or {}).get("net")
        combined = round(fii_net + dii_net, 2) if isinstance(fii_net, (int, float)) and isinstance(dii_net, (int, float)) else None
        return {
            "source": src.get("name"),
            "flow_date": latest.get("date") or event.get("id"),
            "fii_net": fii_net,
            "dii_net": dii_net,
            "combined_net": combined,
            "source_at": src.get("at"),
        }
    return {}


def _tally_day_events(events_list: list[dict[str, Any]], day_key: str) -> tuple[dict[str, int], int, int]:
    counts: dict[str, int] = {}
    sent = 0
    failed = 0
    for item in events_list:
        if item.get("ist_date") != day_key:
            continue
        t = str(item.get("type") or "other")
        counts[t] = counts.get(t, 0) + 1
        st = item.get("delivery_status")
        if st == "sent":
            sent += 1
        elif st == "failed":
            failed += 1
    return counts, sent, failed


def record_audit_run(
    previous_audit: dict[str, Any] | None,
    ts: str,
    events: list[dict[str, Any]],
    delivery_details: dict[str, dict[str, Any]],
    push_log: dict[str, str],
    ipos_payload: dict[str, Any] | None = None,
    flows_payload: dict[str, Any] | None = None,
    ipos_status: dict[str, Any] | None = None,
    flows_status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Updates bounded daily notification audit history with current run and event timings."""
    prev = previous_audit if isinstance(previous_audit, dict) else {}
    events_by_key: dict[str, dict[str, Any]] = {}
    for raw_item in prev.get("events") or []:
        if isinstance(raw_item, dict) and raw_item.get("key"):
            events_by_key[str(raw_item["key"])] = dict(raw_item)

    ipos_by_id = {
        str(i["id"]): i
        for i in (ipos_payload or {}).get("ipos", [])
        if isinstance(i, dict) and i.get("id")
    }

    # Fold every event seen on this run (including retried pushes from earlier runs).
    seen_now: dict[str, dict[str, Any]] = {}
    for ev in events:
        if isinstance(ev, dict) and ev.get("type"):
            seen_now[event_key(ev)] = ev
    for k, detail in delivery_details.items():
        if k not in seen_now and isinstance(detail.get("event"), dict):
            seen_now[k] = detail["event"]

    for k, ev in seen_now.items():
        detail = delivery_details.get(k) or {}
        existing = dict(events_by_key.get(k) or {})
        detected_at = str(existing.get("detected_at") or ev.get("since") or ts)
        pushed_raw = push_log.get(k) or detail.get("pushed_at") or existing.get("pushed_at")
        pushed_at = str(pushed_raw) if pushed_raw else None

        status = str(detail.get("status") or existing.get("delivery_status") or ("sent" if pushed_at else "dry_run"))
        if pushed_at:
            status = "sent"
        attempts = int(existing.get("attempts") or 0) + (1 if k in delivery_details else 0)
        ref_ts = pushed_at or detected_at
        ist_date = ist_date_of(ref_ts)

        src_info = _extract_source_info(ev, ipos_by_id, flows_payload)
        if existing.get("source_info") and not src_info:
            src_info = dict(existing["source_info"])

        events_by_key[k] = {
            "key": k,
            "type": ev.get("type") or existing.get("type") or "",
            "ipo_id": ev.get("ipo_id") if ev.get("ipo_id") is not None else (existing.get("ipo_id") or ""),
            "title": ev.get("title") or existing.get("title") or "",
            "body": ev.get("body") or existing.get("body") or "",
            "ist_date": ist_date,
            "detected_at": detected_at,
            "detected_ist": format_ist(detected_at),
            "pushed_at": pushed_at,
            "pushed_ist": format_ist(pushed_at) if pushed_at else None,
            "delivery_status": status,
            "wake_sent": bool(detail.get("wake_sent") if "wake_sent" in detail else existing.get("wake_sent", False)),
            "attempts": max(1, attempts) if k in delivery_details else attempts,
            "last_error": detail.get("error") if k in delivery_details else existing.get("last_error"),
            "source_info": src_info,
        }

    # Sync any push_log completion whose event was already stored before.
    for k, pushed_ts in push_log.items():
        if k in events_by_key and not events_by_key[k].get("pushed_at"):
            events_by_key[k]["pushed_at"] = pushed_ts
            events_by_key[k]["pushed_ist"] = format_ist(pushed_ts)
            events_by_key[k]["ist_date"] = ist_date_of(pushed_ts)
            events_by_key[k]["delivery_status"] = "sent"
            events_by_key[k]["last_error"] = None

    sorted_events = sorted(
        events_by_key.values(),
        key=lambda e: str(e.get("pushed_at") or e.get("detected_at") or ""),
        reverse=True,
    )[:MAX_AUDIT_EVENTS]

    daily_runs: dict[str, dict[str, Any]] = {}
    for dkey, dval in (prev.get("daily_runs") or {}).items():
        if isinstance(dkey, str) and isinstance(dval, dict):
            daily_runs[dkey] = dict(dval)

    run_day = ist_date_of(ts)
    run_ist = format_ist(ts)
    day_rec = dict(daily_runs.get(run_day) or {})
    day_rec["runs"] = int(day_rec.get("runs") or 0) + 1
    day_rec["first_run_at"] = day_rec.get("first_run_at") or ts
    day_rec["first_run_ist"] = day_rec.get("first_run_ist") or run_ist
    day_rec["last_run_at"] = ts
    day_rec["last_run_ist"] = run_ist

    reg_ok = dict(day_rec.get("registrar_ok_runs") or {})
    reg_tot = dict(day_rec.get("registrar_total_runs") or {})
    for aid, info in ((ipos_status or {}).get("registrar_health") or {}).items():
        if not isinstance(info, dict):
            continue
        reg_tot[aid] = int(reg_tot.get(aid) or 0) + 1
        if info.get("ok"):
            reg_ok[aid] = int(reg_ok.get(aid) or 0) + 1
    day_rec["registrar_ok_runs"] = reg_ok
    day_rec["registrar_total_runs"] = reg_tot

    flows_rec = dict(day_rec.get("flows_checks") or {"runs": 0, "ok": 0, "skipped": 0, "sources": []})
    flows_rec["runs"] = int(flows_rec.get("runs") or 0) + 1
    if isinstance(flows_status, dict):
        if flows_status.get("skipped"):
            flows_rec["skipped"] = int(flows_rec.get("skipped") or 0) + 1
        elif flows_status.get("ok"):
            flows_rec["ok"] = int(flows_rec.get("ok") or 0) + 1
    src_name = (((flows_payload or {}).get("sources") or {}).get("flows") or {}).get("name")
    if isinstance(src_name, str) and src_name:
        seen_srcs = list(flows_rec.get("sources") or [])
        if src_name not in seen_srcs:
            seen_srcs.append(src_name)
        flows_rec["sources"] = seen_srcs[-6:]
    day_rec["flows_checks"] = flows_rec

    daily_runs[run_day] = day_rec
    # Ensure every event date also carries up-to-date counts.
    all_days = sorted(set(daily_runs) | {str(e.get("ist_date")) for e in sorted_events if e.get("ist_date")}, reverse=True)[:MAX_AUDIT_DAYS]
    trimmed_days: dict[str, dict[str, Any]] = {}
    for dkey in all_days:
        rec = dict(daily_runs.get(dkey) or {"runs": 0})
        counts, sent_c, fail_c = _tally_day_events(sorted_events, dkey)
        rec["counts_by_type"] = counts
        rec["sent_count"] = sent_c
        rec["failed_count"] = fail_c
        trimmed_days[dkey] = rec

    return {
        "schema_version": 1,
        "generated_at": ts,
        "generated_ist": run_ist,
        "events": sorted_events,
        "daily_runs": trimmed_days,
    }


def validate_notification_audit(data: Any) -> list[str]:
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        return ["notification_audit: missing or invalid schema_version"]
    if not isinstance(data.get("events"), list) or not isinstance(data.get("daily_runs"), dict):
        return ["notification_audit: missing events or daily_runs"]
    errs: list[str] = []
    for idx, item in enumerate(data["events"]):
        if not isinstance(item, dict) or not item.get("key") or not item.get("type") or not item.get("ist_date"):
            errs.append(f"notification_audit.events[{idx}]: invalid entry")
    return errs
