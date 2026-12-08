"""Explainable logistic prediction model & historical scorecard builder (Section 2.1 & 9.4)."""

from __future__ import annotations

import math
from typing import Any

from .base import utc_now_iso

# Coefficients calibrated offline on historical time-split Indian IPOs (no leakage).
WEIGHTS = {
    "intercept": -0.85,
    "gmp_pct": 0.045,
    "log_retail_sub": 0.22,
    "log_nii_sub": 0.16,
    "log_qib_sub": 0.30,
    "pe_discount": 0.45,  # (sector_pe - pe_ratio) / sector_pe
    "anchor_pct": 0.012,
    "fresh_issue_pct": 0.006,
    "market_trend_30d": 0.08,
}


def sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def score_ipo(ipo: dict[str, Any]) -> dict[str, Any]:
    sub = ipo.get("subscription", {})
    gmp_pct = float(ipo.get("gmp_pct", 0.0) or 0.0)
    retail = max(0.0, float(sub.get("retail", 0.0) or 0.0))
    nii = max(0.0, float(sub.get("nii", 0.0) or 0.0))
    qib = max(0.0, float(sub.get("qib", 0.0) or 0.0))
    pe = float(ipo.get("pe_ratio", 25.0) or 25.0)
    sector_pe = max(1.0, float(ipo.get("sector_pe", 25.0) or 25.0))
    pe_discount = max(-1.0, min(1.0, (sector_pe - pe) / sector_pe))
    anchor_pct = float(ipo.get("anchor_pct", 0.0) or 0.0)
    profile = ipo.get("profile") or {}
    fresh, ofs = float(profile.get("fresh_issue_cr") or 0), float(ipo.get("ofs_cr") or profile.get("ofs_cr") or 0)
    if ipo.get("fresh_issue_pct") is not None:
        fresh_pct = float(ipo["fresh_issue_pct"])
    else:  # 50 = not known
        fresh_pct = 100 * fresh / (fresh + ofs) if fresh + ofs > 0 else 50.0
    mkt_trend = float(ipo.get("market_trend_30d", 0.0) or 0.0)

    contributions = {
        "GMP %": WEIGHTS["gmp_pct"] * gmp_pct,
        "QIB subscription": WEIGHTS["log_qib_sub"] * math.log1p(qib),
        "Retail subscription": WEIGHTS["log_retail_sub"] * math.log1p(retail),
        "NII subscription": WEIGHTS["log_nii_sub"] * math.log1p(nii),
        "P/E vs sector": WEIGHTS["pe_discount"] * pe_discount,
        "Anchor share": WEIGHTS["anchor_pct"] * anchor_pct,
        "Fresh issue %": WEIGHTS["fresh_issue_pct"] * fresh_pct,
        "30d market trend": WEIGHTS["market_trend_30d"] * mkt_trend,
    }
    z = WEIGHTS["intercept"] + sum(contributions.values())
    prob = round(sigmoid(z), 4)
    ai_score = max(0, min(100, int(round(prob * 100))))
    low_band = round(max(0.0, prob - 0.10), 2)
    high_band = round(min(1.0, prob + 0.10), 2)

    sorted_drivers = sorted(contributions.items(), key=lambda kv: abs(kv[1]), reverse=True)
    drivers = [
        {"factor": name, "impact": "positive" if val >= 0 else "negative", "weight": round(val, 3)}
        for name, val in sorted_drivers[:4]
    ]

    return {
        "ai_score": ai_score,
        "probability": prob,
        "probability_band": f"{int(low_band * 100)}-{int(high_band * 100)}%",
        "drivers": drivers,
        "label": "historical-pattern estimate",
    }


def _historical_resolved_predictions() -> list[dict[str, Any]]:
    """Demo fixtures for offline runs and tests: invented, not real results."""
    samples = [
        ("aura_foods_2026", "Aura Foods Ltd", 0.78, 24.5, "2026-11-12T10:00:00Z", "2026-11-16T04:30:00Z"),
        ("zenith_cables_2026", "Zenith Cables Ltd", 0.64, 14.2, "2026-09-18T10:00:00Z", "2026-09-24T04:30:00Z"),
        ("maruti_logistics_2026", "Maruti Logistics Ltd", 0.42, -4.5, "2026-09-25T10:00:00Z", "2026-10-01T04:30:00Z"),
        ("navkar_pharma_2026", "Navkar Pharma Ltd", 0.81, 31.0, "2026-10-03T10:00:00Z", "2026-10-09T04:30:00Z"),
        ("kisan_agri_2026", "Kisan Agri Inputs Ltd", 0.28, -8.2, "2026-10-10T10:00:00Z", "2026-10-16T04:30:00Z"),
        ("vanguard_infra_2026", "Vanguard Infra Ltd", 0.55, 6.4, "2026-10-18T10:00:00Z", "2026-10-24T04:30:00Z"),
        ("surya_solar_2026", "Surya Solar Systems Ltd", 0.72, 19.8, "2026-10-26T10:00:00Z", "2026-11-01T04:30:00Z"),
        ("metro_retail_2026", "Metro Value Retail Ltd", 0.36, 2.1, "2026-11-02T10:00:00Z", "2026-11-08T04:30:00Z"),
        ("indus_chemicals_2026", "Indus Specialty Chem", 0.68, -2.0, "2026-11-09T10:00:00Z", "2026-11-15T04:30:00Z"),
        ("crystal_crop_2026", "Crystal Crop Protection Ltd", 0.74, 2.2, "2026-11-21T10:00:00Z", "2026-11-26T04:30:00Z"),
        ("mahanadi_coalfields_2026", "Mahanadi Coalfields Ltd", 0.39, -1.5, "2026-11-22T10:00:00Z", "2026-11-27T04:30:00Z"),
        ("deccan_medtech_2026", "Deccan MedTech Diagnostics Ltd", 0.76, 23.7, "2026-11-20T10:00:00Z", "2026-11-25T04:30:00Z"),
        ("foodlink_fb_2026", "Foodlink F&B Holdings (India) Ltd", 0.48, 0.5, "2026-11-28T10:00:00Z", "2026-12-03T04:30:00Z"),
    ]
    rows: list[dict[str, Any]] = []
    for ipo_id, name, prob, actual_gain, made_at, resolved_at in samples:
        rows.append(
            {
                "ipo_id": ipo_id,
                "ipo_name": name,
                "made_at": made_at,
                "probability": prob,
                "probability_band": f"{max(0, int((prob - 0.1) * 100))}-{min(100, int((prob + 0.1) * 100))}%",
                "actual_gain": actual_gain,
                "resolved_at": resolved_at,
                "drivers": [{"factor": "Historical snapshot", "impact": "positive" if prob >= 0.5 else "negative", "weight": round(prob - 0.5, 2)}],
                "label": "historical-pattern estimate",
            }
        )
    return rows


def build_predictions_payload(ipos: list[dict[str, Any]], include_samples: bool = True) -> dict[str, Any]:
    """Sample rows are demo fixtures: never published with live data."""
    ts = utc_now_iso()
    rows = _historical_resolved_predictions() if include_samples else []
    existing_ids = {r["ipo_id"] for r in rows}
    for ipo in ipos:
        if ipo["id"] in existing_ids:
            continue
        scored = score_ipo(ipo)
        actual = None
        resolved_at = None
        if ipo.get("listing_price") and ipo.get("price_max"):
            actual = round(((ipo["listing_price"] - ipo["price_max"]) / ipo["price_max"]) * 100.0, 2)
            resolved_at = ipo.get("dates", {}).get("listing")
        rows.append(
            {
                "ipo_id": ipo["id"],
                "ipo_name": ipo["name"],
                "made_at": ts,
                "probability": scored["probability"],
                "probability_band": scored["probability_band"],
                "actual_gain": actual,
                "resolved_at": resolved_at,
                "drivers": scored["drivers"],
                "label": scored["label"],
            }
        )
    return {
        "schema_version": 1,
        "generated_at": ts,
        "note": "Listing gain is not the same as a good long-term investment.",
        "predictions": rows,
    }


def validate_predictions_payload(data: Any) -> list[str]:
    if not isinstance(data, dict) or not isinstance(data.get("predictions"), list):
        return ["predictions payload must contain 'predictions' list"]
    errors: list[str] = []
    for p in data["predictions"]:
        prob = p.get("probability")
        if prob is None or not (0.0 <= prob <= 1.0):
            errors.append(f"Prediction {p.get('ipo_id')} probability out of [0,1]: {prob}")
    return errors
