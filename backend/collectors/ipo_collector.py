"""IPO collector and allotment_live detector.

Supports live/upcoming/closed/listed IPOs with GMP history, listing price,
current market price, and polite exchange/registrar checks (robots.txt + rate limit).
"""

from __future__ import annotations

import copy
import html
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .base import DomainRateLimiter, RobotsChecker, make_source, polite_fetch, utc_now_iso
from .gmp_collector import GMP_REPORT_URL, merge_gmp_rows, normalize_name, parse_gmp_day_rows, parse_gmp_report
from .ipo_profile import anchor_file_url, detail_url_for, parse_ipo_detail
from .subscription_collector import attach_subscriptions

IST = timezone(timedelta(hours=5, minutes=30))

NSE_LIVE_ENDPOINTS = (
    "https://www.nseindia.com/api/ipo-current-issue",
    "https://www.nseindia.com/api/ipo-upcoming",
)

BSE_LIVE_ENDPOINT = "https://api.bseindia.com/BseIndiaAPI/api/PublicIssue/w"
BSE_ANNOUNCEMENTS_ENDPOINT = (
    "https://api.bseindia.com/BseIndiaAPI/api/AnnGetData/w?strCat=-1&strPrevDate=&strScrip=&strSearch=Basis%20of%20Allotment&strToDate=&strType=C"
)

REGISTRAR_LIST_ENDPOINTS: dict[str, dict[str, Any]] = {
    "kfintech": {
        "name": "KFin Technologies",
        "url": "https://ipostatus.kfintech.com/",
        "alt_urls": ["https://ris.kfintech.com/ipostatus/"],
        "official": True,
    },
    "mufg_intime": {
        "name": "MUFG Intime India",
        "url": "https://in.mpms.mufg.com/Initial_Offer/public-issues.html",
        "alt_urls": ["https://linkintime.co.in/Initial_Offer/public-issues.html"],
        "official": True,
    },
    "bigshare": {
        "name": "Bigshare Services",
        "url": "https://ipo.bigshareonline.com/IPO_Status.html",
        "official": True,
    },
    "skyline": {
        "name": "Skyline Financial Services",
        "url": "https://www.skylinerta.com/ipo.php",
        "official": True,
    },
    "cameo": {
        "name": "Cameo Corporate Services",
        "url": "https://ipo.cameoindia.com/",
        "official": True,
    },
    "purva": {
        "name": "Purva Sharegistry",
        "url": "https://www.purvashare.com/investor-service/ipo-query",
        "official": True,
    },
}


def effective_lifecycle_status(ipo: dict[str, Any], now_utc: datetime | None = None) -> str:
    """Upcoming, open or closed from the IPO's own dates (IST); bidding ends 17:00 on the close date.

    The source's label only counts when a date is missing: an unknown label must never put an IPO
    in the wrong tab. Later stages (closed, allotment out, listed) are kept as they are.
    """
    raw_status = str(ipo.get("status") or "upcoming")
    if raw_status not in ("upcoming", "open"):
        return raw_status

    def day(key: str) -> date | None:
        try:
            return date.fromisoformat(str((ipo.get("dates") or {}).get(key) or "").strip()[:10])
        except ValueError:
            return None

    open_day, close_day = day("open"), day("close")
    dt = now_utc or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ist_now = dt.astimezone(IST)
    ist_day = ist_now.date()
    if close_day and (ist_day > close_day or (ist_day == close_day and ist_now.hour >= 17)):
        return "allotment_pending"
    if open_day:
        return "open" if ist_day >= open_day else "upcoming"
    return raw_status


def _min_lot_tiers(lot: int, pmax: float) -> dict[str, dict[str, Any]]:
    """Minimum application per category: retail 1 lot, sHNI > Rs 2L, bHNI > Rs 10L."""
    lot_val = max(1.0, lot * pmax)
    shni_lots = max(2, math.ceil(200001.0 / lot_val))
    bhni_lots = max(shni_lots + 1, math.ceil(1000001.0 / lot_val))
    return {
        tier: {"lots": lots, "min_shares": lots * lot, "min_amount": round(lots * lot * pmax, 0)}
        for tier, lots in (("retail", 1), ("shni", shni_lots), ("bhni", bhni_lots))
    }


def _enrich_ipo_details(ipo: dict[str, Any], ts: str) -> None:
    """Populates consistent structured breakdown fields (Shares, Apps, Demand, Lots, Lead Managers)."""
    pmax = float(ipo.get("price_max") or 100.0)
    lot = int(ipo.get("lot_size") or 1)
    raw_size = ipo.get("issue_size_cr")
    size_cr = float(raw_size) if raw_size is not None else 0.0
    is_sme = ipo.get("category") == "sme"

    ipo.setdefault("gmp_updated_at", ts)
    ipo.setdefault("is_new_sme", bool(is_sme and (lot * pmax) >= 200000))
    ipo.setdefault("face_value", 1000 if ipo.get("category") == "ncd" else (1 if ipo["id"] == "encube_ethicals_2026" else (10 if is_sme else 2)))
    ipo.setdefault("issue_type", "Secured NCD Issue" if ipo.get("category") == "ncd" else "Bookbuilding IPO")
    ipo.setdefault("listing_exchanges", "BSE Debt" if ipo.get("category") == "ncd" else ("NSE Emerge" if is_sme else "NSE, BSE"))
    ipo.setdefault(
        "rhp_url",
        "https://www.sebi.gov.in/sebiweb/home/HomeAction.do?doListing=yes&sid=3&ssid=15&smid=11",
    )
    ipo.setdefault(
        "anchor_url",
        "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx",
    )
    ipo.setdefault(
        "lead_managers",
        ["Axis Capital Ltd", "JM Financial Ltd", "Kotak Mahindra Capital Co. Ltd"]
        if ipo["id"] == "encube_ethicals_2026"
        else [],
    )

    if ipo.get("data_origin") != "sample":
        # Live rows: only pure arithmetic from lot x price (SEBI retail/sHNI/bHNI thresholds).
        # Category splits, application counts and day-wise curves must come from a source.
        ipo.setdefault("day_wise_subscription", [])
        if ipo.get("price_max") and ipo.get("lot_size"):
            ipo.setdefault("lot_distribution", _min_lot_tiers(lot, pmax))
        return

    if size_cr <= 0:
        ipo.setdefault("day_wise_subscription", [])
        return

    raw_fresh = ipo.get("fresh_issue_pct")
    fresh_pct = float(raw_fresh) if raw_fresh is not None else 50.0
    ipo.setdefault("fresh_cr", round(size_cr * fresh_pct / 100.0, 2))
    ipo.setdefault("ofs_cr", round(size_cr * (100.0 - fresh_pct) / 100.0, 2))

    total_shares = max(1, int(round((size_cr * 1e7) / max(pmax, 1.0))))
    raw_anchor = ipo.get("anchor_pct")
    anchor_pct = float(raw_anchor) if raw_anchor is not None else 28.0
    qib_pct = 15.0 if is_sme else 20.0
    hni_pct = 15.0
    retail_pct = 35.0
    mm_pct = 5.0 if is_sme else 0.0
    emp_pct = max(0.0, round(100.0 - (anchor_pct + qib_pct + hni_pct + retail_pct + mm_pct), 2))

    ipo.setdefault(
        "reservation",
        [
            *(
                [{"category": "Anchor", "shares": int(total_shares * anchor_pct / 100.0), "pct": round(anchor_pct, 2)}]
                if anchor_pct > 0
                else []
            ),
            {"category": "QIB (Ex-Anchor)", "shares": int(total_shares * qib_pct / 100.0), "pct": round(qib_pct, 2)},
            {"category": "NII / HNI", "shares": int(total_shares * hni_pct / 100.0), "pct": round(hni_pct, 2)},
            {"category": "Retail", "shares": int(total_shares * retail_pct / 100.0), "pct": round(retail_pct, 2)},
            *(
                [{"category": "Market Maker", "shares": int(total_shares * mm_pct / 100.0), "pct": round(mm_pct, 2)}]
                if mm_pct > 0
                else []
            ),
            *(
                [{"category": "Employee", "shares": int(total_shares * emp_pct / 100.0), "pct": emp_pct}]
                if emp_pct > 0
                else []
            ),
        ],
    )

    tiers = _min_lot_tiers(lot, pmax)
    shni_lots = tiers["shni"]["lots"]
    bhni_lots = tiers["bhni"]["lots"]
    retail_res_shares = int(total_shares * retail_pct / 100.0)
    hni_res_shares = int(total_shares * hni_pct / 100.0)
    retail_res_apps = max(1, retail_res_shares // max(1, lot))
    shni_res_apps = max(1, (hni_res_shares // 3) // max(1, shni_lots * lot))
    bhni_res_apps = max(1, ((hni_res_shares * 2) // 3) // max(1, bhni_lots * lot))

    ipo.setdefault(
        "lot_distribution",
        {
            "retail": {"min_shares": lot, "min_amount": round(lot * pmax, 0), "reserved_apps": retail_res_apps, "lots": 1},
            "shni": {"min_shares": shni_lots * lot, "min_amount": round(shni_lots * lot * pmax, 0), "reserved_apps": shni_res_apps, "lots": shni_lots},
            "bhni": {"min_shares": bhni_lots * lot, "min_amount": round(bhni_lots * lot * pmax, 0), "reserved_apps": bhni_res_apps, "lots": bhni_lots},
        },
    )

    sub = ipo.get("subscription") or {}
    qib_x = float(sub.get("qib") or 0.0)
    nii_x = float(sub.get("nii") or 0.0)
    ret_x = float(sub.get("retail") or 0.0)
    tot_x = float(sub.get("total") or 0.0)

    qib_offered = max(1, int(total_shares * qib_pct / 100.0))
    shni_offered = max(1, hni_res_shares // 3)
    bhni_offered = max(1, (hni_res_shares * 2) // 3)
    shni_x = round(nii_x * 1.04, 2)
    bhni_x = round(nii_x * 0.98, 2)

    qib_applied = int(round(qib_offered * qib_x))
    nii_applied = int(round(hni_res_shares * nii_x))
    ret_applied = int(round(retail_res_shares * ret_x))
    tot_offered = qib_offered + hni_res_shares + retail_res_shares
    tot_applied = qib_applied + nii_applied + ret_applied

    ipo.setdefault(
        "subscription_detail",
        [
            {
                "category": "QIBs",
                "offered_shares": qib_offered,
                "applied_shares": qib_applied,
                "times": qib_x,
                "demand_cr": round((qib_applied * pmax) / 1e7, 2),
            },
            {
                "category": "HNIs (Total)",
                "offered_shares": hni_res_shares,
                "applied_shares": nii_applied,
                "times": nii_x,
                "demand_cr": round((nii_applied * pmax) / 1e7, 2),
                "reserved_apps": shni_res_apps + bhni_res_apps,
                "applied_apps": int(round((shni_res_apps + bhni_res_apps) * nii_x)),
            },
            {
                "category": "bHNIs (10L+)",
                "offered_shares": bhni_offered,
                "applied_shares": int(round(bhni_offered * bhni_x)),
                "times": bhni_x,
                "demand_cr": round((bhni_offered * bhni_x * pmax) / 1e7, 2),
                "reserved_apps": bhni_res_apps,
                "applied_apps": int(round(bhni_res_apps * bhni_x)),
            },
            {
                "category": "sHNIs (2-10L)",
                "offered_shares": shni_offered,
                "applied_shares": int(round(shni_offered * shni_x)),
                "times": shni_x,
                "demand_cr": round((shni_offered * shni_x * pmax) / 1e7, 2),
                "reserved_apps": shni_res_apps,
                "applied_apps": int(round(shni_res_apps * shni_x)),
            },
            {
                "category": "Retail",
                "offered_shares": retail_res_shares,
                "applied_shares": ret_applied,
                "times": ret_x,
                "demand_cr": round((ret_applied * pmax) / 1e7, 2),
                "reserved_apps": retail_res_apps,
                "applied_apps": int((ipo.get("applications_count") or {}).get("retail_apps") or int(round(retail_res_apps * ret_x))),
            },
            {
                "category": "Total",
                "offered_shares": tot_offered,
                "applied_shares": tot_applied,
                "times": tot_x,
                "demand_cr": round((tot_applied * pmax) / 1e7, 2),
            },
        ],
    )

    if "day_wise_subscription" not in ipo:
        if tot_x > 0:
            d1_scale = 0.25 if ipo.get("status") != "open" else 0.35
            d2_scale = 0.55 if ipo.get("status") != "open" else 1.0
            days = [
                {
                    "day": "Day 1",
                    "retail": round(ret_x * d1_scale, 2),
                    "nii": round(nii_x * (d1_scale * 0.8), 2),
                    "qib": round(qib_x * (d1_scale * 0.5), 2),
                    "total": round(tot_x * d1_scale, 2),
                },
                {
                    "day": "Day 2",
                    "retail": round(ret_x * d2_scale, 2),
                    "nii": round(nii_x * d2_scale, 2),
                    "qib": round(qib_x * d2_scale, 2),
                    "total": round(tot_x * d2_scale, 2),
                },
            ]
            if ipo.get("status") != "open":
                days.append({"day": "Day 3 (Final)", "retail": ret_x, "nii": nii_x, "qib": qib_x, "total": tot_x})
            ipo["day_wise_subscription"] = days
        else:
            ipo["day_wise_subscription"] = []


def _gmp_series(base_price: float, points: list[tuple[str, int]]) -> list[dict[str, Any]]:
    denom = base_price if base_price > 0 else 100.0
    return [
        {"date": d, "gmp_inr": g, "gmp_pct": round((g / denom) * 100.0, 1)}
        for d, g in points
    ]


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
    return [
        # --- LIVE / OPEN ---
        {
            "id": "encube_ethicals_2026",
            "name": "Encube Ethicals Ltd",
            "aliases": ["Encube Ethicals", "Encube", "EEL"],
            "isin": "INE0ENC01012",
            "category": "mainboard",
            "status": "open",
            "registrar": "KFin Technologies",
            "adapter_id": "kfintech",
            "registrar_url": "https://ipostatus.kfintech.com/",
            "bse_nse_url": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
            "lot_size": 22,
            "price_min": 625,
            "price_max": 657,
            "issue_size_cr": 2830.79,
            "pe_ratio": 34.2,
            "sector_pe": 37.5,
            "anchor_pct": 30.0,
            "fresh_issue_pct": 22.0,
            "market_trend_30d": 2.4,
            "subscription": {"retail": 3.4, "nii": 6.8, "qib": 8.9, "total": 5.8},
            "applications_count": {"retail_apps": 412500, "total_apps": 468200},
            "gmp_inr": 112,
            "gmp_pct": 17.0,
            "gmp_history": _gmp_series(657, [
                ("Nov 30", 78), ("Dec 01", 86), ("Dec 02", 95),
                ("Dec 03", 104), ("Dec 04", 110), ("Dec 05", 112),
            ]),
            "dates": {
                "open": "2026-12-03",
                "close": "2026-12-07",
                "allotment": "2026-12-08",
                "refund": "2026-12-09",
                "listing": "2026-12-10",
            },
            "allotment_live": False,
            "detected_at": None,
            "allotment_sources": [],
            "pros": {
                "en": [
                    "Leading contract topical formulations manufacturer with USFDA-approved plants.",
                    "QIB demand crossed 8.9x with strong institutional anchor participation.",
                ],
                "hi": [
                    "USFDA-अनुमोदित प्लांट्स के साथ अग्रणी कॉन्ट्रैक्ट टॉपिकल फॉर्मूलेशन निर्माता।",
                    "मजबूत संस्थागत एंकर भागीदारी के साथ QIB मांग 8.9x के पार।",
                ],
                "gu": [
                    "USFDA-મંજૂર પ્લાન્ટ્સ સાથે અગ્રણી કોન્ટ્રાક્ટ ટોપિકલ ફોર્મ્યુલેશન ઉત્પાદક.",
                    "મજબૂત સંસ્થાકીય એન્કર ભાગીદારી સાથે QIB માંગ 8.9x ને પાર.",
                ],
                "machine_translated": True,
            },
            "cons": {
                "en": [
                    "78% Offer for Sale (OFS); proceeds go to selling shareholders.",
                    "High geographic revenue concentration in North America.",
                ],
                "hi": [
                    "78% ऑफर फॉर सेल (OFS); राशि विक्रेता शेयरधारकों को जाएगी।",
                    "उत्तरी अमेरिका में उच्च राजस्व निर्भरता।",
                ],
                "gu": [
                    "78% ઓફર ફોર સેલ (OFS); રકમ વેચાણકર્તા શેરધારકોને જશે.",
                    "ઉત્તર અમેરિકા પર ઊંચી આવક નિર્ભરતા.",
                ],
                "machine_translated": True,
            },
            "sources": {
                "price_band": make_source("NSE / BSE RHP", True, ts),
                "subscription": make_source("NSE / BSE Live", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "allotment_live": make_source("KFinTech IPO List", True, ts),
            },
        },
        {
            "id": "tmc_transformers_2026",
            "name": "TMC Transformers (India) Ltd",
            "aliases": ["TMC Transformers", "TMC"],
            "isin": "INE0TMC01015",
            "category": "mainboard",
            "status": "open",
            "registrar": "MUFG Intime India",
            "adapter_id": "mufg_intime",
            "registrar_url": "https://in.mpms.mufg.com/Initial_Offer/public-issues.html",
            "bse_nse_url": "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx",
            "lot_size": 23,
            "price_min": 611,
            "price_max": 642,
            "issue_size_cr": 550.0,
            "pe_ratio": 26.8,
            "sector_pe": 33.0,
            "anchor_pct": 29.5,
            "fresh_issue_pct": 100.0,
            "market_trend_30d": 2.4,
            "subscription": {"retail": 5.1, "nii": 9.4, "qib": 4.7, "total": 6.2},
            "applications_count": {"retail_apps": 184200, "total_apps": 212400},
            "gmp_inr": 98,
            "gmp_pct": 15.3,
            "gmp_history": _gmp_series(642, [
                ("Dec 01", 65), ("Dec 02", 74), ("Dec 03", 82),
                ("Dec 04", 91), ("Dec 05", 98),
            ]),
            "dates": {
                "open": "2026-12-04",
                "close": "2026-12-08",
                "allotment": "2026-12-09",
                "refund": "2026-12-10",
                "listing": "2026-12-11",
            },
            "allotment_live": False,
            "detected_at": None,
            "allotment_sources": [],
            "pros": {
                "en": [
                    "100% fresh issue funding high-voltage grid transformer capacity.",
                    "P/E of 26.8x is below electrical equipment peer average of 33.0x.",
                ],
                "hi": [
                    "हाई-वोल्टेज ट्रांसफॉर्मर क्षमता विस्तार के लिए 100% फ्रेश इश्यू।",
                    "26.8x का P/E सेक्टर औसत 33.0x से कम है।",
                ],
                "gu": [
                    "હાઇ-વોલ્ટેજ ટ્રાન્સફોર્મર ક્ષમતા માટે 100% ફ્રેશ ઇશ્યૂ.",
                    "26.8x નો P/E સેક્ટર સરેરાશ 33.0x કરતાં ઓછો છે.",
                ],
                "machine_translated": True,
            },
            "cons": {
                "en": [
                    "Copper and CRGO steel price swings affect EBITDA margins.",
                    "Working capital intensive order book.",
                ],
                "hi": [
                    "तांबे और CRGO स्टील की कीमतों में उतार-चढ़ाव मार्जिन को प्रभावित कर सकता है।",
                    "अधिक कार्यशील पूंजी वाली ऑर्डर बुक।",
                ],
                "gu": [
                    "તાંબા અને CRGO સ્ટીલના ભાવની વધઘટ માર્જિન પર અસર કરી શકે છે.",
                    "વધુ વર્કિંગ કેપિટલ ધરાવતી ઓર્ડર બુક.",
                ],
                "machine_translated": True,
            },
            "sources": {
                "price_band": make_source("BSE RHP Filing", True, ts),
                "subscription": make_source("NSE / BSE Live", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "allotment_live": make_source("MUFG Intime IPO List", True, ts),
            },
        },
        {
            "id": "travelstack_tech_2026",
            "name": "Travelstack Tech Ltd",
            "aliases": ["Travelstack", "Travelstack Tech"],
            "isin": "INE0TST01019",
            "category": "mainboard",
            "status": "open",
            "registrar": "Bigshare Services",
            "adapter_id": "bigshare",
            "registrar_url": "https://ipo.bigshareonline.com/IPO_Status.html",
            "bse_nse_url": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
            "lot_size": 85,
            "price_min": 166,
            "price_max": 175,
            "issue_size_cr": 420.0,
            "pe_ratio": 41.5,
            "sector_pe": 36.0,
            "anchor_pct": 28.0,
            "fresh_issue_pct": 65.0,
            "market_trend_30d": 2.4,
            "subscription": {"retail": 4.2, "nii": 3.5, "qib": 1.9, "total": 3.1},
            "applications_count": {"retail_apps": 146800, "total_apps": 161500},
            "gmp_inr": 24,
            "gmp_pct": 13.7,
            "gmp_history": _gmp_series(175, [
                ("Dec 01", 15), ("Dec 02", 18), ("Dec 03", 20),
                ("Dec 04", 22), ("Dec 05", 24),
            ]),
            "dates": {
                "open": "2026-12-04",
                "close": "2026-12-08",
                "allotment": "2026-12-09",
                "refund": "2026-12-10",
                "listing": "2026-12-11",
            },
            "allotment_live": False,
            "detected_at": None,
            "allotment_sources": [],
            "pros": {
                "en": ["B2B travel SaaS gross booking value grew 31% YoY."],
                "hi": ["B2B ट्रैवल SaaS सकल बुकिंग मूल्य सालाना 31% बढ़ा।"],
                "gu": ["B2B ટ્રાવેલ SaaS ગ્રોસ બુકિંગ મૂલ્ય વાર્ષિક 31% વધ્યું."],
                "machine_translated": True,
            },
            "cons": {
                "en": ["P/E of 41.5x is richer than sector average 36.0x."],
                "hi": ["41.5x का P/E सेक्टर औसत 36.0x से महंगा है।"],
                "gu": ["41.5x નો P/E સેક્ટર સરેરાશ 36.0x કરતાં મોંઘો છે."],
                "machine_translated": True,
            },
            "sources": {
                "price_band": make_source("NSE RHP Filing", True, ts),
                "subscription": make_source("NSE / BSE Live", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "allotment_live": make_source("Bigshare IPO List", True, ts),
            },
        },
        {
            "id": "integris_medtech_2026",
            "name": "Integris Medtech Ltd",
            "aliases": ["Integris Medtech", "Integris"],
            "isin": "INE0INT01014",
            "category": "mainboard",
            "status": "open",
            "registrar": "KFin Technologies",
            "adapter_id": "kfintech",
            "registrar_url": "https://ipostatus.kfintech.com/",
            "bse_nse_url": "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx",
            "lot_size": 31,
            "price_min": 450,
            "price_max": 473,
            "issue_size_cr": 780.0,
            "pe_ratio": 31.0,
            "sector_pe": 34.0,
            "anchor_pct": 30.0,
            "fresh_issue_pct": 55.0,
            "market_trend_30d": 2.4,
            "subscription": {"retail": 2.1, "nii": 3.0, "qib": 2.2, "total": 2.4},
            "applications_count": {"retail_apps": 96400, "total_apps": 112900},
            "gmp_inr": 62,
            "gmp_pct": 13.1,
            "gmp_history": _gmp_series(473, [
                ("Dec 02", 45), ("Dec 03", 50), ("Dec 04", 58), ("Dec 05", 62),
            ]),
            "dates": {
                "open": "2026-12-04",
                "close": "2026-12-08",
                "allotment": "2026-12-09",
                "refund": "2026-12-10",
                "listing": "2026-12-12",
            },
            "allotment_live": False,
            "detected_at": None,
            "allotment_sources": [],
            "pros": {
                "en": ["Cardiovascular & surgical consumables presence across 1,400 hospitals."],
                "hi": ["1,400 अस्पतालों में कार्डियोवैस्कुलर और सर्जिकल उत्पादों की उपस्थिति।"],
                "gu": ["1,400 હોસ્પિટલોમાં કાર્ડિયોવેસ્ક્યુલર અને સર્જિકલ ઉત્પાદનોની હાજરી."],
                "machine_translated": True,
            },
            "cons": {
                "en": ["Regulatory price caps on medical devices can impact margins."],
                "hi": ["चिकित्सा उपकरणों पर नियामक मूल्य सीमा मार्जिन को प्रभावित कर सकती है।"],
                "gu": ["મેડિકલ ઉપકરણો પર નિયમનકારી ભાવ મર્યાદા માર્જિનને અસર કરી શકે છે."],
                "machine_translated": True,
            },
            "sources": {
                "price_band": make_source("BSE RHP Filing", True, ts),
                "subscription": make_source("NSE / BSE Live", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "allotment_live": make_source("KFinTech IPO List", True, ts),
            },
        },
        # --- UPCOMING ---
        {
            "id": "gujarat_victory_forgings_2026",
            "name": "Gujarat Victory Forgings Ltd",
            "aliases": ["Gujarat Victory", "GVFL"],
            "isin": "INE0GVF01016",
            "category": "mainboard",
            "status": "upcoming",
            "registrar": "MUFG Intime India",
            "adapter_id": "mufg_intime",
            "registrar_url": "https://in.mpms.mufg.com/Initial_Offer/public-issues.html",
            "bse_nse_url": "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx",
            "lot_size": 98,
            "price_min": 142,
            "price_max": 152,
            "issue_size_cr": 310.0,
            "pe_ratio": 21.4,
            "sector_pe": 27.5,
            "anchor_pct": 27.0,
            "fresh_issue_pct": 80.0,
            "market_trend_30d": 2.4,
            "subscription": {"retail": 0.0, "nii": 0.0, "qib": 0.0, "total": 0.0},
            "gmp_inr": 21,
            "gmp_pct": 13.8,
            "gmp_history": _gmp_series(152, [
                ("Dec 02", 14), ("Dec 03", 17), ("Dec 04", 19), ("Dec 05", 21),
            ]),
            "dates": {
                "open": "2026-12-07",
                "close": "2026-12-09",
                "allotment": "2026-12-10",
                "refund": "2026-12-11",
                "listing": "2026-12-14",
            },
            "allotment_live": False,
            "detected_at": None,
            "allotment_sources": [],
            "pros": {
                "en": ["Precision auto & defence forgings with 21.4x P/E vs 27.5x sector average."],
                "hi": ["27.5x सेक्टर औसत के मुकाबले 21.4x P/E पर प्रिसिजन ऑटो और डिफेंस फोर्जिंग।"],
                "gu": ["27.5x સેક્ટર સરેરાશ સામે 21.4x P/E પર પ્રિસિઝન ઓટો અને ડિફેન્સ ફોર્જિંગ."],
                "machine_translated": True,
            },
            "cons": {
                "en": ["Cyclicality in commercial vehicle demand."],
                "hi": ["कमर्शियल वाहन मांग में चक्रीय उतार-चढ़ाव।"],
                "gu": ["કોમર્શિયલ વાહન માંગમાં ચક્રીય વધઘટ."],
                "machine_translated": True,
            },
            "sources": {
                "price_band": make_source("BSE RHP Filing", True, ts),
                "subscription": make_source("Opens Dec 07", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "allotment_live": make_source("MUFG Intime IPO List", True, ts),
            },
        },
        {
            "id": "mehta_hitech_2026",
            "name": "Mehta Hitech Industries Ltd",
            "aliases": ["Mehta Hitech", "MHIL"],
            "isin": "INE0MHI01013",
            "category": "mainboard",
            "status": "upcoming",
            "registrar": "Bigshare Services",
            "adapter_id": "bigshare",
            "registrar_url": "https://ipo.bigshareonline.com/IPO_Status.html",
            "bse_nse_url": "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx",
            "lot_size": 62,
            "price_min": 225,
            "price_max": 240,
            "issue_size_cr": 260.0,
            "pe_ratio": 25.4,
            "sector_pe": 29.5,
            "anchor_pct": 26.0,
            "fresh_issue_pct": 90.0,
            "market_trend_30d": 2.4,
            "subscription": {"retail": 0.0, "nii": 0.0, "qib": 0.0, "total": 0.0},
            "gmp_inr": 32,
            "gmp_pct": 13.3,
            "gmp_history": _gmp_series(240, [
                ("Dec 02", 22), ("Dec 03", 25), ("Dec 04", 29), ("Dec 05", 32),
            ]),
            "dates": {
                "open": "2026-12-08",
                "close": "2026-12-10",
                "allotment": "2026-12-11",
                "refund": "2026-12-12",
                "listing": "2026-12-15",
            },
            "allotment_live": False,
            "detected_at": None,
            "allotment_sources": [],
            "pros": {
                "en": ["CNC & industrial automation machinery order book up 34% YoY."],
                "hi": ["CNC और औद्योगिक ऑटोमेशन मशीनरी ऑर्डर बुक सालाना 34% बढ़ी।"],
                "gu": ["CNC અને ઔદ્યોગિક ઓટોમેશન મશીનરી ઓર્ડર બુક વાર્ષિક 34% વધી."],
                "machine_translated": True,
            },
            "cons": {
                "en": ["High dependence on capital goods cycle."],
                "hi": ["पूंजीगत वस्तु चक्र पर उच्च निर्भरता।"],
                "gu": ["કેપિટલ ગુડ્સ સાયકલ પર વધુ નિર્ભરતા."],
                "machine_translated": True,
            },
            "sources": {
                "price_band": make_source("BSE RHP Filing", True, ts),
                "subscription": make_source("Opens Dec 08", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "allotment_live": make_source("Bigshare IPO List", True, ts),
            },
        },
        {
            "id": "milestone_gears_2026",
            "name": "Milestone Gears Ltd",
            "aliases": ["Milestone Gears", "MGL"],
            "isin": "INE0MGL01017",
            "category": "mainboard",
            "status": "upcoming",
            "registrar": "KFin Technologies",
            "adapter_id": "kfintech",
            "registrar_url": "https://ipostatus.kfintech.com/",
            "bse_nse_url": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
            "lot_size": 67,
            "price_min": 211,
            "price_max": 222,
            "issue_size_cr": 580.0,
            "pe_ratio": 26.2,
            "sector_pe": 30.5,
            "anchor_pct": 28.0,
            "fresh_issue_pct": 70.0,
            "market_trend_30d": 2.4,
            "subscription": {"retail": 0.0, "nii": 0.0, "qib": 0.0, "total": 0.0},
            "applications_count": {"retail_apps": 0, "total_apps": 0},
            "gmp_inr": 26,
            "gmp_pct": 11.7,
            "gmp_history": _gmp_series(222, [("Dec 03", 18), ("Dec 04", 22), ("Dec 05", 26)]),
            "dates": {
                "open": "2026-12-08",
                "close": "2026-12-10",
                "allotment": "2026-12-11",
                "refund": "2026-12-12",
                "listing": "2026-12-15",
            },
            "allotment_live": False,
            "detected_at": None,
            "allotment_sources": [],
            "pros": {"en": ["EV drivetrain gears supplier to global OEMs."], "hi": ["वैश्विक OEMs को EV गियर आपूर्तिकर्ता।"], "gu": ["વૈશ્વિક OEMs ને EV ગિયર સપ્લાયર."], "machine_translated": True},
            "cons": {"en": ["High capex cycle in FY26."], "hi": ["वित्त वर्ष 26 में उच्च कैपेक्स चक्र।"], "gu": ["નાણાકીય વર્ષ 26 માં ઊંચી કેપેક્સ સાયકલ."], "machine_translated": True},
            "sources": {
                "price_band": make_source("NSE RHP Filing", True, ts),
                "subscription": make_source("Opens Dec 08", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "allotment_live": make_source("KFinTech IPO List", True, ts),
            },
        },
        # --- CLOSED (PENDING ALLOTMENT) ---
        {
            "id": "saurashtra_precision_sme_2026",
            "name": "Saurashtra Precision Castings Ltd",
            "aliases": ["Saurashtra Precision", "SPCL"],
            "isin": "INE0SPC01014",
            "category": "sme",
            "status": "allotment_pending",
            "registrar": "Bigshare Services",
            "adapter_id": "bigshare",
            "registrar_url": "https://ipo.bigshareonline.com/IPO_Status.html",
            "bse_nse_url": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
            "lot_size": 1000,
            "price_min": 118,
            "price_max": 124,
            "issue_size_cr": 48.5,
            "pe_ratio": 17.2,
            "sector_pe": 21.0,
            "anchor_pct": 25.0,
            "fresh_issue_pct": 100.0,
            "market_trend_30d": 2.4,
            "subscription": {"retail": 19.2, "nii": 24.5, "qib": 11.4, "total": 18.6},
            "applications_count": {"retail_apps": 42800, "total_apps": 49100},
            "gmp_inr": 28,
            "gmp_pct": 22.6,
            "gmp_history": _gmp_series(124, [("Dec 01", 20), ("Dec 03", 25), ("Dec 05", 28)]),
            "dates": {
                "open": "2026-12-01",
                "close": "2026-12-03",
                "allotment": "2026-12-05",
                "refund": "2026-12-06",
                "listing": "2026-12-08",
            },
            "allotment_live": False,
            "detected_at": None,
            "allotment_sources": [],
            "pros": {"en": ["100% fresh issue; export orders grew 40% YoY."], "hi": ["100% फ्रेश इश्यू; निर्यात ऑर्डर सालाना 40% बढ़े।"], "gu": ["100% ફ્રેશ ઇશ્યૂ; નિકાસ ઓર્ડર વાર્ષિક 40% વધ્યા."], "machine_translated": True},
            "cons": {"en": ["SME minimum outlay ₹1,24,000."], "hi": ["SME न्यूनतम निवेश ₹1,24,000।"], "gu": ["SME લઘુત્તમ રોકાણ ₹1,24,000."], "machine_translated": True},
            "sources": {
                "price_band": make_source("NSE Emerge RHP", True, ts),
                "subscription": make_source("NSE Emerge Final", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "allotment_live": make_source("Bigshare IPO List", True, ts),
            },
        },
        # --- CLOSED (ALLOTMENT) ---
        {
            "id": "bharat_grid_2026",
            "name": "Bharat Grid Energy Ltd",
            "aliases": ["Bharat Grid", "BGEL"],
            "isin": "INE0BGE01018",
            "category": "mainboard",
            "status": "allotment_out",
            "registrar": "KFin Technologies",
            "adapter_id": "kfintech",
            "registrar_url": "https://ipostatus.kfintech.com/",
            "bse_nse_url": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
            "lot_size": 35,
            "price_min": 405,
            "price_max": 426,
            "issue_size_cr": 1850.0,
            "pe_ratio": 24.5,
            "sector_pe": 29.0,
            "anchor_pct": 30.0,
            "fresh_issue_pct": 72.0,
            "market_trend_30d": 2.4,
            "subscription": {"retail": 14.2, "nii": 28.6, "qib": 42.1, "total": 26.4},
            "applications_count": {"retail_apps": 912000, "total_apps": 994000},
            "gmp_inr": 95,
            "gmp_pct": 22.3,
            "gmp_history": _gmp_series(426, [
                ("Nov 28", 68), ("Nov 29", 74), ("Nov 30", 80),
                ("Dec 01", 88), ("Dec 02", 92), ("Dec 04", 95),
            ]),
            "dates": {
                "open": "2026-11-30",
                "close": "2026-12-02",
                "allotment": "2026-12-03",
                "refund": "2026-12-04",
                "listing": "2026-12-06",
            },
            "allotment_live": True,
            "detected_at": ts,
            "allotment_sources": ["registrar_ipo_list", "nse_basis_of_allotment"],
            "pros": {
                "en": ["3-year revenue CAGR of 26% across state transmission contracts."],
                "hi": ["राज्य ट्रांसमिशन अनुबंधों में 3 साल का राजस्व CAGR 26% रहा।"],
                "gu": ["રાજ્ય ટ્રાન્સમિશન કોન્ટ્રાક્ટ્સમાં 3 વર્ષનો આવક CAGR 26% રહ્યો."],
                "machine_translated": True,
            },
            "cons": {
                "en": ["Top 3 state utilities contribute 64% of receivables."],
                "hi": ["शीर्ष 3 राज्य उपयोगिताएँ प्राप्तियों का 64% हिस्सा रखती हैं।"],
                "gu": ["ટોચની 3 રાજ્ય યુટિલિટીઝ પ્રાપ્ય રકમનો 64% હિસ્સો ધરાવે છે."],
                "machine_translated": True,
            },
            "sources": {
                "price_band": make_source("NSE RHP Filing", True, ts),
                "subscription": make_source("NSE / BSE Final", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "allotment_live": make_source("KFinTech IPO List & NSE", True, ts),
            },
        },
        # --- LISTED (WITH LISTING PRICE + CURRENT PRICE) ---
        {
            "id": "deccan_medtech_2026",
            "name": "Deccan MedTech Diagnostics Ltd",
            "aliases": ["Deccan MedTech", "DMDL"],
            "isin": "INE0DMD01019",
            "category": "mainboard",
            "status": "listed",
            "registrar": "Skyline Financial Services",
            "adapter_id": "skyline",
            "registrar_url": "https://www.skylinerta.com/ipo.php",
            "bse_nse_url": "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx",
            "lot_size": 45,
            "price_min": 310,
            "price_max": 325,
            "issue_size_cr": 610.0,
            "pe_ratio": 27.0,
            "sector_pe": 31.0,
            "anchor_pct": 30.0,
            "fresh_issue_pct": 60.0,
            "market_trend_30d": 1.9,
            "subscription": {"retail": 18.5, "nii": 35.0, "qib": 52.0, "total": 31.2},
            "applications_count": {"retail_apps": 584000, "total_apps": 642000},
            "gmp_inr": 72,
            "gmp_pct": 22.2,
            "gmp_history": _gmp_series(325, [
                ("Nov 16", 48), ("Nov 18", 55), ("Nov 20", 64), ("Nov 24", 72),
            ]),
            "listing_price": 402.0,
            "current_price": 428.5,
            "dates": {
                "open": "2026-11-18",
                "close": "2026-11-20",
                "allotment": "2026-11-21",
                "refund": "2026-11-22",
                "listing": "2026-11-25",
            },
            "allotment_live": True,
            "detected_at": "2026-11-21T14:15:00Z",
            "allotment_sources": ["registrar_ipo_list", "bse_basis_of_allotment"],
            "pros": {
                "en": ["Strong diagnostic hub network across 90 tier-2 cities."],
                "hi": ["90 टियर-2 शहरों में मजबूत डायग्नोस्टिक हब नेटवर्क।"],
                "gu": ["90 ટાયર-2 શહેરોમાં મજબૂત ડાયગ્નોસ્ટિક હબ નેટવર્ક."],
                "machine_translated": True,
            },
            "cons": {
                "en": ["40% Offer for Sale by early PE investors."],
                "hi": ["प्रारंभिक PE निवेशकों द्वारा 40% ऑफर फॉर सेल।"],
                "gu": ["પ્રારંભિક PE રોકાણકારો દ્વારા 40% ઓફર ફોર સેલ."],
                "machine_translated": True,
            },
            "sources": {
                "price_band": make_source("BSE RHP Filing", True, ts),
                "subscription": make_source("BSE / NSE Final", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "listing_price": make_source("NSE Listing Data", True, ts),
                "current_price": make_source("NSE / BSE EOD Price", True, ts),
                "allotment_live": make_source("Skyline IPO List & BSE", True, ts),
            },
        },
        {
            "id": "aura_foods_2026",
            "name": "Aura Foods Ltd",
            "aliases": ["Aura Foods"],
            "isin": "INE0AUR01011",
            "category": "mainboard",
            "status": "listed",
            "registrar": "Cameo Corporate Services",
            "adapter_id": "cameo",
            "registrar_url": "https://ipo.cameoindia.com/",
            "bse_nse_url": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
            "lot_size": 52,
            "price_min": 266,
            "price_max": 280,
            "issue_size_cr": 480.0,
            "pe_ratio": 25.0,
            "sector_pe": 32.0,
            "anchor_pct": 28.0,
            "fresh_issue_pct": 75.0,
            "market_trend_30d": 1.9,
            "subscription": {"retail": 12.4, "nii": 22.1, "qib": 36.5, "total": 21.8},
            "applications_count": {"retail_apps": 445000, "total_apps": 489000},
            "gmp_inr": 60,
            "gmp_pct": 21.4,
            "gmp_history": _gmp_series(280, [
                ("Nov 08", 38), ("Nov 10", 45), ("Nov 12", 52), ("Nov 15", 60),
            ]),
            "listing_price": 348.6,
            "current_price": 361.2,
            "dates": {
                "open": "2026-11-10",
                "close": "2026-11-12",
                "allotment": "2026-11-13",
                "refund": "2026-11-14",
                "listing": "2026-11-16",
            },
            "allotment_live": True,
            "detected_at": "2026-11-13T14:00:00Z",
            "allotment_sources": ["registrar_ipo_list"],
            "pros": {
                "en": ["Packaged spices & exports margin expanded 180 bps in FY26."],
                "hi": ["वित्त वर्ष 26 में पैकेज्ड मसालों और निर्यात का मार्जिन 180 bps बढ़ा।"],
                "gu": ["નાણાકીય વર્ષ 26 માં પેકેજ્ડ મસાલા અને નિકાસનું માર્જિન 180 bps વધ્યું."],
                "machine_translated": True,
            },
            "cons": {
                "en": ["Agri-commodity seasonal cost fluctuations."],
                "hi": ["कृषि जिंसों की मौसमी लागत में उतार-चढ़ाव।"],
                "gu": ["કૃષિ કોમોડિટીની મોસમી કિંમતોમાં વધઘટ."],
                "machine_translated": True,
            },
            "sources": {
                "price_band": make_source("NSE RHP Filing", True, ts),
                "subscription": make_source("NSE Final", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "listing_price": make_source("NSE Listing Data", True, ts),
                "current_price": make_source("NSE / BSE EOD Price", True, ts),
                "allotment_live": make_source("Cameo IPO List", True, ts),
            },
        },
        {
            "id": "foodlink_fb_2026",
            "name": "Foodlink F&B Holdings (India) Ltd",
            "aliases": ["Foodlink F&B", "Foodlink"],
            "isin": "INE0FLK01012",
            "category": "mainboard",
            "status": "listed",
            "registrar": "MUFG Intime India",
            "adapter_id": "mufg_intime",
            "registrar_url": "https://in.mpms.mufg.com/Initial_Offer/public-issues.html",
            "bse_nse_url": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
            "lot_size": 78,
            "price_min": 181,
            "price_max": 191,
            "issue_size_cr": 410.0,
            "pe_ratio": 29.5,
            "sector_pe": 34.0,
            "anchor_pct": 28.0,
            "fresh_issue_pct": 68.0,
            "market_trend_30d": 2.2,
            "subscription": {"retail": 7.1, "nii": 2.8, "qib": 1.6, "total": 3.1},
            "applications_count": {"retail_apps": 245000, "total_apps": 261400},
            "gmp_inr": 4,
            "gmp_pct": 2.1,
            "gmp_history": _gmp_series(191, [("Nov 28", 8), ("Nov 30", 6), ("Dec 02", 4)]),
            "listing_price": 192.0,
            "current_price": 191.7,
            "dates": {
                "open": "2026-11-26",
                "close": "2026-11-28",
                "allotment": "2026-11-30",
                "refund": "2026-12-01",
                "listing": "2026-12-03",
            },
            "allotment_live": True,
            "detected_at": "2026-11-30T15:30:00Z",
            "allotment_sources": ["registrar_ipo_list", "nse_basis_of_allotment"],
            "pros": {"en": ["Luxury catering & cloud-kitchen brand presence."], "hi": ["लग्ज़री कैटरिंग और क्लाउड-किचन ब्रांड उपस्थिति।"], "gu": ["લક્ઝરી કેટરિંગ અને ક્લાઉડ-કિચન બ્રાન્ડ હાજરી."], "machine_translated": True},
            "cons": {"en": ["Modest QIB subscription (1.6x) led to flat listing."], "hi": ["मध्यम QIB सब्सक्रिप्शन (1.6x) के कारण सपाट लिस्टिंग।"], "gu": ["સામાન્ય QIB સબસ્ક્રિપ્શન (1.6x) ને કારણે ફ્લેટ લિસ્ટિંગ."], "machine_translated": True},
            "sources": {
                "price_band": make_source("NSE / BSE RHP", True, ts),
                "subscription": make_source("NSE Final", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "listing_price": make_source("NSE Listing Data", True, ts),
                "current_price": make_source("NSE / BSE EOD Price", True, ts),
                "allotment_live": make_source("MUFG Intime IPO List", True, ts),
            },
        },
        {
            "id": "mahanadi_coalfields_2026",
            "name": "Mahanadi Coalfields Ltd",
            "aliases": ["Mahanadi Coalfields", "MCL"],
            "isin": "INE0MCL01018",
            "category": "mainboard",
            "status": "listed",
            "registrar": "KFin Technologies",
            "adapter_id": "kfintech",
            "registrar_url": "https://ipostatus.kfintech.com/",
            "bse_nse_url": "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx",
            "lot_size": 110,
            "price_min": 129,
            "price_max": 136,
            "issue_size_cr": 4200.0,
            "pe_ratio": 12.4,
            "sector_pe": 15.0,
            "anchor_pct": 25.0,
            "fresh_issue_pct": 0.0,
            "market_trend_30d": 1.8,
            "subscription": {"retail": 1.8, "nii": 1.2, "qib": 1.4, "total": 1.5},
            "applications_count": {"retail_apps": 318000, "total_apps": 334500},
            "gmp_inr": -2,
            "gmp_pct": -1.5,
            "gmp_history": _gmp_series(136, [("Nov 20", 3), ("Nov 22", 0), ("Nov 25", -2)]),
            "listing_price": 134.0,
            "current_price": 132.5,
            "dates": {
                "open": "2026-11-20",
                "close": "2026-11-22",
                "allotment": "2026-11-24",
                "refund": "2026-11-25",
                "listing": "2026-11-27",
            },
            "allotment_live": True,
            "detected_at": "2026-11-24T16:00:00Z",
            "allotment_sources": ["registrar_ipo_list", "bse_basis_of_allotment"],
            "pros": {"en": ["High dividend yield PSU coal producer."], "hi": ["उच्च लाभांश उपज वाला PSU कोयला उत्पादक।"], "gu": ["ઊંચું ડિવિડન્ડ યીલ્ડ ધરાવતું PSU કોલસા ઉત્પાદક."], "machine_translated": True},
            "cons": {"en": ["100% OFS by government; muted 1.5x subscription."], "hi": ["सरकार द्वारा 100% OFS; कम 1.5x सब्सक्रिप्शन।"], "gu": ["સરકાર દ્વારા 100% OFS; ઓછું 1.5x સબસ્ક્રિપ્શન."], "machine_translated": True},
            "sources": {
                "price_band": make_source("BSE RHP Filing", True, ts),
                "subscription": make_source("NSE / BSE Final", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "listing_price": make_source("BSE Listing Data", True, ts),
                "current_price": make_source("NSE / BSE EOD Price", True, ts),
                "allotment_live": make_source("KFinTech IPO List", True, ts),
            },
        },
        {
            "id": "crystal_crop_2026",
            "name": "Crystal Crop Protection Ltd",
            "aliases": ["Crystal Crop", "CCPL"],
            "isin": "INE0CCP01015",
            "category": "mainboard",
            "status": "listed",
            "registrar": "MUFG Intime India",
            "adapter_id": "mufg_intime",
            "registrar_url": "https://in.mpms.mufg.com/Initial_Offer/public-issues.html",
            "bse_nse_url": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
            "lot_size": 55,
            "price_min": 258,
            "price_max": 272,
            "issue_size_cr": 980.0,
            "pe_ratio": 22.8,
            "sector_pe": 28.0,
            "anchor_pct": 30.0,
            "fresh_issue_pct": 58.0,
            "market_trend_30d": 1.8,
            "subscription": {"retail": 11.4, "nii": 21.8, "qib": 24.6, "total": 17.1},
            "applications_count": {"retail_apps": 685000, "total_apps": 742000},
            "gmp_inr": 14,
            "gmp_pct": 5.1,
            "gmp_history": _gmp_series(272, [("Nov 18", 18), ("Nov 20", 16), ("Nov 24", 14)]),
            "listing_price": 278.0,
            "current_price": 277.9,
            "dates": {
                "open": "2026-11-19",
                "close": "2026-11-21",
                "allotment": "2026-11-23",
                "refund": "2026-11-24",
                "listing": "2026-11-26",
            },
            "allotment_live": True,
            "detected_at": "2026-11-23T15:00:00Z",
            "allotment_sources": ["registrar_ipo_list", "nse_basis_of_allotment"],
            "pros": {"en": ["Broad agrochemical formulation portfolio across India."], "hi": ["पूरे भारत में व्यापक एग्रोकेमिकल फॉर्मूलेशन पोर्टफोलियो।"], "gu": ["સમગ્ર ભારતમાં વિશાળ એગ્રોકેમિકલ ફોર્મ્યુલેશન પોર્ટફોલિયો."], "machine_translated": True},
            "cons": {"en": ["Monsoon variability impacts Kharif demand."], "hi": ["मानसून में उतार-चढ़ाव खरीफ मांग को प्रभावित करता है।"], "gu": ["ચોમાસાની વધઘટ ખરીફ માંગને અસર કરે છે."], "machine_translated": True},
            "sources": {
                "price_band": make_source("NSE RHP Filing", True, ts),
                "subscription": make_source("NSE / BSE Final", True, ts),
                "gmp": make_source("Unofficial Grey Market", False, ts),
                "listing_price": make_source("NSE Listing Data", True, ts),
                "current_price": make_source("NSE / BSE EOD Price", True, ts),
                "allotment_live": make_source("MUFG Intime IPO List", True, ts),
            },
        },
        # --- 6-MONTH ARCHIVE (JUL–NOV 2026, LISTED / ALLOTMENT OUT) ---
        _historical_listed_ipo(
            ipo_id="matangi_rubber_2026",
            name="Matangi Rubber Ltd",
            aliases=["Matangi Rubber", "MRL", "2026"],
            category="mainboard",
            registrar="Bigshare Services",
            adapter_id="bigshare",
            registrar_url="https://ipo.bigshareonline.com/IPO_Status.html",
            lot_size=14,
            price_min=1025,
            price_max=1079,
            issue_size_cr=640.0,
            sub_retail=16.4,
            sub_nii=38.2,
            sub_qib=54.0,
            sub_total=33.8,
            gmp_inr=165,
            listing_price=1254.0,
            current_price=1288.0,
            open_dt="2026-11-30",
            close_dt="2026-12-02",
            allot_dt="2026-12-03",
            list_dt="2026-12-05",
            ts=ts,
        ),
        _historical_listed_ipo(
            ipo_id="aj_packaging_sme_2026",
            name="A J Packaging Ltd",
            aliases=["A J Packaging", "AJ Packaging", "SME"],
            category="sme",
            registrar="MUFG Intime India",
            adapter_id="mufg_intime",
            registrar_url="https://in.mpms.mufg.com/Initial_Offer/public-issues.html",
            lot_size=1000,
            price_min=112,
            price_max=118,
            issue_size_cr=34.2,
            sub_retail=28.1,
            sub_nii=41.5,
            sub_qib=15.0,
            sub_total=27.4,
            gmp_inr=22,
            listing_price=141.0,
            current_price=146.5,
            open_dt="2026-11-28",
            close_dt="2026-12-01",
            allot_dt="2026-12-02",
            list_dt="2026-12-04",
            ts=ts,
        ),
        _historical_listed_ipo(
            ipo_id="sahasra_electronics_oct_2026",
            name="Sahasra Electronics Solutions Ltd",
            aliases=["Sahasra Electronics", "October 2026"],
            category="mainboard",
            registrar="Bigshare Services",
            adapter_id="bigshare",
            registrar_url="https://ipo.bigshareonline.com/IPO_Status.html",
            lot_size=50,
            price_min=269,
            price_max=283,
            issue_size_cr=515.0,
            sub_retail=21.2,
            sub_nii=45.0,
            sub_qib=62.5,
            sub_total=39.4,
            gmp_inr=85,
            listing_price=382.0,
            current_price=404.0,
            open_dt="2026-10-14",
            close_dt="2026-10-16",
            allot_dt="2026-10-19",
            list_dt="2026-10-21",
            ts=ts,
        ),
        _historical_listed_ipo(
            ipo_id="kalyani_power_sep_2026",
            name="Kalyani Power Transmission Ltd",
            aliases=["Kalyani Power", "September 2026"],
            category="mainboard",
            registrar="KFin Technologies",
            adapter_id="kfintech",
            registrar_url="https://ipostatus.kfintech.com/",
            lot_size=34,
            price_min=415,
            price_max=438,
            issue_size_cr=1120.0,
            sub_retail=12.8,
            sub_nii=26.4,
            sub_qib=48.1,
            sub_total=26.9,
            gmp_inr=68,
            listing_price=512.0,
            current_price=529.0,
            open_dt="2026-09-21",
            close_dt="2026-09-23",
            allot_dt="2026-09-24",
            list_dt="2026-09-28",
            ts=ts,
        ),
        _historical_listed_ipo(
            ipo_id="navkar_polymers_aug_2026",
            name="Navkar Specialty Polymers Ltd",
            aliases=["Navkar Polymers", "August 2026"],
            category="mainboard",
            registrar="MUFG Intime India",
            adapter_id="mufg_intime",
            registrar_url="https://in.mpms.mufg.com/Initial_Offer/public-issues.html",
            lot_size=68,
            price_min=205,
            price_max=216,
            issue_size_cr=460.0,
            sub_retail=9.4,
            sub_nii=18.0,
            sub_qib=31.2,
            sub_total=18.5,
            gmp_inr=30,
            listing_price=249.0,
            current_price=241.5,
            open_dt="2026-08-18",
            close_dt="2026-08-20",
            allot_dt="2026-08-21",
            list_dt="2026-08-25",
            ts=ts,
        ),
        _historical_listed_ipo(
            ipo_id="mahaveer_infra_jul_2026",
            name="Mahaveer Infra Engineering Ltd",
            aliases=["Mahaveer Infra", "July 2026"],
            category="mainboard",
            registrar="Skyline Financial Services",
            adapter_id="skyline",
            registrar_url="https://www.skylinerta.com/ipo.php",
            lot_size=40,
            price_min=352,
            price_max=370,
            issue_size_cr=740.0,
            sub_retail=7.6,
            sub_nii=14.5,
            sub_qib=22.4,
            sub_total=13.9,
            gmp_inr=42,
            listing_price=415.0,
            current_price=432.0,
            open_dt="2026-07-14",
            close_dt="2026-07-16",
            allot_dt="2026-07-17",
            list_dt="2026-07-21",
            ts=ts,
        ),
        {
            "id": "muthoot_mercantile_ncd_2026",
            "name": "Muthoot Mercantile Ltd (NCD)",
            "aliases": ["Muthoot Mercantile", "MML NCD"],
            "isin": "INE0MML07015",
            "category": "ncd",
            "status": "open",
            "registrar": "KFin Technologies",
            "adapter_id": "kfintech",
            "registrar_url": "https://ipostatus.kfintech.com/",
            "bse_nse_url": "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx",
            "lot_size": 10,
            "price_min": 1000,
            "price_max": 1000,
            "issue_size_cr": 150.0,
            "pe_ratio": 14.0,
            "sector_pe": 16.0,
            "anchor_pct": 0.0,
            "fresh_issue_pct": 100.0,
            "market_trend_30d": 1.2,
            "subscription": {"retail": 1.4, "nii": 1.1, "qib": 1.0, "total": 1.2},
            "applications_count": {"retail_apps": 18400, "total_apps": 21200},
            "gmp_inr": 0,
            "gmp_pct": 0.0,
            "gmp_history": _gmp_series(1000, [("Dec 03", 0), ("Dec 05", 0)]),
            "dates": {
                "open": "2026-12-03",
                "close": "2026-12-11",
                "allotment": "2026-12-14",
                "refund": "2026-12-15",
                "listing": "2026-12-16",
            },
            "allotment_live": False,
            "detected_at": None,
            "allotment_sources": [],
            "pros": {
                "en": ["Fixed-coupon secured non-convertible debentures (BSE Debt listing)."],
                "hi": ["फिक्स्ड-कूपन सिक्योर्ड NCD (BSE डेट लिस्टिंग)।"],
                "gu": ["ફિક્સ્ડ-કૂપન સિક્યોર્ડ NCD (BSE ડેટ લિસ્ટિંગ)."],
                "machine_translated": True,
            },
            "cons": {
                "en": ["Lower secondary-market liquidity compared to equity IPOs."],
                "hi": ["इक्विटी IPO की तुलना में सेकेंडरी मार्केट में कम लिक्विडिटी।"],
                "gu": ["ઇક્વિટી IPO ની સરખામણીમાં સેકન્ડરી માર્કેટમાં ઓછી લિક્વિડિટી."],
                "machine_translated": True,
            },
            "sources": {
                "price_band": make_source("BSE Debt Offer Doc", True, ts),
                "subscription": make_source("BSE Live Bidding", True, ts),
                "gmp": make_source("Not Applicable (NCD)", False, ts),
                "allotment_live": make_source("KFinTech IPO List", True, ts),
            },
        },
    ]


def check_allotment_live_on_registrar(
    ipo: dict[str, Any],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    page_cache: dict[str, tuple[bool, str, str | None]] | None = None,
) -> tuple[bool, str | None]:
    """Polite check of registrar IPO dropdown/list (no PAN, no captcha), cached per endpoint."""
    adapter_id = ipo.get("adapter_id", "")
    endpoint = REGISTRAR_LIST_ENDPOINTS.get(adapter_id)
    if not endpoint:
        return False, None

    urls = [endpoint["url"], *endpoint.get("alt_urls", [])]
    html_lower = ""
    last_err: str | None = None

    for url in urls:
        if page_cache is not None and url in page_cache:
            ok, cached_text, cached_err = page_cache[url]
        else:
            res = polite_fetch(url, robots=robots, limiter=limiter, timeout=6.0)
            ok = res.ok
            cached_text = res.text.lower() if res.ok else ""
            cached_err = None if res.ok else res.error
            if page_cache is not None:
                page_cache[url] = (ok, cached_text, cached_err)
        if ok and cached_text:
            html_lower = cached_text
            last_err = None
            break
        last_err = cached_err

    if not html_lower:
        return False, last_err

    for alias in [ipo.get("name", ""), *ipo.get("aliases", [])]:
        clean = re.sub(r"\s+(ltd|limited)\.?$", "", alias.strip().lower())
        if len(clean) >= 5 and clean in html_lower:
            return True, None
    return False, None


def _ipoji_url(ipo: dict[str, Any]) -> str:
    return f"https://www.ipoji.com/ipo/{ipo['id'].replace('_', '-')}-ipo"


IPOPREMIUM_HOME = "https://www.ipopremium.in/"


def _ipopremium_url(ipo: dict[str, Any], home: str) -> str | None:
    """This IPO's page, from the site's home page. Its names can be shorter or longer than ours."""
    slug = ipo["id"].replace("_", "-")
    for url, theirs in re.findall(r'href="(https://www\.ipopremium\.in/view/ipo/\d+/([a-z0-9-]+))"', home):
        theirs = re.sub(r"-(ltd|limited)$", "", theirs)
        short, long = sorted((slug, theirs), key=len)
        if short == long or (len(short) >= 8 and long.startswith(short + "-")):
            return url
    return None


def find_anchor_file(ipo: dict[str, Any], robots: RobotsChecker, limiter: DomainRateLimiter) -> str | None:
    """The anchor list's own file: the exchange's link on IPOji, else IPO Premium's copy.

    8 Dec 2026: IPO Premium had an SME's list while IPOji and InvestorGain did not.
    """
    res = polite_fetch(_ipoji_url(ipo), robots=robots, limiter=limiter, timeout=10.0)
    if res.ok and (found := anchor_file_url(res.text)):
        return found
    home = polite_fetch(IPOPREMIUM_HOME, robots=robots, limiter=limiter, timeout=10.0)
    url = _ipopremium_url(ipo, home.text) if home.ok else None
    res = polite_fetch(url, robots=robots, limiter=limiter, timeout=10.0) if url else None
    m = re.search(r'href="(https://assets\.ipopremium\.in/[^"]*anchor[^"]*\.(?:pdf|zip))"', res.text, re.I) if res and res.ok else None
    return m.group(1) if m else None


def _check_allotment_badges(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    previous_by_id: dict[str, dict[str, Any]],
    now_utc: datetime | None = None,
) -> None:
    """Backup for registrars that block us: IPOji's own "Allotment Out" label, from the allotment day on."""
    today = (now_utc or datetime.now(timezone.utc)).astimezone(IST).date().isoformat()
    for ipo in ipos:
        due = str((ipo.get("dates") or {}).get("allotment") or "9999")[:10] <= today
        if ipo.get("status") != "allotment_pending" or not due or previous_by_id.get(ipo["id"], {}).get("allotment_live"):
            continue
        url = _ipoji_url(ipo)
        res = polite_fetch(url, robots=robots, limiter=limiter, timeout=10.0)
        slug = url.rsplit("/", 1)[1]
        if res.ok and re.search(rf'data-ipo-slug="{re.escape(slug)}"\s+data-ipo-status="Allotment Out"', res.text):
            ipo["allotment_live"] = True
            ipo["status"] = "allotment_out"
            ipo["detected_at"] = ipo.get("detected_at") or ts
            ipo["allotment_sources"] = sorted(set(ipo.get("allotment_sources", []) + ["ipoji_status"]))
            ipo.setdefault("sources", {})["allotment_live"] = make_source("IPOji status (unofficial)", False, ts)


def _check_bse_allotment_notices(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    live_errors: list[str],
) -> None:
    """Checks BSE Basis of Allotment corporate announcements when allowed."""
    res = polite_fetch(BSE_ANNOUNCEMENTS_ENDPOINT, robots=robots, limiter=limiter, timeout=6.0)
    if not res.ok:
        live_errors.append(f"BSE Announcements: {res.error}")
        return
    text_lower = res.text.lower()
    if "basis of allotment" not in text_lower and "allotment" not in text_lower:
        return
    for ipo in ipos:
        if ipo.get("status") not in ("open", "allotment_pending") or ipo.get("allotment_live"):
            continue
        for alias in [ipo.get("name", ""), *ipo.get("aliases", [])]:
            clean = re.sub(r"\s+(ltd|limited)\.?$", "", alias.strip().lower())
            if len(clean) >= 5 and clean in text_lower:
                ipo["allotment_live"] = True
                ipo["status"] = "allotment_out"
                ipo["detected_at"] = ipo.get("detected_at") or ts
                ipo["allotment_sources"] = sorted(set(ipo.get("allotment_sources", []) + ["bse_basis_of_allotment"]))
                ipo["sources"]["allotment_live"] = make_source("BSE Allotment Notice", True, ts)
                break


def validate_ipos_payload(data: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("ipos"), list) or not data["ipos"]:
        return ["ipos payload must be a non-empty object with 'ipos' list"]
    for idx, ipo in enumerate(data["ipos"]):
        if not ipo.get("id") or not ipo.get("name"):
            errors.append(f"IPO[{idx}] missing id or name")
        pmin = ipo.get("price_min")
        pmax = ipo.get("price_max")
        lot = ipo.get("lot_size")
        if pmin is None or pmax is None or pmin < 0 or pmax < pmin:  # 0 = not announced yet
            errors.append(f"IPO[{idx}] invalid price band: {pmin}-{pmax}")
        if lot is None or lot < 0:
            errors.append(f"IPO[{idx}] invalid lot_size: {lot}")
        sub = ipo.get("subscription", {})
        for k in ("retail", "nii", "qib", "total"):
            if sub.get(k, 0) < 0:
                errors.append(f"IPO[{idx}] negative subscription {k}")
        if not isinstance(ipo.get("sources"), dict) or not ipo["sources"]:
            errors.append(f"IPO[{idx}] missing sources metadata")
        if "subscription_detail" in ipo and not isinstance(ipo["subscription_detail"], list):
            errors.append(f"IPO[{idx}] invalid subscription_detail")
        if "lot_distribution" in ipo and not isinstance(ipo["lot_distribution"], dict):
            errors.append(f"IPO[{idx}] invalid lot_distribution")
        if ipo.get("status") == "listed" and not ipo.get("listing_price"):
            errors.append(f"IPO[{idx}] listed IPO missing listing_price")
    return errors


def _normalize_company_name(name: str) -> str:
    return re.sub(r"\s+(ltd|limited)\.?$", "", name.strip().lower())


def _append_live_exchange_ipos(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    live_errors: list[str],
) -> None:
    """Fetches live IPOs from BSE & NSE endpoints when allowed by robots.txt."""
    existing_norms = {_normalize_company_name(existing["name"]) for existing in ipos}
    for url in (*NSE_LIVE_ENDPOINTS, BSE_LIVE_ENDPOINT):
        res = polite_fetch(url, robots=robots, limiter=limiter, timeout=8.0)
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


def _sync_live_registrar_dropdowns(
    ipos: list[dict[str, Any]],
    ts: str,
    registrar_health: dict[str, dict[str, Any]],
    live_errors: list[str],
    only: set[str] | None = None,
) -> None:
    """Polls the 4 verified registrar company-list endpoints (or `only` some) and binds live IDs."""
    import urllib.request

    ua = (
        "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0.0.0 Mobile Safari/537.36"
    )
    live_by_adapter: dict[str, list[tuple[str, str]]] = {}

    def _get(url: str, headers: dict[str, str] | None = None, data: bytes | None = None) -> str:
        req = urllib.request.Request(url, data=data, headers={"User-Agent": ua, **(headers or {})})
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.read().decode("utf-8", "ignore")

    loaders = {
        "mufg_intime": lambda: re.findall(
            r"<company_id>(\d+)</company_id>.*?<companyname>(.*?)</companyname>",
            json.loads(_get("https://in.mpms.mufg.com/Initial_Offer/IPO.aspx/GetDetails", {"Content-Type": "application/json"}, b"{}")).get("d", ""),
            re.S,
        ),
        "bigshare": lambda: [
            (cid, name.strip())
            for cid, name in re.findall(
                r'<option[^>]*value=["\']([^"\']+)["\'][^>]*>([^<]+)</option>',
                (re.search(r'<select[^>]*id=["\']ddlCompany["\'][^>]*>(.*?)</select>', _get("https://ipo.bigshareonline.com/IPO_Status.html"), re.S | re.I) or type("", (), {"group": lambda *_: ""})()).group(1),
                re.I,
            )
            if cid and cid != "0" and "select" not in name.lower()
        ],
        "skyline": lambda: [
            (cid, name.strip())
            for cid, name in re.findall(
                r'<option[^>]*value=["\']([^"\']+)["\'][^>]*>([^<]+)</option>',
                (re.search(r'<select[^>]*id=["\']company["\'][^>]*>(.*?)</select>', _get("https://www.skylinerta.com/display_application.php"), re.S | re.I) or type("", (), {"group": lambda *_: ""})()).group(1),
                re.I,
            )
            if cid and cid != "0" and "select" not in name.lower()
        ],
    }

    for aid, fn in loaders.items():
        if only is not None and aid not in only:
            continue
        try:
            opts = fn()
            live_by_adapter[aid] = [(cid.strip(), cname.strip()) for cid, cname in opts]
            registrar_health[aid] = {"name": REGISTRAR_LIST_ENDPOINTS[aid]["name"], "ok": True, "error": None, "at": ts}
        except Exception as exc:
            registrar_health[aid] = {"name": REGISTRAR_LIST_ENDPOINTS[aid]["name"], "ok": False, "error": str(exc), "at": ts}
            live_errors.append(f"{aid}: {exc}")

    try:
        if only is not None and "kfintech" not in only:
            return _bind_registrar_matches(ipos, live_by_adapter, ts)
        manifest = json.loads(_get("https://ipostatus.kfintech.com/asset-manifest.json", {"Referer": "https://ipostatus.kfintech.com/"}))
        main_js = manifest.get("files", {}).get("main.js", "").lstrip("./")
        if main_js:
            js = _get(f"https://ipostatus.kfintech.com/{main_js}", {"Referer": "https://ipostatus.kfintech.com/"})
            m = re.search(r"""JSON\.parse\('(\[\{"clientId".*?\])'\)""", js)
            if m:
                rows = json.loads(m.group(1))
                live_by_adapter["kfintech"] = [(str(x["clientId"]), str(x["name"])) for x in rows if x.get("clientId")]
                registrar_health["kfintech"] = {"name": REGISTRAR_LIST_ENDPOINTS["kfintech"]["name"], "ok": True, "error": None, "at": ts}
    except Exception as exc:
        registrar_health["kfintech"] = {"name": REGISTRAR_LIST_ENDPOINTS["kfintech"]["name"], "ok": False, "error": str(exc), "at": ts}
        live_errors.append(f"kfintech: {exc}")

    _bind_registrar_matches(ipos, live_by_adapter, ts)


def keep_allotment_out(ipos: list[dict[str, Any]], previous_by_id: dict[str, dict[str, Any]], today: date) -> None:
    """Once out, allotment stays out: a registrar site that stops answering must not undo it."""
    for ipo in ipos:
        prev = previous_by_id.get(ipo["id"], {})
        due = str((ipo.get("dates") or {}).get("allotment") or "9999")[:10] <= today.isoformat()
        if prev.get("allotment_live") and due and ipo.get("status") == "allotment_pending":
            ipo["status"] = "allotment_out"
            for key in ("allotment_live", "detected_at", "allotment_sources", "registrar_company_id"):
                if prev.get(key):
                    ipo[key] = prev[key]


def _bind_registrar_matches(
    ipos: list[dict[str, Any]],
    live_by_adapter: dict[str, list[tuple[str, str]]],
    ts: str,
    now_utc: datetime | None = None,
) -> None:
    """Binds registrar company IDs and flips allotment_live conservatively.

    IPOs without a known registrar (e.g. from the GMP report) are matched against every
    registrar's list, which also discovers their registrar. Registrars often list a company
    while bidding is still open, so "listed in dropdown" only means allotment is out once the
    issue has closed and its basis-of-allotment date has arrived.
    """
    today = (now_utc or datetime.now(timezone.utc)).astimezone(IST).date()
    index = {
        aid: {normalize_name(re.sub(r"\s*-\s*sme\s*ipo$", "", html.unescape(cname), flags=re.I)): cid for cid, cname in opts}
        for aid, opts in live_by_adapter.items()
    }
    for ipo in ipos:
        target = normalize_name(ipo.get("name", ""))
        if len(target) < 5:
            continue
        known = ipo.get("adapter_id", "")
        candidates = [known] if known in index else list(index)
        aid = next((a for a in candidates if target in index[a]), None)
        if aid is None:
            continue
        ipo["registrar_company_id"] = index[aid][target]
        if known not in REGISTRAR_LIST_ENDPOINTS:
            ipo["adapter_id"] = aid
            ipo["registrar"] = REGISTRAR_LIST_ENDPOINTS[aid]["name"]
            ipo["registrar_url"] = REGISTRAR_LIST_ENDPOINTS[aid]["url"]
        allot_raw = str((ipo.get("dates") or {}).get("allotment") or "")[:10]
        try:
            allotment_day = date.fromisoformat(allot_raw)
        except ValueError:
            allotment_day = None
        if ipo.get("status") == "allotment_pending" and allotment_day is not None and today >= allotment_day:
            ipo["allotment_live"] = True
            ipo["status"] = "allotment_out"
            ipo["detected_at"] = ipo.get("detected_at") or ts
            ipo["allotment_sources"] = sorted(set(ipo.get("allotment_sources", []) + ["registrar_api_dropdown"]))
            ipo.setdefault("sources", {})["allotment_live"] = make_source(
                f"{REGISTRAR_LIST_ENDPOINTS[aid]['name']} IPO list", True, ts
            )


def _merge_live_gmp(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    live_errors: list[str],
    previous_history: dict[str, list[dict[str, Any]]],
    now_utc: datetime | None = None,
) -> None:
    """Unofficial GMP + gap-filling facts from the public GMP report (robots-checked, rate-limited)."""
    res = polite_fetch(GMP_REPORT_URL, robots=robots, limiter=limiter, timeout=10.0)
    if not res.ok:
        live_errors.append(f"GMP report: {res.error}")
        return
    rows = parse_gmp_report(res.text, now_utc=now_utc)
    if not rows:
        live_errors.append("GMP report: no rows parsed (layout changed?)")
        return
    merge_gmp_rows(ipos, rows, ts, previous_history=previous_history)


MISSING_KEEP = timedelta(hours=48)


def _keep_missing(
    ipos: list[dict[str, Any]],
    previous_by_id: dict[str, dict[str, Any]],
    ts: str,
    live_errors: list[str],
    now: datetime,
) -> None:
    """An IPO that drops off the source page before listing (a half-loaded page) stays as last seen for MISSING_KEEP.

    Otherwise it vanishes from the app, and coming back as "allotment out" it looks new: no push.
    """
    if not ipos:
        return  # the whole source is down: the run fails and the last file stays
    ids, names = {i["id"] for i in ipos}, {normalize_name(i["name"]) for i in ipos}
    today = now.astimezone(IST).date().isoformat()
    for old in previous_by_id.values():
        if (
            old.get("data_origin") != "live"
            or old.get("status") == "listed"
            or old["id"] in ids
            or normalize_name(old.get("name", "")) in names
            or str((old.get("dates") or {}).get("listing") or "9999")[:10] < today
        ):
            continue
        since = old.get("missing_since") or ts
        if now - datetime.fromisoformat(since.replace("Z", "+00:00")) > MISSING_KEEP:
            continue
        ipos.append(dict(copy.deepcopy(old), missing_since=since))
        live_errors.append(f"{old['id']}: not on the source page, kept as last seen")


PROFILE_MAX_FETCHES_PER_RUN = 10
PROFILE_MAX_AGE = timedelta(hours=24)
PROFILE_VERSION = 3  # bump to re-read every IPO page after the parser learns something new


GMP_BACKFILL_PER_RUN = 6


def _backfill_gmp_history(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    live_errors: list[str],
    previous_by_id: dict[str, dict[str, Any]],
    now: datetime,
) -> None:
    """Fills the GMP chart from the aggregator's day-wise GMP table: once a day per live IPO.

    Our own history only starts the day the pipeline first saw an IPO; the GMP page has
    every day since grey-market trading began. Our same-day reading wins on overlap.
    """
    today_ist = (now + timedelta(hours=5, minutes=30)).date().isoformat()
    budget = GMP_BACKFILL_PER_RUN
    order = {"open": 0, "allotment_pending": 1, "upcoming": 2}
    for ipo in sorted(ipos, key=lambda i: order.get(i.get("status"), 3)):  # charts people look at first
        prev = previous_by_id.get(ipo["id"], {})
        if prev.get("gmp_backfilled_on"):
            ipo["gmp_backfilled_on"] = prev["gmp_backfilled_on"]
        if (
            budget <= 0
            or ipo.get("status") not in ("upcoming", "open", "allotment_pending")
            or not ipo.get("aggregator_url")
            or ipo.get("gmp_backfilled_on") == today_ist
        ):
            continue
        budget -= 1
        res = polite_fetch(ipo["aggregator_url"], robots=robots, limiter=limiter, timeout=10.0)
        if not res.ok:
            live_errors.append(f"GMP history {ipo['id']}: {res.error}")
            continue
        days = parse_gmp_day_rows(res.text)
        if days:
            ours = {p.get("date"): p for p in ipo.get("gmp_history") or []}
            merged = [ours.pop(d["date"], d) for d in days] + list(ours.values())
            ipo["gmp_history"] = merged[-20:]
        ipo["gmp_backfilled_on"] = today_ist


def _awaiting_anchor(ipo: dict[str, Any], profile: dict[str, Any] | None, now: datetime) -> bool:
    anchor = (profile or {}).get("anchor") or {}
    today_ist = (now + timedelta(hours=5, minutes=30)).date().isoformat()
    return (
        ipo.get("status") in ("upcoming", "open")
        and not anchor.get("published")
        and bool(anchor.get("date"))
        and anchor["date"] <= today_ist
    )


def _attach_profiles(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    live_errors: list[str],
    previous_by_id: dict[str, dict[str, Any]],
    now_utc: datetime | None = None,
) -> None:
    """Company profile (logo, about, financials) from the aggregator detail page.

    Detail pages change rarely, so a profile is re-fetched at most once a day and at most
    PROFILE_MAX_FETCHES_PER_RUN pages are requested per run; otherwise the previous one is reused.
    """
    now = now_utc or datetime.now(timezone.utc)
    budget = PROFILE_MAX_FETCHES_PER_RUN
    priority = {"open": 0, "allotment_pending": 1, "upcoming": 2, "allotment_out": 3, "listed": 4}
    for ipo in sorted(ipos, key=lambda i: priority.get(i.get("status", ""), 5)):
        prev = (previous_by_id.get(ipo["id"]) or {}).get("profile")
        fetched = str((prev or {}).get("fetched_at") or "")
        try:
            fresh = now - datetime.fromisoformat(fetched.replace("Z", "+00:00")) < PROFILE_MAX_AGE
        except ValueError:
            fresh = False
        if fresh and _awaiting_anchor(ipo, prev, now):
            fresh = False  # anchor day: look again every run until the anchor list is out
        fresh = fresh and prev.get("v") == PROFILE_VERSION
        url = detail_url_for(ipo.get("aggregator_url"))
        profile = prev
        if url and not fresh and budget > 0:
            budget -= 1
            res = polite_fetch(url, robots=robots, limiter=limiter, timeout=10.0)
            parsed = parse_ipo_detail(res.text) if res.ok else {}
            if parsed:
                profile = dict(parsed, fetched_at=ts, source_url=url, v=PROFILE_VERSION)
            elif not res.ok:
                live_errors.append(f"Profile {ipo['id']}: {res.error}")
        # Second place to look on anchor day: it often links the exchange's file before the page above has the names.
        old = previous_by_id.get(ipo["id"]) or {}
        if old.get("anchor_file"):
            ipo["anchor_file"] = old["anchor_file"]
        elif _awaiting_anchor(ipo, profile, now):
            if found := find_anchor_file(ipo, robots, limiter):
                ipo["anchor_file"] = found
        if ipo.get("anchor_file"):
            ipo["anchor_url"] = ipo["anchor_file"]  # the app's "Anchor List" button; otherwise a general exchange page
        if profile:
            ipo["profile"] = profile
            ipo.setdefault("sources", {})["profile"] = make_source(
                "InvestorGain IPO page (unofficial)", False, profile.get("fetched_at") or ts
            )
            _apply_profile_facts(ipo, profile)


_REGISTRAR_WORDS = {"mufg_intime": r"mufg|link\s*intime", "kfintech": r"kfin", "bigshare": r"bigshare",
                    "skyline": r"skyline", "cameo": r"cameo", "purva": r"purva"}


def _apply_profile_facts(ipo: dict[str, Any], profile: dict[str, Any]) -> None:
    """Registrar, price band, face value and exchange from the IPO page, instead of guesses."""
    name = profile.get("registrar_name")
    if name and ipo.get("adapter_id") == "generic_manual":
        ipo["registrar"] = name
        aid = next((a for a, words in _REGISTRAR_WORDS.items() if re.search(words, name, re.I)), None)
        if aid:
            # Purva has no automatic check in the app: name and link only.
            ipo["adapter_id"] = aid if aid != "purva" else "generic_manual"
            ipo["registrar_url"] = REGISTRAR_LIST_ENDPOINTS[aid]["url"]
    low, high = profile.get("price_low"), ipo.get("price_max")
    if low and high and 0.5 * high <= low <= high and ipo.get("price_min") == high:
        ipo["price_min"] = low
    if profile.get("face_value"):
        ipo["face_value"] = profile["face_value"]
    if profile.get("listing_at"):
        ipo["listing_exchanges"] = profile["listing_at"]


def collect_ipos(
    use_live_network: bool = False,
    robots: RobotsChecker | None = None,
    limiter: DomainRateLimiter | None = None,
    now_utc: datetime | None = None,
    include_samples: bool | None = None,
    previous_payload: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Returns (ipos_payload, collector_status).

    Offline runs publish labelled sample fixtures. Live runs publish only what the
    exchanges/registrars returned, unless include_samples is set for demos.
    """
    ts = utc_now_iso()
    if include_samples is None:
        include_samples = not use_live_network
    ipos = seed_ipos(ts) if include_samples else []
    for ipo in ipos:
        ipo["data_origin"] = "sample"
        for src in (ipo.get("sources") or {}).values():
            src["sample"] = True
    live_errors: list[str] = []
    registrar_health: dict[str, dict[str, Any]] = {}

    if use_live_network:
        r = robots or RobotsChecker()
        lim = limiter or DomainRateLimiter()
        _append_live_exchange_ipos(ipos, r, lim, ts, live_errors)
        previous_history = {
            i["id"]: i.get("gmp_history", [])
            for i in (previous_payload or {}).get("ipos", [])
            if isinstance(i, dict) and i.get("id")
        }
        _merge_live_gmp(ipos, r, lim, ts, live_errors, previous_history, now_utc=now_utc)
        previous_by_id = {
            i["id"]: i for i in (previous_payload or {}).get("ipos", []) if isinstance(i, dict) and i.get("id")
        }
        _keep_missing(ipos, previous_by_id, ts, live_errors, now_utc or datetime.now(timezone.utc))
        for ipo in ipos:  # before the steps below, which pick their IPOs by status
            ipo["status"] = effective_lifecycle_status(ipo, now_utc=now_utc)
        _attach_profiles(ipos, r, lim, ts, live_errors, previous_by_id, now_utc=now_utc)
        _backfill_gmp_history(ipos, r, lim, live_errors, previous_by_id, now_utc or datetime.now(timezone.utc))
        attach_subscriptions(
            ipos, lambda u: polite_fetch(u, robots=r, limiter=lim, timeout=10.0), previous_by_id, live_errors, ts
        )
        _sync_live_registrar_dropdowns(ipos, ts, registrar_health, live_errors)
        _check_bse_allotment_notices(ipos, r, lim, ts, live_errors)
        _check_allotment_badges(ipos, r, lim, ts, previous_by_id, now_utc=now_utc)

    for ipo in ipos:
        ipo.setdefault("data_origin", "live")
        ipo["status"] = effective_lifecycle_status(ipo, now_utc=now_utc)
        _enrich_ipo_details(ipo, ts)

    origins = {ipo["data_origin"] for ipo in ipos}
    payload = {
        "schema_version": 2,
        "generated_at": ts,
        "data_mode": "mixed" if len(origins) > 1 else (origins.pop() if origins else "live"),
        "ipos": ipos,
    }
    status = {
        "ok": True,
        "last_success_at": ts,
        "warnings": live_errors,
        "registrar_health": registrar_health,
        "count": len(ipos),
    }
    return payload, status
