"""Firebase Cloud Messaging pushes for lifecycle changes the pipeline detects.

Events come from comparing newly published data with the previous copy, and data/push_log.json
remembers what was sent, so nothing is pushed twice even if a source flips back and forth.
Topics match the app's five notification settings (one Android channel each):
  * allotment_all    Allotment out
  * important        Important updates       (hand-written in backend/announcements.json)
  * market_flows     FII / DII daily cash    (around 6 PM IST)
  * new_ipo          New IPO announced
  * anchor_list      Anchor list published
Pushes carry no personal data (the server never has PANs). The app then checks the user's own
PANs on the phone. Sample IPOs never notify.

Configured by FCM_SERVICE_ACCOUNT_JSON (a Firebase service-account key, as a GitHub secret);
without it this module only reports what it would have sent.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, Callable

from .gmp_collector import normalize_name

ALL_ALLOTMENTS_TOPIC = "allotment_all"
IMPORTANT_TOPIC = "important"
FLOWS_TOPIC = "market_flows"
NEW_IPO_TOPIC = "new_ipo"
ANCHOR_TOPIC = "anchor_list"
# Android notification channel per type; the app creates the same ids.
CHANNELS = {
    "allotment_live": "allotment_out",
    "important_update": "important_updates",
    "market_flows": "market_flows",
    "new_ipo": "new_ipo",
    "anchor_list": "anchor_list",
}
Sender = Callable[[dict[str, Any]], None]


def detect_events(previous: dict[str, Any], current: dict[str, Any]) -> list[dict[str, Any]]:
    before = {i["id"]: i for i in previous.get("ipos", []) if isinstance(i, dict) and i.get("id")}
    ids = {i["id"] for i in current.get("ipos", [])}
    replaced = {normalize_name(str(n)) for i in before.values() if i["id"] not in ids
                for n in [i.get("name") or "", *(i.get("aliases") or [])]}
    events = []
    for ipo in current.get("ipos", []):
        if ipo.get("data_origin") == "sample":
            continue
        old = before.get(ipo["id"])
        name = ipo.get("name", "IPO")
        if old is None:
            # First sighting of an issue that is still ahead: a new IPO. (An empty previous
            # file means a first run, not a dozen new IPOs.)
            # One we had under another name is not new either.
            renamed = any(normalize_name(str(n)) in replaced for n in [name, *(ipo.get("aliases") or [])])
            if before and not renamed and ipo.get("status") in ("upcoming", "open"):
                events.append({
                    "type": "new_ipo",
                    "ipo_id": ipo["id"],
                    "topics": [NEW_IPO_TOPIC],
                    "title": f"New IPO: {name}",
                    "body": _new_ipo_body(ipo),
                })
            continue
        anchor, old_anchor = _anchor(ipo), _anchor(old)
        # Seen waiting first: an IPO page read for the first time is not news.
        if (anchor.get("published") or ipo.get("anchor_file")) and old_anchor.get("date") \
                and not (old_anchor.get("published") or old.get("anchor_file")) and ipo.get("status") in ("upcoming", "open"):
            events.append({
                "type": "anchor_list",
                "ipo_id": ipo["id"],
                "topics": [ANCHOR_TOPIC],
                "title": f"Anchor list out: {name}",
                "body": anchor_body(anchor),
            })
        if ipo.get("allotment_live") and not old.get("allotment_live"):
            events.append({
                "type": "allotment_live",
                "ipo_id": ipo["id"],
                # Not ipo_<id>: phones never leave that topic, so it reached people who switched alerts off.
                "topics": [ALL_ALLOTMENTS_TOPIC],
                "title": f"Allotment out: {name}",
                "body": "Tap to check every saved PAN in one go.",
            })
    return events


def _money(v: float) -> str:
    return f"₹{abs(v):,.0f} Cr"


def _anchor(ipo: dict[str, Any]) -> dict[str, Any]:
    return (ipo.get("profile") or {}).get("anchor") or {}


def anchor_body(anchor: dict[str, Any]) -> str:
    if not anchor.get("published"):  # the exchange's file is out; names and amounts follow
        return "The official list is on this IPO's page"
    n = anchor.get("investors") or 0
    who = f" · {n} investor{'' if n == 1 else 's'}" if n else ""
    return f"₹{anchor['amount_cr']:,.2f} Cr at ₹{anchor['price']:g} a share{who}"


def _new_ipo_body(ipo: dict[str, Any]) -> str:
    dates = ipo.get("dates") or {}
    cat = "SME" if ipo.get("category") == "sme" else "Mainboard"
    parts = [cat]
    if ipo.get("price_max"):
        parts.append(f"Price ₹{ipo['price_max']:g}")
    if dates.get("open"):
        parts.append(f"opens {datetime.fromisoformat(dates['open'][:10]).strftime('%d %b')}")
    return " · ".join(parts)


def flows_event(previous: dict[str, Any] | None, current: dict[str, Any]) -> list[dict[str, Any]]:
    """Once per trading day, when a newer FII/DII row is published."""
    days = current.get("days") or []
    before = (previous or {}).get("days") or []
    if not days or not before or days[0]["date"] <= before[0]["date"]:
        return []
    d = days[0]
    fii_net, dii_net = d["fii"]["net"], d["dii"]["net"]
    combined = round(fii_net + dii_net, 2)
    sign = "+" if combined >= 0 else "−"
    def side(label: str, net: float) -> str:
        return f"{label} {'bought' if net >= 0 else 'sold'} {_money(net)}"
    return [{
        "type": "market_flows",
        "ipo_id": "",
        "id": d["date"],
        "topics": [FLOWS_TOPIC],
        "title": f"FII / DII today ({datetime.fromisoformat(d['date']).strftime('%d %b')})",
        "body": f"🌍 {side('FII', fii_net)} · 🇮🇳 {side('DII', dii_net)} · Net {sign}{_money(combined)}",
    }]


def announcement_events(previous_alerts: dict[str, Any] | None, announcements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each hand-written announcement is pushed once: when its id first appears in alerts.json."""
    seen = {a.get("id") for a in (previous_alerts or {}).get("alerts", [])}
    return [
        {
            "type": "important_update",
            "ipo_id": a.get("ipo_id") or "",
            "id": a["id"],
            "topics": [IMPORTANT_TOPIC],
            "title": a["title"],
            "body": a["body"],
        }
        for a in announcements
        if f"important_{a['id']}" not in seen
    ]


def fcm_sender() -> Sender | None:
    raw = os.environ.get("FCM_SERVICE_ACCOUNT_JSON")
    if not raw:
        return None
    try:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account
    except ImportError:
        return None
    info = json.loads(raw)
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/firebase.messaging"]
    )
    session = AuthorizedSession(creds)
    url = f"https://fcm.googleapis.com/v1/projects/{info['project_id']}/messages:send"

    def send(message: dict[str, Any]) -> None:
        resp = session.post(url, json={"message": message}, timeout=15)
        if resp.status_code >= 300:
            raise RuntimeError(f"FCM {resp.status_code}: {resp.text[:160]}")

    return send


def event_key(event: dict[str, Any]) -> str:
    return f"{event['type']}_{event.get('id') or event['ipo_id']}"


def build_message(event: dict[str, Any]) -> dict[str, Any]:
    """One message per event: a phone subscribed to several of its topics still gets it once."""
    topics = event["topics"]
    target = {"topic": topics[0]} if len(topics) == 1 else {"condition": " || ".join(f"'{t}' in topics" for t in topics)}
    return {
        **target,
        "notification": {"title": event["title"], "body": event["body"]},
        "data": {"type": event["type"], "ipo_id": event["ipo_id"]},
        "android": {
            "priority": "high",
            "notification": {"channel_id": CHANNELS[event["type"]], "tag": event_key(event)},
        },
    }


def build_wake_message(event: dict[str, Any]) -> dict[str, Any]:
    """High-priority data-only wake push for allotment_live so Android runs onBackgroundMessage."""
    topics = event["topics"]
    target = {"topic": topics[0]} if len(topics) == 1 else {"condition": " || ".join(f"'{t}' in topics" for t in topics)}
    return {
        **target,
        "data": {"type": "allotment_check", "ipo_id": event["ipo_id"]},
        "android": {"priority": "high"},
    }


def push_events(
    events: list[dict[str, Any]],
    sender: Sender | None,
    log: dict[str, str],
    ts: str,
    include_wake: bool = False,
    delivery_details: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Sends events not in `log` (event key -> when sent) and adds each one sent to it.

    An event is only detected once, so one that could not be sent is returned under "retry" for the
    next run to try again, until the end of the (UTC) day: late news is worse than none.
    """
    sent, errors, retry = 0, [], []
    events = list({event_key(e): e for e in events
                   if event_key(e) not in log and e.get("since", ts)[:10] == ts[:10]}.values())
    for event in events:
        key = event_key(event)
        if sender is None:
            if delivery_details is not None:
                delivery_details[key] = {"status": "dry_run", "wake_sent": False, "error": None, "event": event}
            continue
        try:
            sender(build_message(event))
            sent += 1
            log[key] = ts
            wake_ok = False
            wake_err: str | None = None
            if include_wake and event.get("type") == "allotment_live":
                try:
                    sender(build_wake_message(event))
                    wake_ok = True
                except Exception as exc:
                    wake_err = str(exc)[:200]
                    errors.append(wake_err)
            if delivery_details is not None:
                delivery_details[key] = {
                    "status": "sent",
                    "pushed_at": ts,
                    "wake_sent": wake_ok,
                    "error": wake_err,
                    "event": event,
                }
        except Exception as exc:
            err_msg = str(exc)[:200]
            errors.append(err_msg)
            retry.append({"since": ts, **event})
            if delivery_details is not None:
                delivery_details[key] = {"status": "failed", "wake_sent": False, "error": err_msg, "event": event}
    return {"configured": sender is not None, "events": len(events), "sent": sent, "errors": errors,
            **({"retry": retry} if retry else {})}
