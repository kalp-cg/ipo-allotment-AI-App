"""Daily FII / DII cash-market flows (provisional), for the 6 PM "who bought, who sold" alert.

The exchanges publish provisional FII/DII cash figures after the close, usually by about
6 PM IST. NSE serves them only through an internal API, so we read a public page that
republishes them (robots.txt allows it; fetched politely) and label it unofficial.
Checked only on weekday evenings until today's row appears, at most every CHECK_EVERY.
"""

from __future__ import annotations

import html
import json
import os
import re
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .base import (
    DEFAULT_USER_AGENT,
    DomainRateLimiter,
    RobotsChecker,
    make_source,
    polite_fetch,
    utc_now_iso,
)
from .gmp_collector import _num, _text

# Tried in order until one has today's row (Trendlyne gives full Buy/Sell; NiftyTrader is Net-only).
SOURCES = (
    ("5paisa", "https://www.5paisa.com/share-market-today/fii-dii"),
    ("Groww", "https://groww.in/fii-dii-data"),
    ("Trendlyne", "https://trendlyne.com/macro-data/fii-dii/latest/cash-pastmonth/"),
    # On 8 Dec 2026 this had the day's figures at 6:22 PM when neither of the above did. Net only.
    ("NiftyTrader", "https://www.niftytrader.in/fii-dii-activity"),
)
UPSTOX_FII_URL = "https://api.upstox.com/v2/market/fii?data_type=NSE_EQ%7CCASH&interval=1D"
UPSTOX_DII_URL = "https://api.upstox.com/v2/market/dii?data_type=NSE_EQ%7CCASH&interval=1D"
CRORE = 10_000_000.0
IST = timezone(timedelta(hours=5, minutes=30))
PUBLISH_AFTER = (16, 30)  # IST: no point asking earlier
EVENING_PEAK = ((17, 50), (18, 46))  # aligned with watch_now.FLOWS_WINDOW + CI startup buffer
PEAK_CHECK_EVERY = timedelta(seconds=20)
CHECK_EVERY = timedelta(minutes=4)  # off-peak cooldown (and Buy/Sell backfill cadence)
BACKFILL_UNTIL = (21, 0)
KEEP_DAYS = 30
_TRENDLYNE_DATA = re.compile(r'data-jsondata=(?:"([^"]+)"|\'([^\']+)\')', re.S)
_TRENDLYNE_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _has_buy_sell(row: dict[str, Any] | None) -> bool:
    if not isinstance(row, dict):
        return False
    return all(
        isinstance((row.get(side) or {}).get(field), (int, float))
        for side in ("fii", "dii")
        for field in ("buy", "sell", "net")
    )


def _in_evening_peak(now: datetime) -> bool:
    ist = now.astimezone(IST)
    return ist.weekday() < 5 and EVENING_PEAK[0] <= (ist.hour, ist.minute) <= EVENING_PEAK[1]


def _trendlyne_days(page: str) -> list[dict[str, Any]]:
    """Trendlyne's Daily Cash data-jsondata block (strict headers + weekly rollup markers exclude Debt/F&O/Monthly)."""
    expected_headers = (
        "date",
        "fii gross purchase",
        "fii gross sales",
        "fii net purchase / sales",
        "dii net purchase / sales",
        "dii gross sales",
        "dii gross purchase",
    )
    for match in _TRENDLYNE_DATA.finditer(page):
        raw_json = html.unescape(match.group(1) or match.group(2) or "")
        try:
            block = json.loads(raw_json)
        except ValueError:
            continue
        headers = [str(h).strip().lower() for h in (block.get("headers") or [])]
        rows = block.get("data") or []
        if tuple(headers[:7]) != expected_headers or not isinstance(rows, list):
            continue
        # Only the Daily Cash table starts with summary buckets like "Last 1 Week" / "Last 2 Weeks".
        if not any(isinstance(r, list) and r and "week" in str(r[0]).lower() for r in rows[:5]):
            continue
        days: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, list) or len(row) < 7:
                continue
            day = str(row[0]).strip()
            if not _TRENDLYNE_DATE.match(day) or day in seen:
                continue
            try:
                f_buy, f_sell, f_net, d_net, d_sell, d_buy = (float(row[i]) for i in range(1, 7))
            except (TypeError, ValueError):
                continue
            if min(f_buy, f_sell, d_buy, d_sell) < 0 or not (f_buy or f_sell or d_buy or d_sell):
                continue
            if abs((f_buy - f_sell) - f_net) >= 5.0 or abs((d_buy - d_sell) - d_net) >= 5.0:
                continue
            seen.add(day)
            days.append({
                "date": day,
                "fii": {"buy": f_buy, "sell": f_sell, "net": f_net},
                "dii": {"buy": d_buy, "sell": d_sell, "net": d_net},
            })
        if days:
            return days
    return []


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
    days = days or _trendlyne_days(page) or _niftytrader_days(page)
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


def _fetch_json(url: str, headers: dict[str, str], timeout: float = 10.0) -> dict[str, Any]:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _parse_upstox_series(payload: Any) -> dict[str, dict[str, float]]:
    if not isinstance(payload, dict) or payload.get("status") != "success":
        return {}
    data = payload.get("data")
    if not isinstance(data, dict):
        return {}
    raw_rows = data.get("NSE_EQ|CASH")
    if raw_rows is None and len(data) == 1:
        raw_rows = next(iter(data.values()))
    if not isinstance(raw_rows, list):
        return {}
    by_day: dict[str, dict[str, float]] = {}
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        ts_ms = row.get("timestamp")
        buy_inr, sell_inr = row.get("buy_value"), row.get("sell_value")
        if not isinstance(ts_ms, (int, float)) or not isinstance(buy_inr, (int, float)) or not isinstance(sell_inr, (int, float)):
            continue
        if buy_inr <= 0 and sell_inr <= 0:
            continue
        day = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).astimezone(IST).date().isoformat()
        buy = round(float(buy_inr) / CRORE, 2)
        sell = round(float(sell_inr) / CRORE, 2)
        by_day[day] = {"buy": buy, "sell": sell, "net": round(buy - sell, 2)}
    return by_day


def _upstox_days(
    token: str,
    limiter: DomainRateLimiter,
    fetch_json: Callable[[str, dict[str, str]], dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": DEFAULT_USER_AGENT,
    }
    reader = fetch_json or _fetch_json
    try:
        limiter.wait(UPSTOX_FII_URL)
        fii_map = _parse_upstox_series(reader(UPSTOX_FII_URL, headers))
        limiter.wait(UPSTOX_DII_URL)
        dii_map = _parse_upstox_series(reader(UPSTOX_DII_URL, headers))
    except Exception as exc:
        return [], f"FII/DII Upstox: {exc}"
    common_days = sorted(set(fii_map) & set(dii_map), reverse=True)
    if not common_days:
        return [], "FII/DII Upstox: no matching cash rows"
    return [{"date": d, "fii": fii_map[d], "dii": dii_map[d]} for d in common_days], None


def _merge_days(previous_days: list[dict[str, Any]], incoming_days: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merges incoming rows into history without letting net-only sources strip historical buy/sell."""
    by_date: dict[str, dict[str, Any]] = {
        d["date"]: d for d in previous_days if isinstance(d, dict) and d.get("date")
    }
    for row in incoming_days:
        day = row.get("date")
        if not day:
            continue
        old = by_date.get(day)
        if old is None or _has_buy_sell(row) or not _has_buy_sell(old):
            by_date[day] = row
    return sorted(by_date.values(), key=lambda d: d["date"], reverse=True)[:KEEP_DAYS]


def _due(previous: dict[str, Any] | None, now: datetime) -> bool:
    if not previous or not previous.get("days"):
        return True
    ist = now.astimezone(IST)
    if ist.weekday() >= 5 or (ist.hour, ist.minute) < PUBLISH_AFTER:
        return False
    latest = previous["days"][0]
    today = ist.date().isoformat()
    if latest.get("date") == today:
        if _has_buy_sell(latest) or (ist.hour, ist.minute) >= BACKFILL_UNTIL:
            return False  # today's full figures are in (or backfill window passed)
        cooldown = CHECK_EVERY
    else:
        cooldown = PEAK_CHECK_EVERY if _in_evening_peak(now) else CHECK_EVERY
    checked = previous.get("checked_at") or ""
    try:
        return now - datetime.fromisoformat(checked.replace("Z", "+00:00")) >= cooldown
    except ValueError:
        return True


def collect_flows(
    previous: dict[str, Any] | None,
    use_live_network: bool,
    robots: RobotsChecker | None = None,
    limiter: DomainRateLimiter | None = None,
    now_utc: datetime | None = None,
    upstox_token: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Returns (market_flows payload, status). Keeps the previous payload when not due or on failure."""
    now = now_utc or datetime.now(timezone.utc)
    ts = utc_now_iso(now)
    previous = previous if isinstance(previous, dict) and isinstance(previous.get("days"), list) else None
    empty = {"schema_version": 1, "generated_at": ts, "days": []}
    if not use_live_network or not _due(previous, now):
        return previous or empty, {"ok": True, "skipped": "not due"}
    robots, limiter = robots or RobotsChecker(), limiter or DomainRateLimiter()
    today = now.astimezone(IST).date().isoformat()
    prev_days = (previous or {}).get("days") or []
    prev_top = prev_days[0] if prev_days else {}
    known = prev_top.get("date", "")
    need_buy_sell_only = known == today and not _has_buy_sell(prev_top)

    days: list[dict[str, Any]] = []
    source, errors = "", []

    token = (os.environ.get("UPSTOX_ANALYTICS_TOKEN", "") if upstox_token is None else upstox_token).strip()
    if token:
        up_rows, up_err = _upstox_days(token, limiter)
        up_rows = [d for d in up_rows if d["date"] <= today]
        if up_err:
            errors.append(up_err)
        elif up_rows and up_rows[0]["date"] >= known:
            days, source = up_rows, "Upstox API"

    if not (days and days[0]["date"] == today and _has_buy_sell(days[0])):
        for name, url in SOURCES:
            if need_buy_sell_only and name == "NiftyTrader":
                continue  # NiftyTrader has net only; cannot supply missing buy/sell
            res = polite_fetch(url, robots, limiter, timeout=20.0)
            found = [d for d in parse_flows(res.text) if d["date"] <= today] if res.ok else []
            if not found:
                errors.append(f"FII/DII {name}: {res.error or 'no rows parsed'}")
                continue
            if need_buy_sell_only and not (found[0]["date"] == today and _has_buy_sell(found[0])):
                continue
            if not days or found[0]["date"] > days[0]["date"] or (
                found[0]["date"] == days[0]["date"] and _has_buy_sell(found[0]) and not _has_buy_sell(days[0])
            ):
                days, source = found, name
            if days and days[0]["date"] == today and _has_buy_sell(days[0]):
                break

    if need_buy_sell_only and not (days and days[0]["date"] == today and _has_buy_sell(days[0])):
        return dict(previous or empty, checked_at=ts), {"ok": True, "skipped": "waiting for buy/sell", "warnings": errors}
    if not days or days[0]["date"] < known:  # nothing, or older than what is already published
        return dict(previous or empty, checked_at=ts), {"ok": False, "errors": errors or ["FII/DII: only older rows"]}

    merged_days = _merge_days(prev_days, days)
    is_official = source == "Upstox API"
    label = f"{source} FII/DII cash data (NSE/BSE official provisional)" if is_official else f"{source} FII/DII data (unofficial, exchange provisional figures)"
    payload = {
        "schema_version": 1,
        "generated_at": ts,
        "checked_at": ts,
        "days": merged_days,
        "sources": {"flows": make_source(label, is_official, ts)},
    }
    return payload, {"ok": True, "latest": merged_days[0]["date"], "last_success_at": ts, "warnings": errors}


def validate_flows_payload(data: Any) -> list[str]:
    if not isinstance(data, dict) or not isinstance(data.get("days"), list):
        return ["market_flows: missing days list"]
    return [
        f"market_flows[{i}]: bad row"
        for i, d in enumerate(data["days"])
        if not isinstance(d, dict) or not d.get("date") or "net" not in (d.get("fii") or {}) or "net" not in (d.get("dii") or {})
    ]
