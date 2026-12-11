"""Sample offline IPO fixtures used when live network collection is disabled."""

from __future__ import annotations

from typing import Any

from .base import make_source, utc_now_iso
from .ipo_lifecycle import _gmp_series
from .sample_ipos_seed import HISTORICAL_LISTED_SPECS, build_active_sample_fixtures


def _historical_listed_ipo(
    *,
    ipo_id: str,
    name: str,
    aliases: list[str],
    category: str,
    registrar: str,
    adapter_id: str,
    registrar_url: str,
    lot_size: int,
    price_min: float,
    price_max: float,
    issue_size_cr: float,
    sub_retail: float,
    sub_nii: float,
    sub_qib: float,
    sub_total: float,
    gmp_inr: int,
    listing_price: float,
    current_price: float,
    open_dt: str,
    close_dt: str,
    allot_dt: str,
    list_dt: str,
    ts: str,
) -> dict[str, Any]:
    gmp_pct = round((gmp_inr / max(price_max, 1.0)) * 100.0, 1)
    return {
        "id": ipo_id,
        "name": name,
        "aliases": aliases,
        "isin": "",
        "category": category,
        "status": "listed",
        "registrar": registrar,
        "adapter_id": adapter_id,
        "registrar_url": registrar_url,
        "bse_nse_url": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
        "lot_size": lot_size,
        "price_min": price_min,
        "price_max": price_max,
        "issue_size_cr": issue_size_cr,
        "pe_ratio": 24.5,
        "sector_pe": 29.0,
        "anchor_pct": 28.0,
        "fresh_issue_pct": 70.0,
        "market_trend_30d": 1.6,
        "subscription": {"retail": sub_retail, "nii": sub_nii, "qib": sub_qib, "total": sub_total},
        "applications_count": {"retail_apps": int(sub_retail * 32000), "total_apps": int(sub_total * 36000)},
        "gmp_inr": gmp_inr,
        "gmp_pct": gmp_pct,
        "gmp_history": _gmp_series(price_max, [(close_dt[5:], int(gmp_inr * 0.8)), (list_dt[5:], gmp_inr)]),
        "listing_price": listing_price,
        "current_price": current_price,
        "dates": {
            "open": open_dt,
            "close": close_dt,
            "allotment": allot_dt,
            "refund": allot_dt,
            "listing": list_dt,
        },
        "allotment_live": True,
        "detected_at": f"{allot_dt}T15:30:00Z",
        "allotment_sources": ["registrar_ipo_list"],
        "pros": {"en": [f"Historical listed {category} issue ({list_dt[:7]})."], "hi": [f"ऐतिहासिक सूचीबद्ध {category} इश्यू।"], "gu": [f"ઐતિહાસિક લિસ્ટેડ {category} ઇશ્યૂ."], "machine_translated": True},
        "cons": {"en": ["Post-listing market volatility applies."], "hi": ["लिस्टिंग के बाद बाज़ार उतार-चढ़ाव लागू।"], "gu": ["લિસ્ટિંગ પછી બજારની વધઘટ લાગુ પડે છે."], "machine_translated": True},
        "sources": {
            "price_band": make_source("NSE / BSE RHP", True, ts),
            "subscription": make_source("NSE / BSE Final", True, ts),
            "gmp": make_source("Unofficial Grey Market", False, ts),
            "listing_price": make_source("NSE / BSE Listing", True, ts),
            "current_price": make_source("NSE / BSE EOD", True, ts),
            "allotment_live": make_source(f"{registrar} Archive", True, ts),
        },
    }


def seed_ipos(now: str | None = None) -> list[dict[str, Any]]:
    """Current December 2026 Indian IPOs across Live, Closed, Upcoming, and Listed states."""
    ts = now or utc_now_iso()
    primary, trailing = build_active_sample_fixtures(ts, _gmp_series, make_source)
    historical = [_historical_listed_ipo(**spec, ts=ts) for spec in HISTORICAL_LISTED_SPECS]
    return [*primary, *historical, *trailing]
