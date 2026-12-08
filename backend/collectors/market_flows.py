"""Daily FII / DII cash-market flows (provisional), for the 6 PM "who bought, who sold" alert.

The exchanges publish provisional FII/DII cash figures after the close, usually by about
6 PM IST. NSE serves them only through an internal API, so we read a public page that
republishes them (robots.txt allows it; fetched politely) and label it unofficial.
Checked only on weekdays after the close until today's row appears, at most every CHECK_EVERY.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from .base import DomainRateLimiter, RobotsChecker, make_source, polite_fetch, utc_now_iso
from .gmp_collector import _num, _text

# Tried in order until one has today's row (on 7 Dec 2026 5paisa had it well before Groww).
SOURCES = (
    ("5paisa", "https://www.5paisa.com/share-market-today/fii-dii"),
    ("Groww", "https://groww.in/fii-dii-data"),
    # On 8 Dec 2026 this had the day's figures at 6:22 PM when neither of the above did. Net only.
    ("NiftyTrader", "https://www.niftytrader.in/fii-dii-activity"),
)
IST = timezone(timedelta(hours=5, minutes=30))
PUBLISH_AFTER = (16, 30)  # IST: no point asking earlier
CHECK_EVERY = timedelta(minutes=4)  # every run: they are about 5 minutes apart
KEEP_DAYS = 30


def parse_flows(page: str) -> list[dict[str, Any]]:
    """Rows of: date | FII buy | FII sell | FII net | DII buy | DII sell | DII net (₹ Cr)."""
    days = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        cells = [_text(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
        if len(cells) != 7:
            continue
        try:
            day = datetime.strptime(cells[0], "%d %b %Y").date().isoformat()
        except ValueError:
            continue
        nums = [_num(c) for c in cells[1:]]
        if any(n is None for n in nums):
            continue
        days.append({
            "date": day,
            "fii": {"buy": nums[0], "sell": nums[1], "net": nums[2]},
            "dii": {"buy": nums[3], "sell": nums[4], "net": nums[5]},
        })
    days = days or _niftytrader_days(page)
    return sorted(days, key=lambda d: d["date"], reverse=True)


def _niftytrader_days(page: str) -> list[dict[str, Any]]:
    """NiftyTrader's daily series (JSON inside the page): net figures only."""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    try:
        series = json.loads(m[1])["props"]["pageProps"]["series"] if m else []
        rows = [(r["created_at"][:10], float(r["fii_net_value"]), float(r["dii_net_value"])) for r in series]
    except (ValueError, KeyError, TypeError):
        return []
    # A row that is zero or repeats the day before is a placeholder, not that day's figures.
    return [
        {"date": day, "fii": {"net": fii}, "dii": {"net": dii}}
        for before, (day, fii, dii) in zip([None, *rows], rows)
        if (fii or dii) and (before is None or before[1:] != (fii, dii))
    ]


def _due(previous: dict[str, Any] | None, now: datetime) -> bool:
    if not previous or not previous.get("days"):
        return True
    ist = now.astimezone(IST)
    if ist.weekday() >= 5 or (ist.hour, ist.minute) < PUBLISH_AFTER:
        return False
    if previous["days"][0]["date"] == ist.date().isoformat():
        return False  # today's figures are in
    checked = previous.get("checked_at") or ""
    try:
        return now - datetime.fromisoformat(checked.replace("Z", "+00:00")) >= CHECK_EVERY
    except ValueError:
        return True


def collect_flows(
    previous: dict[str, Any] | None,
    use_live_network: bool,
    robots: RobotsChecker | None = None,
    limiter: DomainRateLimiter | None = None,
    now_utc: datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Returns (market_flows payload, status). Keeps the previous payload when not due or on failure."""
    now = now_utc or datetime.now(timezone.utc)
    ts = utc_now_iso()
    previous = previous if isinstance(previous, dict) and isinstance(previous.get("days"), list) else None
    empty = {"schema_version": 1, "generated_at": ts, "days": []}
    if not use_live_network or not _due(previous, now):
        return previous or empty, {"ok": True, "skipped": "not due"}
    robots, limiter = robots or RobotsChecker(), limiter or DomainRateLimiter()
    today = now.astimezone(IST).date().isoformat()
    days: list[dict[str, Any]] = []
    source, errors = "", []
    for name, url in SOURCES:
        res = polite_fetch(url, robots, limiter, timeout=20.0)
        found = [d for d in parse_flows(res.text) if d["date"] <= today] if res.ok else []
        if not found:
            errors.append(f"FII/DII {name}: {res.error or 'no rows parsed'}")
        elif not days or found[0]["date"] > days[0]["date"]:
            days, source = found, name
        if days and days[0]["date"] == today:
            break
    known = ((previous or {}).get("days") or [{}])[0].get("date", "")
    if not days or days[0]["date"] < known:  # nothing, or older than what is already published
        return dict(previous or empty, checked_at=ts), {"ok": False, "errors": errors or ["FII/DII: only older rows"]}
    payload = {
        "schema_version": 1,
        "generated_at": ts,
        "checked_at": ts,
        "days": days[:KEEP_DAYS],
        "sources": {"flows": make_source(f"{source} FII/DII data (unofficial, exchange provisional figures)", False, ts)},
    }
    return payload, {"ok": True, "latest": days[0]["date"], "last_success_at": ts, "warnings": errors}


def validate_flows_payload(data: Any) -> list[str]:
    if not isinstance(data, dict) or not isinstance(data.get("days"), list):
        return ["market_flows: missing days list"]
    return [
        f"market_flows[{i}]: bad row"
        for i, d in enumerate(data["days"])
        if not isinstance(d, dict) or not d.get("date") or "net" not in (d.get("fii") or {}) or "net" not in (d.get("dii") or {})
    ]
