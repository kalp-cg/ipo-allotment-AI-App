"""Exchange & aggregator fetching (NSE/BSE issue lists, InvestorGain GMP, and company profiles)."""

from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .base import DomainRateLimiter, FetchResult, RobotsChecker, make_source, polite_fetch
from .gmp_collector import (
    GMP_REPORT_URL,
    IPOMARKET_GMP_URL,
    SHOW_GMP,
    clean_gmp_history,
    fill_gmp_rows,
    merge_gmp_rows,
    normalize_name,
    parse_gmp_day_rows,
    parse_gmp_report,
    parse_ipomarket_gmp,
)
from .ipo_lifecycle import IST, _apply_profile_facts, _gmp_series, _normalize_company_name
from .ipo_profile import anchor_file_url, detail_url_for, parse_ipo_detail
from .ipo_ipoji_sync import find_anchor_file
from .ipo_registrar_sync import _awaiting_anchor, _ipoji_url

NSE_LIVE_ENDPOINTS = (
    "https://www.nseindia.com/api/ipo-current-issue",
    "https://www.nseindia.com/api/ipo-upcoming",
)

BSE_LIVE_ENDPOINT = "https://api.bseindia.com/BseIndiaAPI/api/PublicIssue/w"

MISSING_KEEP = timedelta(hours=48)
PROFILE_MAX_FETCHES_PER_RUN = 10
PROFILE_MAX_AGE = timedelta(hours=24)
PROFILE_VERSION = 5  # bump to re-read every IPO page after the parser learns something new
GMP_BACKFILL_PER_RUN = 6


def _append_live_exchange_ipos(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    live_errors: list[str],
    fetch_fn: Callable[..., FetchResult] = polite_fetch,
) -> None:
    """Fetches live IPOs from BSE & NSE endpoints when allowed by robots.txt."""
    existing_norms = {_normalize_company_name(existing["name"]) for existing in ipos}
    for url in (*NSE_LIVE_ENDPOINTS, BSE_LIVE_ENDPOINT):
        res = fetch_fn(url, robots=robots, limiter=limiter, timeout=8.0)
        if not res.ok:
            live_errors.append(f"Exchange {url}: {res.error}")
            continue
        try:
            decoded = json.loads(res.text)
            rows = decoded if isinstance(decoded, list) else decoded.get("Table", [])
            if not isinstance(rows, list):
                continue
            for row in rows:
                try:
                    cname = (row.get("companyName") or row.get("Scrip_Name") or "").strip()
                    sym = (row.get("symbol") or cname[:8]).strip()
                    if not cname:
                        continue
                    norm_name = _normalize_company_name(cname)
                    ipo_id = re.sub(r"[^a-z0-9]+", "_", norm_name).strip("_")
                    if norm_name in existing_norms or any(existing["id"] == ipo_id for existing in ipos):
                        continue
                    raw_lot = str(row.get("lotSize") or row.get("Lot_Size") or "1").replace(",", "").strip()
                    lot_size = int(float(raw_lot))
                    raw_pmin = str(row.get("issuePriceMin") or row.get("Price_From") or "").replace(",", "").strip()
                    raw_pmax = str(row.get("issuePriceMax") or row.get("Price_To") or "").replace(",", "").strip()
                    pmin = float(raw_pmin) if raw_pmin else (float(raw_pmax) if raw_pmax else 0.0)
                    pmax = float(raw_pmax) if raw_pmax else pmin
                    if lot_size <= 0 or pmin <= 0 or pmax < pmin:
                        continue
                    raw_status = str(row.get("Issue_Status") or row.get("Status") or "").lower()
                    if "close" in raw_status:
                        inferred_status = "allotment_pending"
                    elif "forthcoming" in raw_status or "upcoming" in url:
                        inferred_status = "upcoming"
                    else:
                        inferred_status = "open"
                    src_label = "BSE Live API" if "bseindia" in url else "NSE Live API"
                    existing_norms.add(norm_name)
                    ipos.append(
                        {
                            "id": ipo_id,
                            "name": cname,
                            "aliases": [cname, sym],
                            "isin": row.get("isin") or "",
                            "category": "sme" if "sme" in str(row.get("series", "")).lower() else "mainboard",
                            "status": inferred_status,
                            "registrar": "Check RHP / Exchange",
                            "adapter_id": "generic_manual",
                            "registrar_url": "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx",
                            "lot_size": lot_size,
                            "price_min": pmin,
                            "price_max": pmax,
                            "issue_size_cr": 0.0,
                            "subscription": {"retail": 0.0, "nii": 0.0, "qib": 0.0, "total": 0.0},
                            "gmp_inr": 0,
                            "gmp_pct": 0.0,
                            "gmp_history": _gmp_series(pmax, [("Latest", 0)]),
                            "dates": {
                                "open": row.get("issueStartDate") or row.get("Start_Dt") or "",
                                "close": row.get("issueEndDate") or row.get("End_Dt") or "",
                            },
                            "allotment_live": False,
                            "detected_at": None,
                            "allotment_sources": [],
                            "sources": {
                                "price_band": make_source(src_label, True, ts),
                                "subscription": make_source(src_label, True, ts),
                                "gmp": make_source("Not Available", False, ts),
                                "allotment_live": make_source(src_label, True, ts),
                            },
                        }
                    )
                except (TypeError, ValueError):
                    continue
        except Exception as exc:
            live_errors.append(f"Exchange parse error ({url}): {exc}")


NO_LINKS = "GMP report: no IPO links"  # run_pipeline fails the run on this, which opens the alert issue


def _merge_live_gmp(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    live_errors: list[str],
    previous_history: dict[str, list[dict[str, Any]]],
    now_utc: datetime | None = None,
    fetch_fn: Callable[..., FetchResult] = polite_fetch,
) -> None:
    """Unofficial GMP + gap-filling facts from the public GMP report (robots-checked, rate-limited);
    a second site's GMP for any IPO the report gave none."""
    have: set[str] = set()
    res = fetch_fn(GMP_REPORT_URL, robots=robots, limiter=limiter, timeout=10.0)
    rows = parse_gmp_report(res.text, now_utc=now_utc) if res.ok else []
    if not res.ok:
        live_errors.append(f"GMP report: {res.error}")
    elif not rows:
        live_errors.append("GMP report: no rows parsed (layout changed?)")
    else:
        if not any(r["detail_url"] for r in rows):
            live_errors.append(f"{NO_LINKS}: subscription and company pages cannot be read (layout changed?)")
        merge_gmp_rows(ipos, rows, ts, previous_history=previous_history)
        have = {normalize_name(r["name"]) for r in rows if r["gmp_inr"] is not None}

    if not SHOW_GMP:
        return
    backup = fetch_fn(IPOMARKET_GMP_URL, robots=robots, limiter=limiter, timeout=10.0)
    backup_rows = parse_ipomarket_gmp(backup.text, now_utc=now_utc) if backup.ok else []
    if not backup.ok:
        live_errors.append(f"GMP backup: {backup.error}")
    elif not backup_rows:
        live_errors.append("GMP backup: no rows parsed (layout changed?)")
    else:
        fill_gmp_rows(ipos, backup_rows, ts, previous_history, have)


def _keep_missing(
    ipos: list[dict[str, Any]],
    previous_by_id: dict[str, dict[str, Any]],
    ts: str,
    live_errors: list[str],
    now: datetime,
) -> None:
    """Keeps an IPO that temporarily drops off the source page before listing for MISSING_KEEP.

    When the report itself failed, listed IPOs are kept too: 29 Dec 2026, one timeout dropped 31 of them
    and they came back without their bids.
    """
    if not ipos:
        return  # the whole source is down: the run fails and the last file stays
    ids = {i["id"] for i in ipos}
    names = {normalize_name(n) for i in ipos for n in [i["name"], *(i.get("aliases") or [])]}
    today = now.astimezone(IST).date().isoformat()
    report_failed = any(e.startswith("GMP report:") for e in live_errors)
    for old in previous_by_id.values():
        if (
            old.get("data_origin") != "live"
            or old["id"] in ids
            or normalize_name(old.get("name", "")) in names
            or not report_failed
            and (old.get("status") == "listed" or str((old.get("dates") or {}).get("listing") or "9999")[:10] < today)
        ):
            continue
        since = old.get("missing_since") or ts
        if now - datetime.fromisoformat(since.replace("Z", "+00:00")) > MISSING_KEEP:
            continue
        ipos.append(dict(copy.deepcopy(old), missing_since=since))
        live_errors.append(f"{old['id']}: not on the source page, kept as last seen")


def _backfill_gmp_history(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    live_errors: list[str],
    previous_by_id: dict[str, dict[str, Any]],
    now: datetime,
    fetch_fn: Callable[..., FetchResult] = polite_fetch,
    budget: int = GMP_BACKFILL_PER_RUN,
    force: bool = False,
) -> None:
    """Fills the GMP chart from the aggregator's day-wise GMP table: once a day per live IPO."""
    today_ist = now.astimezone(IST).date().isoformat()
    order = {"open": 0, "allotment_pending": 1, "upcoming": 2}
    for ipo in sorted(ipos, key=lambda i: order.get(i.get("status"), 3)):
        prev = previous_by_id.get(ipo["id"], {})
        if prev.get("gmp_backfilled_on"):
            ipo["gmp_backfilled_on"] = prev["gmp_backfilled_on"]
        if (
            budget <= 0
            or ipo.get("status") not in ("upcoming", "open", "allotment_pending")
            or not ipo.get("aggregator_url")
            or (not force and ipo.get("gmp_backfilled_on") == today_ist)
        ):
            continue
        budget -= 1
        res = fetch_fn(ipo["aggregator_url"], robots=robots, limiter=limiter, timeout=10.0)
        if not res.ok:
            live_errors.append(f"GMP history {ipo['id']}: {res.error}")
            continue
        days = parse_gmp_day_rows(res.text)
        if days:
            ours = {p.get("date"): p for p in ipo.get("gmp_history") or []}
            merged = [ours.pop(d["date"], d) for d in days] + list(ours.values())
            ipo["gmp_history"] = clean_gmp_history(merged, now.astimezone(IST).date())[-20:]
        ipo["gmp_backfilled_on"] = today_ist


def _attach_profiles(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    live_errors: list[str],
    previous_by_id: dict[str, dict[str, Any]],
    now_utc: datetime | None = None,
    fetch_fn: Callable[..., FetchResult] = polite_fetch,
    ipoji_url_fn: Callable[[dict[str, Any]], str] = _ipoji_url,
    awaiting_anchor_fn: Callable[[dict[str, Any], dict[str, Any] | None, datetime], bool] = _awaiting_anchor,
    apply_profile_facts_fn: Callable[[dict[str, Any], dict[str, Any]], None] = _apply_profile_facts,
    find_anchor_fn: Callable[..., str | None] | None = None,
    budget: int = PROFILE_MAX_FETCHES_PER_RUN,
    force: bool = False,
) -> None:
    """Company profile (logo, about, financials) from the aggregator detail page."""
    now = now_utc or datetime.now(timezone.utc)
    priority = {"open": 0, "allotment_pending": 1, "upcoming": 2, "allotment_out": 3, "listed": 4}
    for ipo in sorted(ipos, key=lambda i: priority.get(i.get("status", ""), 5)):
        prev = (previous_by_id.get(ipo["id"]) or {}).get("profile")
        fetched = str((prev or {}).get("fetched_at") or "")
        try:
            fresh = (not force) and (now - datetime.fromisoformat(fetched.replace("Z", "+00:00")) < PROFILE_MAX_AGE)
        except ValueError:
            fresh = False
        if fresh and awaiting_anchor_fn(ipo, prev, now):
            fresh = False  # anchor day: look again every run until the anchor list is out
        fresh = fresh and bool(prev) and prev.get("v") == PROFILE_VERSION
        url = detail_url_for(ipo.get("aggregator_url"))
        profile = prev
        if url and not fresh and budget > 0:
            budget -= 1
            res = fetch_fn(url, robots=robots, limiter=limiter, timeout=10.0)
            parsed = parse_ipo_detail(res.text) if res.ok else {}
            if parsed:
                profile = dict(parsed, fetched_at=ts, source_url=url, v=PROFILE_VERSION)
            elif not res.ok:
                live_errors.append(f"Profile {ipo['id']}: {res.error}")
        old = previous_by_id.get(ipo["id"]) or {}
        if old.get("anchor_file"):
            ipo["anchor_file"] = old["anchor_file"]
        elif awaiting_anchor_fn(ipo, profile, now):
            if find_anchor_fn is not None:
                found = find_anchor_fn(ipo, robots, limiter, fetch_fn=fetch_fn)
            elif ipoji_url_fn is not _ipoji_url:
                res = fetch_fn(ipoji_url_fn(ipo), robots=robots, limiter=limiter, timeout=10.0)
                found = anchor_file_url(res.text) if res.ok else None
            else:
                found = find_anchor_file(ipo, robots, limiter, fetch_fn=fetch_fn)
            if found:
                ipo["anchor_file"] = found
        if ipo.get("anchor_file"):
            ipo["anchor_url"] = ipo["anchor_file"]
        if profile:
            ipo["profile"] = profile
            ipo.setdefault("sources", {})["profile"] = make_source(
                "InvestorGain IPO page (unofficial)", False, profile.get("fetched_at") or ts
            )
            apply_profile_facts_fn(ipo, profile)

