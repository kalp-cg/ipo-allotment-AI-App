"""IPO lifecycle normalization, reservation tiers, and payload validation."""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))

REGISTRAR_LIST_ENDPOINTS: dict[str, dict[str, Any]] = {
    "kfintech": {
        "name": "KFin Technologies",
        "url": "https://ipostatus.kfintech.com/",
        "alt_urls": ["https://ris.kfintech.com/ipostatus/"],
        "official": True,
    },
    "mufg_intime": {
        "name": "MUFG Intime India",
        "url": "https://in.mpms.mufg.com/",
        "alt_urls": [
            "https://in.mpms.mufg.com/Initial_Offer/public-issues.html",
            "https://webnew.in.mpms.mufg.com/Resources/MUFGIPO",
            "https://linkintime.co.in/Initial_Offer/public-issues.html",
        ],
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
        "alt_urls": ["https://www.purvashare.com/"],
        "official": True,
    },
    "maashitla": {
        "name": "Maashitla Securities",
        "url": "https://maashitla.com/allotment-status/public-issues",
        "alt_urls": ["https://maashitla.com/"],
        "official": True,
    },
    "integrated": {
        "name": "Integrated Registry",
        "url": "https://www.integratedregistry.in/RegistrarsToSTA.aspx?OD=1",
        "alt_urls": [
            "https://www.integratedregistry.in/",
            "https://ipostatus.integratedregistry.in/RegistrarsToSTALink.aspx",
        ],
        "official": True,
    },
}

_REGISTRAR_WORDS = {
    "mufg_intime": r"mufg|link\s*intime",
    "kfintech": r"kfin",
    "bigshare": r"bigshare",
    "skyline": r"skyline",
    "cameo": r"cameo",
    "purva": r"purva",
    "maashitla": r"maashitla",
    "integrated": r"integrated",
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


def _min_lot_tiers(lot: int, pmax: float, sme: bool = False) -> dict[str, dict[str, Any]]:
    """Minimum application per category: retail 1 lot, sHNI > Rs 2L, bHNI > Rs 10L.

    SME: two lots for individuals and more than two for sHNI (SEBI ICDR amendment, 3 March 2025).
    """
    lot_val = max(1.0, lot * pmax)
    # Two lots, and above Rs 2L: if two lots are not, as many as it takes.
    retail_lots = max(2, math.ceil(200001.0 / lot_val)) if sme else 1
    shni_lots = max(retail_lots + 1, math.ceil(200001.0 / lot_val))
    bhni_lots = max(shni_lots + 1, math.ceil(1000001.0 / lot_val))
    return {
        tier: {"lots": lots, "min_shares": lots * lot, "min_amount": round(lots * lot * pmax, 0)}
        for tier, lots in (("retail", retail_lots), ("shni", shni_lots), ("bhni", bhni_lots))
    }


def _gmp_series(base_price: float, points: list[tuple[str, int]]) -> list[dict[str, Any]]:
    denom = base_price if base_price > 0 else 100.0
    return [
        {"date": d, "gmp_inr": g, "gmp_pct": round((g / denom) * 100.0, 1)}
        for d, g in points
    ]


def _normalize_company_name(name: str) -> str:
    return re.sub(r"\s+(ltd|limited)\.?$", "", name.strip().lower())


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


def _apply_profile_facts(ipo: dict[str, Any], profile: dict[str, Any]) -> None:
    """Registrar, price band, face value and exchange from the IPO page, instead of guesses."""
    name = profile.get("registrar_name")
    if name and ipo.get("adapter_id") in (None, "", "generic_manual"):
        ipo["registrar"] = name
        aid = next((a for a, words in _REGISTRAR_WORDS.items() if re.search(words, name, re.I)), None)
        if aid:
            ipo["adapter_id"] = aid
            ipo["registrar_url"] = REGISTRAR_LIST_ENDPOINTS[aid]["url"]
    low, high = profile.get("price_low"), ipo.get("price_max")
    if low and high and 0.5 * high <= low <= high and ipo.get("price_min") == high:
        ipo["price_min"] = low
    if profile.get("face_value"):
        ipo["face_value"] = profile["face_value"]
    if profile.get("listing_at"):
        ipo["listing_exchanges"] = profile["listing_at"]
    if profile.get("reservation"):
        ipo["reservation"] = profile["reservation"]


def _enrich_ipo_details(ipo: dict[str, Any], ts: str) -> None:
    """Populates consistent structured breakdown fields (Shares, Apps, Demand, Lots, Lead Managers)."""
    pmax = float(ipo.get("price_max") or 100.0)
    lot = int(ipo.get("lot_size") or 1)
    raw_size = ipo.get("issue_size_cr")
    size_cr = float(raw_size) if raw_size is not None else 0.0
    is_sme = ipo.get("category") == "sme"

    ipo.setdefault("gmp_updated_at", ts)
    ipo.setdefault("is_new_sme", bool(is_sme and (lot * pmax) >= 200000))
    ipo.setdefault(
        "face_value",
        1000 if ipo.get("category") == "ncd" else (1 if ipo["id"] == "encube_ethicals_2026" else (10 if is_sme else 2)),
    )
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
            ipo.setdefault("lot_distribution", _min_lot_tiers(lot, pmax, ipo.get("category") == "sme"))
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

    tiers = _min_lot_tiers(lot, pmax, ipo.get("category") == "sme")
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


def compute_data_health(
    ipos: list[dict[str, Any]],
    registrar_health: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Summarizes coverage percentages across live IPOs and flags sudden third-party schema drops."""
    live = [i for i in ipos if isinstance(i, dict) and i.get("data_origin") != "sample"]
    n = len(live)
    reg = registrar_health or {}
    reg_total = len(reg)
    reg_ok = sum(1 for v in reg.values() if isinstance(v, dict) and v.get("ok"))
    if n == 0:
        return {
            "live_count": 0,
            "registrars_ok": reg_ok,
            "registrars_total": reg_total,
            "ok": True,
            "warnings": [],
        }

    def pct(count: int) -> int:
        return round(100 * count / n)

    quotas = sum(1 for i in live if i.get("reservation"))
    financials = sum(1 for i in live if ((i.get("profile") or {}).get("financials") or {}).get("rows"))
    rhp_facts = sum(1 for i in live if (i.get("prospectus") or {}).get("facts"))
    ai_items = [i for i in live if i.get("ai")]
    ai_studies = sum(
        1 for i in ai_items
        if len(((i["ai"].get("en") or {}).get("study") or {})) >= 4
    )

    warnings: list[str] = []
    if quotas == 0:
        warnings.append("Schema drop: 0% of live IPOs have reservation quotas (InvestorGain rsv-table changed?)")
    if financials == 0:
        warnings.append("Schema drop: 0% of live IPOs have financials tables")
    if reg_total > 0 and reg_ok < 2:
        warnings.append(f"Registrar sync degraded: only {reg_ok}/{reg_total} registrars reachable")

    return {
        "live_count": n,
        "quotas_pct": pct(quotas),
        "financials_pct": pct(financials),
        "rhp_facts_pct": pct(rhp_facts),
        "ai_pct": pct(len(ai_items)),
        "ai_study_pct": round(100 * ai_studies / len(ai_items)) if ai_items else 0,
        "registrars_ok": reg_ok,
        "registrars_total": reg_total,
        "ok": not warnings,
        "warnings": warnings,
    }

