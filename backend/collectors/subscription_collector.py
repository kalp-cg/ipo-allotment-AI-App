"""Category-wise, day-by-day IPO subscription (QIB / NII / Retail).

The aggregator's subscription page for each IPO (robots.txt allows it; fetched politely) has
a day-wise table refreshed while bidding is open. Open IPOs are read every run; a closed IPO
is read once more so its final numbers are kept. Unofficial; labelled as such.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .base import FetchResult, make_source
from .ipo_profile import _next_text, _text

IST = timezone(timedelta(hours=5, minutes=30))
PER_RUN = 20
FINAL_AFTER_HOUR = 19  # IST on the close date: the exchanges' last numbers are in by then
SOURCE_NAME = "InvestorGain subscription (unofficial)"
_COLUMNS = {"QIB": "qib", "NII": "nii", "S-NII": "snii", "B-NII": "bnii", "RII": "retail", "EMP": "employee", "Total": "total"}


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
            m = re.match(r"([\d.]+)x", cell)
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


def attach_subscriptions(
    ipos: list[dict[str, Any]],
    fetch_page: Callable[[str], FetchResult],
    previous_by_id: dict[str, dict[str, Any]],
    errors: list[str],
    ts: str,
) -> None:
    budget = PER_RUN
    now = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(IST)
    for ipo in sorted(ipos, key=lambda i: (i.get("dates") or {}).get("close") or "9999"):  # closing soonest first
        prev = previous_by_id.get(ipo["id"], {})
        if prev.get("day_wise_subscription") and not ipo.get("day_wise_subscription"):
            ipo["day_wise_subscription"] = prev["day_wise_subscription"]
            ipo["subscription_final"] = prev.get("subscription_final", False)
            if prev.get("subscription_detail"):
                ipo["subscription_detail"] = prev["subscription_detail"]
            last = prev["day_wise_subscription"][-1]
            sub = ipo.setdefault("subscription", {})
            for k in ("retail", "nii", "qib"):
                if k in last and not sub.get(k):
                    sub[k] = last[k]
        due = ipo.get("status") == "open" or (
            ipo.get("status") == "allotment_pending" and not ipo.get("subscription_final")
        )
        url = subscription_url(ipo.get("aggregator_url"))
        if not due or not url or budget <= 0:
            continue
        budget -= 1
        res = fetch_page(url)
        days = parse_day_wise(res.text) if res.ok else []
        if not days:
            if not res.ok:
                errors.append(f"Subscription {ipo['id']}: {res.error}")
            continue
        last = days[-1]
        ipo["day_wise_subscription"] = days
        if detail := parse_bid_table(res.text):
            ipo["subscription_detail"] = detail
        ipo["subscription"] = {
            **ipo.get("subscription", {}),
            **{k: last[k] for k in ("retail", "nii", "qib", "total") if k in last},
        }
        ipo.setdefault("sources", {})["subscription"] = make_source(SOURCE_NAME, False, ts)
        close = (ipo.get("dates") or {}).get("close", "")[:10]
        ipo["subscription_final"] = ipo.get("status") != "open" and (
            now.date().isoformat() > close or now.hour >= FINAL_AFTER_HOUR
        )
