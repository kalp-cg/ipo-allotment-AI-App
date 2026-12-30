"""Category-wise, day-by-day IPO subscription (QIB / NII / Retail).

Reads InvestorGain's day-wise table plus Groww's consolidated subscription endpoint
(`robots.txt` allowed; fetched politely) and keeps whichever snapshot has the fresher
exchange timestamp. Unofficial; labelled as such.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .base import FetchResult, make_source
from .ipo_profile import _next_text, _text
from .ipo_registrar_sync import _registrar_tokens, _score_registrar_match

IST = timezone(timedelta(hours=5, minutes=30))
PER_RUN = 20
REPAIRS_PER_RUN = 5  # finished IPOs whose bids were lost: read again, at most once a day each
GROWW_LEAD = timedelta(minutes=45)  # Groww has no shares or demand, so it replaces InvestorGain only when that is this far behind
FINAL_AFTER_HOUR = 19  # IST on the close date: the exchanges' last numbers are in by then
SOURCE_NAME = "InvestorGain subscription (unofficial)"
GROWW_IPO_URL = "https://groww.in/ipo"
GROWW_SOURCE_NAME = "Groww subscription (unofficial)"
_COLUMNS = {"QIB": "qib", "NII": "nii", "S-NII": "snii", "B-NII": "bnii", "RII": "retail", "EMP": "employee", "Total": "total"}
_GROWW_CATS = {"QIB": "qib", "NII": "nii", "RETAIL": "retail", "EMPLOYEES": "employee", "TOTAL": "total"}
_ORDINAL_DAY_RE = re.compile(r"^(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3})[A-Za-z]*\s+(\d{4})\s+(\d{1,2}):(\d{2})$")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def subscription_url(aggregator_url: str | None) -> str | None:
    if not aggregator_url or "/gmp/" not in aggregator_url:
        return None
    return aggregator_url.replace("/gmp/", "/subscription/", 1)


def parse_day_wise(page: str) -> list[dict[str, Any]]:
    """[{day, date, qib, nii, retail, total, ...}] from the page's day-wise bid table."""
    text = _next_text(page) or page
    table = re.search(r'<table class="bid-table">(.*?)</table>', text, re.S)
    if not table:
        return []
    heads = [_text(h) for h in re.findall(r"<th[^>]*>(.*?)</th>", table.group(1), re.S)]
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", table.group(1), re.S):
        cells = [_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if len(cells) != len(heads) or not cells or not cells[0].startswith("Day"):
            continue
        row: dict[str, Any] = {"day": cells[0], "date": cells[1]}
        for head, cell in zip(heads[2:], cells[2:]):
            m = re.match(r"([\d.]+)x", cell.replace(",", ""))
            if head in _COLUMNS and m:
                row[_COLUMNS[head]] = float(m.group(1))
        if "total" in row:
            rows.append(row)
    return rows


_BID_ROWS = {"QIB": "QIB", "NII": "HNI (total)", "-- Small NII": "HNI 2-10 lakh", "-- Big NII": "HNI 10 lakh+",
             "RII": "Retail", "Employee": "Employees", "Shareholder": "Shareholders", "Total": "Total"}


def parse_bid_table(page: str) -> list[dict[str, Any]]:
    """Shares offered and bid per category (anchor shares left out), in the app's subscription_detail shape."""
    text = _next_text(page) or page
    for table in re.findall(r"<table[^>]*>.*?</table>", text, re.S):
        rows = [[_text(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
                for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S)]
        if not any(r[:3] == ["Category", "Shares Offered", "Shares Bid"] for r in rows):
            continue
        out = []
        for r in rows:
            try:
                offered, bid, crore = (float(c.replace(",", "")) for c in r[1:4])
            except ValueError:
                continue
            if r[0] in _BID_ROWS and offered > 0:
                out.append({"category": _BID_ROWS[r[0]], "offered_shares": int(offered), "applied_shares": int(bid),
                            "times": round(bid / offered, 2), "demand_cr": crore})
        return out
    return []


def _next_data_props(page: str) -> dict[str, Any]:
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not m:
        return {}
    try:
        payload = json.loads(m.group(1))
    except (ValueError, TypeError):
        return {}
    props = payload.get("props")
    return props.get("pageProps") if isinstance(props, dict) and isinstance(props.get("pageProps"), dict) else {}


def _parse_investorgain_time(raw_date: str | None) -> datetime | None:
    if not raw_date:
        return None
    m = _ORDINAL_DAY_RE.match(raw_date.strip())
    if not m:
        return None
    mon_name = m.group(2).title()
    if mon_name not in _MONTHS:
        return None
    try:
        return datetime(
            int(m.group(3)), _MONTHS.index(mon_name) + 1, int(m.group(1)),
            int(m.group(4)), int(m.group(5)), tzinfo=IST,
        )
    except ValueError:
        return None


def _parse_groww_time(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=IST) if dt.tzinfo is None else dt.astimezone(IST)


def _format_subscription_stamp(dt: datetime) -> str:
    ist = dt.astimezone(IST)
    day = ist.day
    suffix = "th" if 11 <= day <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix} {_MONTHS[ist.month - 1]} {ist.year} {ist.hour:02d}:{ist.minute:02d}"


def parse_groww_index(page: str) -> list[dict[str, Any]]:
    """Extracts open and closed Groww IPO stubs with searchId, symbol, and overallSubscription."""
    pp = _next_data_props(page)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for bucket in ("openDataList", "closedDataList"):
        rows = pp.get(bucket)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("searchId") or "").strip()
            cname = str(row.get("companyName") or "").strip()
            if not sid or not cname or sid in seen:
                continue
            seen.add(sid)
            out.append({
                "searchId": sid,
                "symbol": str(row.get("symbol") or "").strip(),
                "companyName": cname,
                "isSme": bool(row.get("isSme")),
                "overallSubscription": row.get("overallSubscription"),
            })
    return out


def parse_groww_detail(page: str) -> dict[str, Any] | None:
    """Extracts Groww subscriptionUpdatedAt and category rates from an IPO detail page."""
    pp = _next_data_props(page)
    ipo_data = pp.get("ipoData")
    if not isinstance(ipo_data, dict):
        return None
    raw_rates = ipo_data.get("subscriptionRates")
    if not isinstance(raw_rates, list):
        return None
    rates: dict[str, float] = {}
    for entry in raw_rates:
        if not isinstance(entry, dict):
            continue
        key = _GROWW_CATS.get(str(entry.get("category") or "").strip().upper())
        val = entry.get("subscriptionRate")
        if key and isinstance(val, (int, float)) and val >= 0:
            rates[key] = round(float(val), 2)
    if not any(k in rates for k in ("qib", "nii", "retail", "total")):
        return None
    if "total" not in rates:
        return None
    return {
        "symbol": str(ipo_data.get("symbol") or "").strip(),
        "updated_at": _parse_groww_time(ipo_data.get("subscriptionUpdatedAt")),
        "rates": rates,
    }


def _match_groww_item(ipo: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    sym = str(ipo.get("symbol") or "").strip().upper()
    if sym:
        for row in rows:
            if str(row.get("symbol") or "").strip().upper() == sym:
                return row
    candidates = [str(ipo.get("name") or ""), *(str(a) for a in (ipo.get("aliases") or []) if len(str(a).strip()) >= 5)]
    best_score, best_row = 0, None
    for cand in candidates:
        cand_tokens = _registrar_tokens(cand)
        if not cand_tokens:
            continue
        for row in rows:
            score = _score_registrar_match(cand_tokens, _registrar_tokens(row["companyName"]))
            if score > best_score:
                best_score, best_row = score, row
    return best_row


def _from_groww(ipo: dict[str, Any]) -> bool:
    return ((ipo.get("sources") or {}).get("subscription") or {}).get("name") == GROWW_SOURCE_NAME


def _consistent(ipo: dict[str, Any]) -> bool:
    """The table of shares and demand must be from the same moment as the rates shown beside it."""
    days = ipo.get("day_wise_subscription") or []
    table = next((r["times"] for r in ipo.get("subscription_detail") or [] if r.get("category") == "Total"), None)
    total = days[-1].get("total") if days else None
    return table is None or total is None or abs(table - total) <= max(0.02, 0.02 * total)


def attach_subscriptions(
    ipos: list[dict[str, Any]],
    fetch_page: Callable[[str], FetchResult],
    previous_by_id: dict[str, dict[str, Any]],
    errors: list[str],
    ts: str,
    groww_fetch: Callable[[str], FetchResult] | None = None,
) -> None:
    budget, repairs = PER_RUN, REPAIRS_PER_RUN
    now = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(IST)
    groww_loaded = False
    groww_rows: list[dict[str, Any]] = []
    for ipo in sorted(ipos, key=lambda i: (i.get("dates") or {}).get("close") or "9999"):  # closing soonest first
        prev = previous_by_id.get(ipo["id"], {})
        if prev.get("aggregator_url") and not ipo.get("aggregator_url"):
            ipo["aggregator_url"] = prev["aggregator_url"]
        if prev.get("day_wise_subscription") and not ipo.get("day_wise_subscription"):
            ipo["day_wise_subscription"] = prev["day_wise_subscription"]
            ipo["subscription_final"] = bool(prev.get("subscription_final")) and _consistent(prev)
            if prev.get("subscription_detail"):
                ipo["subscription_detail"] = prev["subscription_detail"]
            last = prev["day_wise_subscription"][-1]
            sub = ipo.setdefault("subscription", {})
            restored_final = ipo["subscription_final"]
            # The list page also gives a total: never show it beside category rates from another moment.
            official = ((ipo.get("sources") or {}).get("subscription") or {}).get("official") is True
            for k in ("retail", "nii", "qib", "total"):
                if k in last and (restored_final or not official or not sub.get(k)):
                    sub[k] = last[k]
            prev_sub_src = (prev.get("sources") or {}).get("subscription")
            if isinstance(prev_sub_src, dict):
                sources = ipo.setdefault("sources", {})
                if restored_final or not official or not sources.get("subscription"):
                    sources["subscription"] = dict(prev_sub_src)
        if prev.get("symbol") and not ipo.get("symbol"):
            ipo["symbol"] = prev["symbol"]
        if prev.get("bids_retried_on"):
            ipo["bids_retried_on"] = prev["bids_retried_on"]
        due = ipo.get("status") == "open" or (
            ipo.get("status") == "allotment_pending" and not ipo.get("subscription_final")
        )
        url = subscription_url(ipo.get("aggregator_url"))
        repair = bool(
            url and repairs > 0 and ipo.get("status") in ("allotment_out", "listed")
            and not ipo.get("day_wise_subscription") and ipo.get("bids_retried_on") != ts[:10]
        )
        if repair:
            repairs -= 1
            budget += 1  # never at the cost of an open IPO
            ipo["bids_retried_on"] = ts[:10]
            due = True
        if not due or budget <= 0 or (not url and groww_fetch is None):
            continue
        budget -= 1

        days: list[dict[str, Any]] = []
        ig_dt: datetime | None = None
        if url:
            res = fetch_page(url)
            days = parse_day_wise(res.text) if res.ok else []
            if days:
                last = days[-1]
                ig_dt = _parse_investorgain_time(str(last.get("date") or ""))
                ipo["day_wise_subscription"] = days
                ipo["subscription_detail"] = parse_bid_table(res.text)
                ipo["subscription"] = {
                    **ipo.get("subscription", {}),
                    **{k: last[k] for k in ("retail", "nii", "qib", "total") if k in last},
                }
                ipo.setdefault("sources", {})["subscription"] = make_source(SOURCE_NAME, False, ts)
            elif not res.ok:
                errors.append(f"Subscription {ipo['id']}: {res.error}")

        updated = bool(days)
        if groww_fetch is not None and not repair:
            if not groww_loaded:
                groww_loaded = True
                g_idx = groww_fetch(GROWW_IPO_URL)
                if g_idx.ok:
                    groww_rows = parse_groww_index(g_idx.text)
                else:
                    errors.append(f"Subscription Groww index: {g_idx.error}")
            matched = _match_groww_item(ipo, groww_rows)
            if matched is not None:
                if matched.get("symbol") and not ipo.get("symbol"):
                    ipo["symbol"] = matched["symbol"]
                g_res = groww_fetch(f"{GROWW_IPO_URL}/{matched['searchId']}")
                g_detail = parse_groww_detail(g_res.text) if g_res.ok else None
                if g_detail is not None:
                    if g_detail.get("symbol") and not ipo.get("symbol"):
                        ipo["symbol"] = g_detail["symbol"]
                    g_dt = g_detail.get("updated_at")
                    known = ipo.get("day_wise_subscription") or []  # InvestorGain's, now or from an earlier run
                    known_dt = ig_dt or (_parse_investorgain_time(str(known[-1].get("date") or "")) if known else None)
                    from_groww = not days and _from_groww(ipo)
                    lead = timedelta(seconds=60) if from_groww else GROWW_LEAD
                    groww_newer = known_dt is None or (
                        g_dt is not None and (g_dt - known_dt > lead or g_dt.date() > known_dt.date())
                    )
                    if groww_newer:
                        rates = g_detail["rates"]
                        ipo["subscription"] = {
                            **ipo.get("subscription", {}),
                            **{k: rates[k] for k in ("retail", "nii", "qib", "total") if k in rates},
                        }
                        if g_dt is not None:
                            stamp = _format_subscription_stamp(g_dt)
                            existing_days = list(ipo.get("day_wise_subscription") or [])
                            if existing_days and (known_dt is None or known_dt.date() == g_dt.date()):
                                existing_days[-1] = {"day": existing_days[-1]["day"], "date": stamp, **rates}
                            else:
                                day_label = f"Day {len(existing_days) + 1}" if existing_days else "Latest"
                                existing_days.append({"day": day_label, "date": stamp, **rates})
                            ipo["day_wise_subscription"] = existing_days
                            src_at = g_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        else:
                            src_at = ts
                        ipo.setdefault("sources", {})["subscription"] = make_source(GROWW_SOURCE_NAME, False, src_at)
                        ipo.pop("subscription_detail", None)  # an older moment's shares and demand
                        updated = True

        if not _consistent(ipo):
            errors.append(f"Subscription {ipo['id']}: shares table does not match the rates, hidden")
            ipo.pop("subscription_detail", None)

        if updated:
            close = (ipo.get("dates") or {}).get("close", "")[:10]
            ipo["subscription_final"] = ipo.get("status") != "open" and (
                now.date().isoformat() > close or (now.hour >= FINAL_AFTER_HOUR and not _from_groww(ipo))
            )
