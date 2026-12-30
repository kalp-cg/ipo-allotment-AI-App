"""One year of listed IPOs, so old IPOs (e.g. Bharat Coking Coal) stay searchable.

The live GMP report only carries current IPOs, so they vanish from ipos.json after listing.
This reads a public IPO performance report (robots.txt allows it; fetched politely) that has
every listed IPO per calendar year, and publishes the last 365 days as ipos_archive.json.
History changes at most daily, so it is re-fetched at most once every REFRESH_EVERY, except during
weekdays from the market's opening to midnight: the report puts in the day's closing price (ltp) some
time in the evening, so it is asked every PRICE_REFRESH_EVERY.
Everything here is unofficial aggregator data and is labelled as such.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from .base import DomainRateLimiter, FetchResult, RobotsChecker, make_source, polite_fetch, utc_now_iso
from .gmp_collector import _num, _text, has_gmp, normalize_name
from .ipo_profile import _logo, detail_url_for, parse_ipo_detail

HISTORY_URL = "https://www.investorgain.com/report/ipo-gmp-performance-tracker/377/?year={year}"
SOURCE_NAME = "InvestorGain IPO performance (unofficial)"
WINDOW_DAYS = 365
REFRESH_EVERY = timedelta(hours=20)
PRICE_REFRESH_EVERY = timedelta(minutes=30)


def _price_hours(now: datetime) -> bool:
    ist = now.astimezone(timezone(timedelta(hours=5, minutes=30)))
    return ist.weekday() < 5 and (ist.hour, ist.minute) >= (9, 15)
LOGO_LOOKUPS_PER_RUN = 20  # detail pages per run: ~360 past IPOs get logos within a few hours, politely
_CARRIED = (
    "profile",
    "logo",
    "logo_lookup_failed",
    "lead_manager",
    "registrar",
    "adapter_id",
    "registrar_url",
    "registrar_company_id",
    "lot_size",
)
_REGISTRAR_FIELDS = ("registrar", "adapter_id", "registrar_url", "registrar_company_id", "lot_size")
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_history_records(page: str) -> list[dict[str, Any]]:
    """The report is a Next.js page: rows sit in an escaped JSON string pushed to self.__next_f."""
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', page)
    text = "".join(json.loads(f'"{c}"') for c in chunks)
    marker = '"reportTableData":'
    at = text.find(marker)
    if at < 0:
        return []
    rows, _ = json.JSONDecoder().raw_decode(text, at + len(marker))
    return [r for r in rows if isinstance(r, dict)]


def _listing_date(token: str) -> str | None:
    """'19-Jan-26' -> '2026-01-19'."""
    m = re.match(r"\s*(\d{1,2})-([A-Za-z]{3})-(\d{2})\s*$", token or "")
    if not m or m.group(2).lower() not in _MONTHS:
        return None
    try:
        return date(2000 + int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1))).isoformat()
    except ValueError:
        return None


def _price_and_pct(cell: str) -> tuple[float | None, float | None]:
    """"₹45.00 (95.65%)" (inside HTML) -> (45.0, 95.65)."""
    text = _text(cell or "")
    pct = re.search(r"\((-?[\d.]+)%\)", text)
    return _num(text.split("(")[0]), float(pct.group(1)) if pct else None


def record_to_ipo(rec: dict[str, Any], ts: str) -> dict[str, Any] | None:
    name = _text(re.sub(r"<span[^>]*badge[^>]*>.*?</span>", "", rec.get("IPO") or "", flags=re.S))
    listing = _listing_date(rec.get("Listing Dt") or "")
    if not name or not listing:
        return None
    listing_price, listing_gain = _price_and_pct(rec.get("Listing Price") or "")
    ltp, ltp_gain = _price_and_pct(rec.get("Closing Price (LTP)") or "")
    folder = rec.get("~URLRewrite_Folder_Name") or ""
    return {
        # Same id scheme as live GMP rows, so live data and history de-duplicate.
        "id": re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_"),
        "name": name,
        "category": "sme" if (rec.get("~IPO_Category") or "").upper() == "SME" else "mainboard",
        "status": "listed",
        "symbol": _text(rec.get("Symbol") or "") or None,
        "dates": {"listing": listing},
        "price_max": _num(_text(rec.get("Price") or "")),
        "issue_size_cr": _num(_text(rec.get("Size") or "")),
        "subscription_total": _num(rec.get("Sub") or ""),
        "gmp_inr": _num(_text(rec.get("GMP") or "")),
        "listing_price": listing_price,
        "listing_gain_pct": listing_gain,
        "ltp": ltp,
        "ltp_gain_pct": ltp_gain,
        "aggregator_url": f"https://www.investorgain.com{folder}" if folder.startswith("/") else None,
        "data_origin": "live",
        "sources": {"history": make_source(SOURCE_NAME, False, ts)},
    }


def build_archive(pages: list[str], now_utc: datetime, ts: str) -> list[dict[str, Any]]:
    cutoff = (now_utc.date() - timedelta(days=WINDOW_DAYS)).isoformat()
    by_id: dict[str, dict[str, Any]] = {}
    for page in pages:
        for rec in parse_history_records(page):
            ipo = record_to_ipo(rec, ts)
            if ipo and ipo["dates"]["listing"] >= cutoff:
                by_id.setdefault(ipo["id"], ipo)
    return sorted(by_id.values(), key=lambda i: (i["dates"]["listing"], i["name"]), reverse=True)


def collect_history(
    previous: dict[str, Any] | None,
    use_live_network: bool,
    robots: RobotsChecker | None = None,
    limiter: DomainRateLimiter | None = None,
    now_utc: datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Returns (archive_payload, status). Keeps the previous archive when fresh or on failure."""
    now = now_utc or datetime.now(timezone.utc)
    ts = utc_now_iso(now)
    previous = previous if isinstance(previous, dict) and isinstance(previous.get("ipos"), list) else None
    if not use_live_network:
        return previous or {"schema_version": 1, "generated_at": ts, "ipos": []}, {"ok": True, "skipped": "offline"}

    generated = (previous or {}).get("generated_at")
    if previous and previous["ipos"] and generated:
        age = now - datetime.fromisoformat(generated.replace("Z", "+00:00"))
        if age < (PRICE_REFRESH_EVERY if _price_hours(now) else REFRESH_EVERY):
            return previous, {"ok": True, "count": len(previous["ipos"]), "fresh_until": generated}

    r, lim = robots or RobotsChecker(), limiter or DomainRateLimiter()
    years = sorted({now.year, (now - timedelta(days=WINDOW_DAYS)).year}, reverse=True)
    pages, errors = [], []
    for year in years:
        res = polite_fetch(HISTORY_URL.format(year=year), r, lim, timeout=30.0)
        if res.ok and res.text:
            pages.append(res.text)
        else:
            errors.append(f"IPO history {year}: {res.error}")

    ipos = build_archive(pages, now, ts) if pages else []
    previous_by_id = {i.get("id"): i for i in (previous or {}).get("ipos", []) if isinstance(i, dict)}
    for ipo in ipos:  # logos found on earlier runs survive the daily rebuild
        if ipo.get("ltp") is not None:
            ipo["ltp_at"] = ts
        for key in _CARRIED:
            if key in previous_by_id.get(ipo["id"], {}):
                ipo[key] = previous_by_id[ipo["id"]][key]
        if ipo["gmp_inr"] is None:  # the report no longer shows GMP (since 17 Dec 2026)
            ipo["gmp_inr"] = previous_by_id.get(ipo["id"], {}).get("gmp_inr")
    if not ipos:
        errors.append("IPO history: no rows parsed")
        return previous or {"schema_version": 1, "generated_at": ts, "ipos": []}, {"ok": False, "errors": errors}
    return (
        {"schema_version": 1, "generated_at": ts, "window_days": WINDOW_DAYS, "ipos": ipos},
        {"ok": not errors, "count": len(ipos), "last_success_at": ts, "errors": errors},
    )


def backfill_logo_urls(
    ipos: list[dict[str, Any]],
    fetch_page: Callable[[str], FetchResult],
    budget: int = LOGO_LOOKUPS_PER_RUN,
) -> list[str]:
    """Finds the logo URL and lead manager of past IPOs from their detail page, newest first, a few per run.

    Sets ipo["profile"]["logo_url"] for mirror_logos to download. A page that loads but has no
    logo is marked, so it is not asked again; network failures are simply retried next run.
    """
    warnings = []
    for ipo in ipos:
        if budget <= 0:
            break
        url = detail_url_for(ipo.get("aggregator_url"))
        logo_done = (ipo.get("profile") or {}).get("logo_url") or ipo.get("logo_lookup_failed")
        if not url or (logo_done and "lead_manager" in ipo):
            continue
        budget -= 1
        res = fetch_page(url)
        logo = _logo(res.text) if res.ok else None
        detail = parse_ipo_detail(res.text) if res.ok else {}
        reg_name = detail.get("registrar_name")
        if res.ok:
            ipo["lead_manager"] = detail.get("lead_manager")  # None = looked, not stated
        if logo:
            ipo["profile"] = {**(ipo.get("profile") or {}), "logo_url": logo, **({"registrar_name": reg_name} if reg_name else {})}
            if reg_name:
                _apply_registrar_name(ipo, reg_name)
        elif reg_name:
            _apply_registrar_name(ipo, reg_name)
            ipo["logo_lookup_failed"] = True
        elif res.ok:
            ipo["logo_lookup_failed"] = True
        else:
            warnings.append(f"History logo {ipo['id']}: {res.error}")
    return warnings


def _apply_registrar_name(ipo: dict[str, Any], registrar_name: str) -> None:
    from .ipo_collector import _apply_profile_facts

    _apply_profile_facts(ipo, {"registrar_name": registrar_name})


def carry_registrar_metadata(
    archive_ipos: list[dict[str, Any]],
    *catalogs: list[dict[str, Any]],
) -> None:
    """Preserves registrar & company IDs from live/previous IPOs and profile registrar names."""
    by_id: dict[str, dict[str, Any]] = {}
    by_norm: dict[str, dict[str, Any]] = {}
    for cat in catalogs:
        for item in cat:
            if not isinstance(item, dict) or item.get("data_origin") == "sample":
                continue
            iid = item.get("id")
            if iid:
                by_id.setdefault(iid, item)
            norm = normalize_name(item.get("name", ""))
            if len(norm) >= 5:
                by_norm.setdefault(norm, item)

    for ipo in archive_ipos:
        src = by_id.get(ipo.get("id", "")) or by_norm.get(normalize_name(ipo.get("name", "")))
        if src:
            upgrading_adapter = (
                ipo.get("adapter_id") in (None, "", "generic_manual")
                and src.get("adapter_id") not in (None, "", "generic_manual")
            )
            for field in _REGISTRAR_FIELDS:
                val = src.get(field)
                if val is None or val == "" or (field == "lot_size" and val == 0):
                    continue
                if ipo.get(field) in (None, "", 0, "generic_manual") or (
                    upgrading_adapter and field in ("registrar", "registrar_url", "registrar_company_id")
                ):
                    ipo[field] = val
        reg_name = (ipo.get("profile") or {}).get("registrar_name")
        if reg_name:
            _apply_registrar_name(ipo, reg_name)


def fill_archive_gmp(archive_ipos: list[dict[str, Any]], live_ipos: list[dict[str, Any]], seed: dict[str, float]) -> None:
    """Last GMP before listing for past IPOs without one: from the live list, else gmp_last_seen.json's "archive"."""
    quoted = [i for i in live_ipos if has_gmp(i) and i.get("data_origin") != "sample"]
    by_id = {i["id"]: i for i in quoted}
    by_norm = {normalize_name(i["name"]): i for i in quoted}
    for ipo in archive_ipos:
        if ipo.get("gmp_inr") is None:
            live = by_id.get(ipo["id"]) or by_norm.get(normalize_name(ipo["name"])) or {}
            ipo["gmp_inr"] = seed.get(ipo["id"], live.get("gmp_inr"))
        if ipo["gmp_inr"] is not None and ipo.get("price_max"):
            ipo["gmp_pct"] = round(100 * ipo["gmp_inr"] / ipo["price_max"], 2)


def validate_history_payload(data: Any) -> list[str]:
    if not isinstance(data, dict) or not isinstance(data.get("ipos"), list):
        return ["ipos_archive: missing ipos list"]
    errs = []
    for i, ipo in enumerate(data["ipos"]):
        if not isinstance(ipo, dict) or not ipo.get("id") or not ipo.get("name"):
            errs.append(f"ipos_archive[{i}]: missing id/name")
        elif not (ipo.get("dates") or {}).get("listing"):
            errs.append(f"ipos_archive[{i}]: missing listing date")
    return errs
