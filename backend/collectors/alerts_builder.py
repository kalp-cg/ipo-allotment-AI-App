"""Prioritized IPO & allotment alerts feed builder (zero-PAN, SEBI-safe)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .base import utc_now_iso
from .push_notifier import ai_ready, ai_ready_body, anchor_body

IST = timezone(timedelta(hours=5, minutes=30))


def _ist_date_str(now_utc: datetime | None = None) -> str:
    dt = now_utc or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).strftime("%Y-%m-%d")


NEW_IPO_DAYS = 7  # how long a new IPO stays in the bell
LISTED_DAYS = 7  # how long after its push an allotment stays in the bell once the IPO is listed


def _fmt_price(value: Any) -> str:
    try:
        num = float(value or 0)
    except (TypeError, ValueError):
        return ""
    if num <= 0:
        return ""
    return f"{int(num)}" if num.is_integer() else f"{num:.2f}".rstrip("0").rstrip(".")


def _new_ipo_dates(dates: dict[str, Any]) -> str:
    def day(k: str) -> str:
        return datetime.fromisoformat(dates[k][:10]).strftime("%d %b")

    if dates.get("open") and dates.get("close"):
        return f"Open {day('open')} to {day('close')}. Tap for details."
    return f"Opens {day('open')}. Tap for details." if dates.get("open") else "Tap for details."


def _new_ipo_body(ipo: dict[str, Any]) -> str:
    dates = ipo.get("dates") or {}
    pmax_s = _fmt_price(ipo.get("price_max"))
    pmin_s = _fmt_price(ipo.get("price_min"))
    try:
        lot_val = int(ipo.get("lot_size") or 0)
    except (TypeError, ValueError):
        lot_val = 0
    if not pmax_s and lot_val <= 0:
        return _new_ipo_dates(dates)

    top_parts: list[str] = []
    if pmax_s:
        band = f"₹{pmin_s} – ₹{pmax_s}" if pmin_s and pmin_s != pmax_s else f"₹{pmax_s}"
        top_parts.append(f"{band}/share")
    if lot_val > 0:
        top_parts.append(f"{lot_val} shares/lot")

    def day(k: str) -> str:
        return datetime.fromisoformat(dates[k][:10]).strftime("%d %b")

    if dates.get("open") and dates.get("close"):
        date_line = f"Open {day('open')} to {day('close')}"
    elif dates.get("open"):
        date_line = f"Opens {day('open')}"
    else:
        date_line = "Tap for details."
    return f"{' · '.join(top_parts)}\n{date_line}"


def _epoch_secs(raw_ts: Any) -> float:
    s = str(raw_ts or "").strip()
    if not s:
        return 0.0
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def active_announcements(raw: Any, now_utc: datetime | None = None) -> list[dict[str, Any]]:
    """Hand-written notices from backend/announcements.json that are complete and not expired."""
    today_ist = _ist_date_str(now_utc)
    items = raw.get("announcements") if isinstance(raw, dict) else None
    return [
        a
        for a in items or []
        if isinstance(a, dict)
        and all(isinstance(a.get(k), str) and a[k].strip() for k in ("id", "title", "body", "until"))
        and a["until"] >= today_ist
    ]


def build_alerts_payload(
    ipos: list[dict[str, Any]],
    now_utc: datetime | None = None,
    announcements: list[dict[str, Any]] | None = None,
    flows: dict[str, Any] | None = None,
    previous_alerts: dict[str, Any] | None = None,
    push_log: dict[str, str] | None = None,
    last_day: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The bell: what the phone was notified about (allotment out, new IPO, anchor list, AI analysis, closing today,
    FII/DII, important updates). `last_day`: today's push_notifier.last_day_event, when it was just sent."""
    ts = utc_now_iso(now_utc)
    today_ist = _ist_date_str(now_utc)
    alerts: list[dict[str, Any]] = []

    for note in announcements or []:
        alerts.append(
            {
                "id": f"important_{note['id']}",
                "type": "important_update",
                "severity": "high",
                "ipo_id": note.get("ipo_id"),
                "ipo_name": "Allotly",
                "category": "IMPORTANT",
                "title": note["title"],
                "body": note["body"],
                "detected_at": note.get("at") or ts,
                "action": "open_detail" if note.get("ipo_id") else "none",
            }
        )

    latest = ((flows or {}).get("days") or [None])[0]
    if latest:
        fii_row, dii_row = latest["fii"], latest["dii"]
        fii, dii = fii_row["net"], dii_row["net"]
        combined = round(fii + dii, 2)
        sign = "+" if combined >= 0 else "−"
        flows_meta: dict[str, Any] = {
            "date": latest["date"],
            "fii_net": fii,
            "dii_net": dii,
            "combined_net": combined,
        }
        for side_key, row in (("fii", fii_row), ("dii", dii_row)):
            if isinstance(row.get("buy"), (int, float)) and isinstance(row.get("sell"), (int, float)):
                flows_meta[f"{side_key}_buy"] = row["buy"]
                flows_meta[f"{side_key}_sell"] = row["sell"]
        alerts.append(
            {
                "id": f"flows_{latest['date']}",
                "type": "market_flows",
                "severity": "info",
                "ipo_id": None,
                "ipo_name": "FII / DII",
                "category": "MARKET",
                "title": f"FII / DII cash flows — {datetime.fromisoformat(latest['date']).strftime('%d %b')}",
                "body": f"🌍 FII {'bought' if fii >= 0 else 'sold'} ₹{abs(fii):,.0f} Cr net · "
                f"🇮🇳 DII {'bought' if dii >= 0 else 'sold'} ₹{abs(dii):,.0f} Cr net · "
                f"Net {sign}₹{abs(combined):,.0f} Cr (provisional).",
                "flows": flows_meta,
                "detected_at": (flows or {}).get("generated_at") or ts,
                "action": "none",
            }
        )

    # Today's "closes today" stays in the bell, as it was sent, until midnight.
    last_id = f"last_{today_ist}"
    kept = [a for a in (previous_alerts or {}).get("alerts", []) if isinstance(a, dict) and a.get("id") == last_id]
    if kept:
        alerts.append(kept[0])
    elif last_day and (sent_at := (push_log or {}).get(f"last_day_{today_ist}")):
        event = last_day[0]
        alerts.append(
            {
                "id": last_id,
                "type": "last_day",
                "severity": "high",
                "ipo_id": event["ipo_id"] or None,
                "ipo_name": "Closes today",
                "category": "IPO",
                "title": event["title"],
                "body": event["body"],
                "detected_at": sent_at,
                "action": "open_detail" if event["ipo_id"] else "none",
            }
        )

    for ipo in ipos:
        ipo_id = ipo.get("id", "")
        name = ipo.get("name", "IPO")
        cat = str(ipo.get("category", "mainboard")).upper()
        cat_label = "SME" if cat == "SME" else "Mainboard"
        heading = f"{name} ({cat_label})"
        st = ipo.get("status", "")
        dates = ipo.get("dates") or {}

        announced_at = (push_log or {}).get(f"new_ipo_{ipo_id}")
        if announced_at and st in ("upcoming", "open") and _epoch_secs(ts) - _epoch_secs(announced_at) < NEW_IPO_DAYS * 86400:
            alerts.append(
                {
                    "id": f"new_{ipo_id}",
                    "type": "new_ipo",
                    "severity": "info",
                    "ipo_id": ipo_id,
                    "ipo_name": name,
                    "category": cat,
                    "title": f"New IPO: {heading}",
                    "body": _new_ipo_body(ipo),
                    "detected_at": announced_at,
                    "action": "open_detail",
                }
            )

        anchor = (ipo.get("profile") or {}).get("anchor") or {}
        anchor_at = (push_log or {}).get(f"anchor_list_{ipo_id}")
        if anchor_at and st in ("upcoming", "open"):
            alerts.append(
                {
                    "id": f"anchor_{ipo_id}",
                    "type": "anchor_list",
                    "severity": "info",
                    "ipo_id": ipo_id,
                    "ipo_name": name,
                    "category": cat,
                    "title": heading,
                    "body": f"Anchor list is out. {anchor_body(anchor)}.",
                    "detected_at": anchor_at,
                    "action": "open_detail",
                }
            )

        read_at = (push_log or {}).get(f"ai_ready_{ipo_id}")
        if read_at and st in ("upcoming", "open") and ai_ready(ipo):
            alerts.append(
                {
                    "id": f"ai_{ipo_id}",
                    "type": "ai_ready",
                    "severity": "info",
                    "ipo_id": ipo_id,
                    "ipo_name": name,
                    "category": cat,
                    "title": f"AI has read the prospectus: {heading}",
                    "body": ai_ready_body(ipo),
                    "detected_at": read_at,
                    "action": "open_detail",
                }
            )

        # A listed IPO counts only if we pushed it: the GMP report also carries weeks-old listed IPOs.
        pushed_at = (push_log or {}).get(f"allotment_live_{ipo_id}")
        told = bool(pushed_at) and _epoch_secs(ts) - _epoch_secs(pushed_at) < LISTED_DAYS * 86400
        if ipo.get("allotment_live") is True and (st in ("allotment_out", "allotment_pending") or (st == "listed" and told)):
            detected_at = pushed_at or ipo.get("detected_at") or ts
            alerts.append(
                {
                    "id": f"allot_{ipo_id}",
                    "type": "allotment_out",
                    "severity": "high",
                    "ipo_id": ipo_id,
                    "ipo_name": name,
                    "category": cat,
                    "title": heading,
                    "body": "Allotment is out. Tap to check all your PANs.",
                    "detected_at": detected_at,
                    "event_date": dates.get("allotment"),
                    "action": "open_queue",
                }
            )

    priority = {
        "important_update": -1,
        "allotment_out": 0,
        "last_day": 1,
        "new_ipo": 2,
        "ai_ready": 3,
        "anchor_list": 4,
        "market_flows": 5,
    }

    # A notification keeps the time it was first seen: later runs must not make it look new again.
    first_seen = {
        a.get("id"): a.get("detected_at")
        for a in (previous_alerts or {}).get("alerts", [])
        if isinstance(a, dict) and a.get("detected_at")
    }
    # One that was pushed already carries the push's own time, which also survives a run that missed the IPO.
    for a in alerts:
        if first_seen.get(a["id"]) and not (a["type"] == "allotment_out" and (push_log or {}).get(f"allotment_live_{a['ipo_id']}")):
            a["detected_at"] = first_seen[a["id"]]

    # Sort newest alerts at the top (minute-bucketed descending timestamp),
    # breaking same-batch ties by priority (Important > Allotment Out > FII/DII).
    alerts.sort(
        key=lambda a: (
            -int(_epoch_secs(a.get("detected_at")) // 60),
            priority.get(a.get("type", ""), 9),
            -_epoch_secs(a.get("detected_at")),
        )
    )

    return {
        "schema_version": 1,
        "generated_at": ts,
        "alerts": alerts,
    }


def validate_alerts_payload(data: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("alerts"), list):
        return ["alerts payload must be an object with an 'alerts' list"]
    for idx, item in enumerate(data["alerts"]):
        if not isinstance(item, dict) or not item.get("id") or not item.get("title"):
            errors.append(f"Alert[{idx}] missing id or title")
        if item.get("type") not in (
            "allotment_out",
            "important_update",
            "market_flows",
            "new_ipo",
            "anchor_list",
            "last_day",
            "ai_ready",
        ):
            errors.append(f"Alert[{idx}] unknown type: {item.get('type')}")
    return errors
