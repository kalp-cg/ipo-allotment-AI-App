"""Unofficial grey-market premium (GMP) collector.

Parses a public live IPO GMP report table (robots.txt allows it; fetched politely by
polite_fetch with a rate limit). Everything from here is labelled Unofficial: GMP is
rumour-grade data, and the aggregator's dates/prices are secondary to exchange data,
so they only fill gaps and never overwrite an official field.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .base import make_source

# Off since 25 Dec 2026: SEBI's advisory (PR 75/2026) asks that GMP not be published. The report is still
# read for the IPO list, dates, subscription and listing prices; its GMP is never published.
SHOW_GMP = False
GMP_REPORT_URL = "https://www.investorgain.com/report/ipo-gmp-live/331/"
GMP_SOURCE_NAME = "InvestorGain GMP (unofficial)"
# The backup: InvestorGain took GMP off its pages on 17 Dec 2026 (after SEBI's advisory of 23 Nov).
IPOMARKET_GMP_URL = "https://www.ipomarket.in/gmp"
IPOMARKET_SOURCE_NAME = "IPO Market GMP (unofficial)"
IST = timezone(timedelta(hours=5, minutes=30))
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
# CT = closing today. Dates decide upcoming/open/closed (effective_lifecycle_status); this is the fallback.
_STATUS = {"U": "upcoming", "O": "open", "CT": "open", "C": "allotment_pending"}
_HISTORY_CAP = 20


def decode_cf_email(hex_str: str) -> str:
    """Cloudflare email obfuscation: first byte is the XOR key for the rest."""
    data = bytes.fromhex(hex_str)
    return "".join(chr(b ^ data[0]) for b in data[1:])


def _text(fragment: str) -> str:
    fragment = re.sub(
        r'<a[^>]*data-cfemail="([0-9a-fA-F]+)"[^>]*>.*?</a>',
        lambda m: decode_cf_email(m.group(1)),
        fragment,
        flags=re.S,
    )
    return html_lib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment))).strip()


def _num(s: str) -> float | None:
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", s)
    return float(m.group(0).replace(",", "")) if m else None


def _day_month(token: str, today: date) -> str | None:
    """'4-Dec' -> ISO date, choosing the year that puts it nearest to today."""
    m = re.match(r"\s*(\d{1,2})-([A-Za-z]{3})", token)
    if not m or m.group(2).lower() not in _MONTHS:
        return None
    day, month = int(m.group(1)), _MONTHS[m.group(2).lower()]
    candidates = []
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            candidates.append(date(year, month, day))
        except ValueError:
            continue
    return min(candidates, key=lambda d: abs((d - today).days)).isoformat() if candidates else None


def _cells(row: str) -> dict[str, str]:
    return {
        html_lib.unescape(label): body
        for label, body in re.findall(r'<td[^>]*data-label="([^"]+)"[^>]*>(.*?)</td>', row, re.S | re.I)
    }


def parse_gmp_report(page_html: str, now_utc: datetime | None = None) -> list[dict[str, Any]]:
    """Returns one dict per IPO row. An upcoming IPO is announced (dates) days before its price and
    lot are: those are 0 until then. Any other row without them is skipped."""
    now = (now_utc or datetime.now(timezone.utc)).astimezone(IST)
    today = now.date()
    table = re.search(r"<table.*?</table>", page_html, re.S | re.I)
    if not table:
        return []
    rows: list[dict[str, Any]] = []
    for row in re.findall(r"<tr.*?</tr>", table.group(0), re.S | re.I):
        cells = _cells(row)
        name_html = cells.get("Name")
        if not name_html:
            continue
        anchor = re.search(r'<a[^>]*title="([^"]+)"', name_html)
        name = html_lib.unescape(anchor.group(1)).strip() if anchor else ""
        badges = [_text(b) for b in re.findall(r'<span class="badge[^"]*"[^>]*>(.*?)</span>', name_html, re.S)]
        price = max(0, _num(_text(cells.get("Price (₹)", ""))) or 0)
        lot = max(0, _num(_text(cells.get("Lot", ""))) or 0)

        name_text = _text(name_html)
        listing = re.search(r"L@\s*([\d.]+)", name_text)
        status = next((_STATUS[b] for b in badges if b in _STATUS), "upcoming")
        if "Allotted" in badges:
            status = "allotment_out"
        if listing:
            status = "listed"
        announced = status == "upcoming" and _day_month(_text(cells.get("Open", "")), today)
        if not name or not (announced or (price and lot)):
            continue

        gmp_text = _text(cells.get("GMP", ""))
        gmp_match = re.match(r"₹\s*(-?[\d.]+)\s*\((-?[\d.]+)%\)", gmp_text)
        sub = _num(_text(cells.get("Sub", "")))
        size = _num(_text(cells.get("IPO Size", "")))
        registrar = re.search(r'<a href="(https://[^"]+)"[^>]*title="Check Allotment"', name_html)
        # /gmp/ until 28 Dec 2026, /ipo/ since. Kept as /gmp/: installed apps and the archive expect that form.
        link = re.search(r'<a href="/(?:gmp|ipo)/([^"]+)"', name_html)
        updated = re.match(r"\s*(\d{1,2}-[A-Za-z]{3})\s+(\d{1,2}):(\d{2})", _text(cells.get("Updated-On", "")))
        updated_iso = None
        if updated and (d := _day_month(updated.group(1), today)):
            local = datetime.fromisoformat(d).replace(hour=int(updated.group(2)), minute=int(updated.group(3)), tzinfo=IST)
            updated_iso = local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        dates = {
            key: iso
            for key, label in (("open", "Open"), ("close", "Close"), ("allotment", "BoA Dt"), ("listing", "Listing"))
            if (iso := _day_month(_text(cells.get(label, "")), today))
        }
        rows.append(
            {
                "name": name,
                "category": "sme" if any("SME" in b for b in badges) else "mainboard",
                "status": status,
                "gmp_inr": float(gmp_match.group(1)) if gmp_match else None,
                "gmp_pct": float(gmp_match.group(2)) if gmp_match else None,
                "subscription_total": sub,
                "price_max": float(price),
                "lot_size": int(lot),
                "issue_size_cr": size,
                "dates": dates,
                "listing_price": float(listing.group(1)) if listing else None,
                "registrar_url": registrar.group(1) if registrar else None,
                "detail_url": f"https://www.investorgain.com/gmp/{link.group(1)}" if link else None,
                "updated_at": updated_iso,
            }
        )
    return rows


def normalize_name(name: str) -> str:
    cleaned = re.sub(r"\b(ltd|limited|ipo|the|nse|bse|sme)\b\.?", "", name.lower())
    return re.sub(r"[^a-z0-9]+", "", cleaned)


def _history_label(ts: str) -> str:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(IST).strftime("%b %d")


def parse_gmp_day_rows(page: str) -> list[dict[str, Any]]:
    """Day-wise GMP from an IPO's GMP page (Next.js gmpData), oldest first, in gmp_history shape."""
    from .ipo_profile import _next_text  # local: ipo_profile imports helpers from this module

    text = _next_text(page)
    at = text.find('"gmpData":')
    if at < 0:
        return []
    try:
        rows, _ = json.JSONDecoder().raw_decode(text, at + len('"gmpData":'))
    except ValueError:
        return []
    points = []
    for r in rows if isinstance(rows, list) else []:
        try:
            day = datetime.strptime(str(r.get("gmp_date")), "%d-%m-%Y")
            gmp = float(r.get("gmp"))
        except (TypeError, ValueError):
            continue
        price = _num(str(r.get("max_ipo_price") or ""))
        points.append((day, {
            "date": day.strftime("%b %d"),
            "gmp_inr": gmp,
            "gmp_pct": round(gmp / price * 100, 2) if price else None,
        }))
    return [p for _, p in sorted(points, key=lambda x: x[0])]


def merge_gmp_rows(
    ipos: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    ts: str,
    previous_history: dict[str, list[dict[str, Any]]] | None = None,
) -> None:
    """Attach unofficial GMP to matching IPOs; add IPOs the exchanges did not return."""
    previous_history = previous_history or {}
    by_norm = {normalize_name(i["name"]): i for i in ipos}
    src = make_source(GMP_SOURCE_NAME, False, ts)
    for row in rows:
        ipo = by_norm.get(normalize_name(row["name"]))
        if ipo is None:
            ipo_id = re.sub(r"[^a-z0-9]+", "_", row["name"].lower()).strip("_")
            ipo = {
                "id": ipo_id,
                "name": row["name"],
                "aliases": [row["name"]],
                "category": row["category"],
                "status": row["status"],
                "registrar": "Check RHP / Exchange",
                "adapter_id": "generic_manual",
                "registrar_url": row["registrar_url"] or "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx",
                # Only the upper end of the band is published here; do not invent the lower end.
                "price_min": row["price_max"],
                "price_max": row["price_max"],
                "lot_size": row["lot_size"],
                "issue_size_cr": row["issue_size_cr"] or 0.0,
                "subscription": {"retail": 0.0, "nii": 0.0, "qib": 0.0, "total": 0.0},
                "dates": {},
                "allotment_live": row["status"] in ("allotment_out", "listed"),
                "detected_at": ts if row["status"] in ("allotment_out", "listed") else None,
                "allotment_sources": ["aggregator_allotted_badge"] if row["status"] == "allotment_out" else [],
                "sources": {"price_band": dict(src, name="InvestorGain listing (unofficial)")},
                "data_origin": "live",
            }
            ipos.append(ipo)
            by_norm[normalize_name(row["name"])] = ipo

        if row.get("detail_url"):
            ipo["aggregator_url"] = row["detail_url"]
        dates = ipo.setdefault("dates", {})
        for key, iso in row["dates"].items():
            dates.setdefault(key, iso)
        sub = ipo.setdefault("subscription", {"retail": 0.0, "nii": 0.0, "qib": 0.0, "total": 0.0})
        if not sub.get("total") and row["subscription_total"]:
            sub["total"] = row["subscription_total"]
            ipo["sources"]["subscription"] = dict(src, name="InvestorGain (unofficial)")
        if row["listing_price"] and not ipo.get("listing_price"):
            ipo["listing_price"] = row["listing_price"]
            ipo["status"] = "listed"
        if row["gmp_inr"] is None:
            ipo.setdefault("gmp_history", previous_history.get(ipo["id"], []))
            continue
        _set_gmp(ipo, row, ts, previous_history, src)


def _set_gmp(ipo: dict[str, Any], row: dict[str, Any], ts: str,
             previous_history: dict[str, list[dict[str, Any]]], src: dict[str, Any]) -> None:
    """Today's GMP on the IPO, and as today's point in its history."""
    ipo["gmp_inr"] = row["gmp_inr"]
    ipo["gmp_pct"] = row["gmp_pct"]
    ipo["gmp_updated_at"] = row["updated_at"] or ts
    ipo.setdefault("sources", {})["gmp"] = dict(src, at=ipo["gmp_updated_at"])
    label = _history_label(ts)
    history = [p for p in previous_history.get(ipo["id"], []) if p.get("date") != label]
    history.append({"date": label, "gmp_inr": row["gmp_inr"], "gmp_pct": row["gmp_pct"]})
    ipo["gmp_history"] = history[-_HISTORY_CAP:]


def parse_ipomarket_gmp(page_html: str, now_utc: datetime | None = None) -> list[dict[str, Any]]:
    """GMP rows from ipomarket.in/gmp: its Mainboard and SME tables, columns found by their headers."""
    today = (now_utc or datetime.now(timezone.utc)).astimezone(IST).date()
    rows: list[dict[str, Any]] = []
    for table in re.findall(r"<table.*?</table>", page_html, re.S | re.I):
        head = [_text(h).rstrip(" ↕▲▼") for h in re.findall(r"<th[^>]*>(.*?)</th>", table, re.S | re.I)]
        if not {"Company", "GMP (₹)", "GMP %"} <= set(head):
            continue  # e.g. the listed IPOs' 'Final GMP %' table
        col = {h: i for i, h in enumerate(head)}
        for tr in re.findall(r"<tr.*?</tr>", table, re.S | re.I):
            cells = [_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
            if len(cells) != len(head):
                continue
            gmp, pct = _signed(cells[col["GMP (₹)"]]), _signed(cells[col["GMP %"]])
            if not cells[col["Company"]] or gmp is None or pct is None:
                continue
            updated_iso = None
            if "Updated" in col and (m := re.match(r"\s*(\d{1,2}) ([A-Za-z]{3}),\s*(\d{1,2}):(\d{2})", cells[col["Updated"]])):
                if d := _day_month(f"{m.group(1)}-{m.group(2)}", today):
                    local = datetime.fromisoformat(d).replace(hour=int(m.group(3)), minute=int(m.group(4)), tzinfo=IST)
                    updated_iso = local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            rows.append({"name": cells[col["Company"]], "gmp_inr": gmp, "gmp_pct": pct, "updated_at": updated_iso})
    return rows


def _signed(s: str) -> float | None:
    """'₹90', '-₹5', '₹-5', '+21.18%', '−3%' -> number."""
    return _num(s.replace("₹", "").replace("−", "-").replace(" ", ""))


def fill_gmp_rows(
    ipos: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    ts: str,
    previous_history: dict[str, list[dict[str, Any]]],
    have: set[str],
) -> int:
    """GMP from the backup source for each IPO the first one gave none (`have`: normalized names it did).

    Only IPOs already known are filled: the backup adds none. Returns how many were filled."""
    src = make_source(IPOMARKET_SOURCE_NAME, False, ts)
    by_norm = {normalize_name(r["name"]): r for r in rows}
    filled = 0
    for ipo in ipos:
        names = {normalize_name(n) for n in [ipo.get("name") or "", *(ipo.get("aliases") or [])] if n}
        if names & have:
            continue
        row = next((by_norm[n] for n in names if n in by_norm), None)
        if row is None:
            continue
        _set_gmp(ipo, row, ts, previous_history, src)
        filled += 1
    return filled


def clean_gmp_history(history: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
    """Chart points in date order: no 'Latest' placeholders, and a weekend ₹0 (no grey-market
    quotes on Sat/Sun) shows the last weekday's GMP instead of dropping the line to zero."""
    dated = []
    for p in history:
        try:
            day = datetime.strptime(f"{p.get('date')} {today.year}", "%b %d %Y").date()
        except (TypeError, ValueError):
            continue  # "Latest" and other undated placeholders
        if day > today + timedelta(days=7):  # "Dec 30" seen in January
            day = day.replace(year=today.year - 1)
        dated.append((day, p))
    out: list[dict[str, Any]] = []
    for day, p in sorted(dated, key=lambda x: x[0]):
        if day.weekday() >= 5 and not p.get("gmp_inr"):
            if not out:
                continue
            p = {**out[-1], "date": p["date"]}
        out.append(p)
    return out


def has_gmp(ipo: dict[str, Any]) -> bool:
    """A quoted GMP (₹0 counts), not the 0 an IPO gets while no source quotes it."""
    source = ((ipo.get("sources") or {}).get("gmp") or {}).get("name")
    return ipo.get("gmp_inr") is not None and source not in (None, "Not Available")


def drop_gmp(ipos: list[dict[str, Any]]) -> None:
    """Removes every GMP field, also from IPOs carried over from an earlier file."""
    for ipo in ipos:
        for key in ("gmp_inr", "gmp_pct", "gmp_updated_at", "gmp_history", "gmp_backfilled_on"):
            ipo.pop(key, None)
        (ipo.get("sources") or {}).pop("gmp", None)


def keep_last_gmp(ipos: list[dict[str, Any]], previous_by_id: dict[str, dict[str, Any]], seed: dict[str, dict[str, Any]]) -> None:
    """The sources drop an IPO's GMP once bidding closes: keep the last one, with the time it was quoted.

    `seed`: gmp_last_seen.json's "live" part, for IPOs whose GMP was already lost from the last file."""
    for ipo in ipos:
        if ipo.get("data_origin") == "sample":
            continue
        old = previous_by_id.get(ipo["id"]) or {}
        saved = seed.get(ipo["id"]) or {}
        if not has_gmp(ipo):
            if has_gmp(old):
                ipo.update({k: old.get(k) for k in ("gmp_inr", "gmp_pct", "gmp_updated_at")})
                ipo.setdefault("sources", {})["gmp"] = dict(old["sources"]["gmp"])
            elif saved:
                ipo.update(gmp_inr=saved["gmp_inr"], gmp_pct=saved["gmp_pct"], gmp_updated_at=saved["at"])
                ipo.setdefault("sources", {})["gmp"] = make_source(saved["source"], False, saved["at"])
        if not ipo.get("gmp_history"):
            ipo["gmp_history"] = old.get("gmp_history") or saved.get("gmp_history") or []
