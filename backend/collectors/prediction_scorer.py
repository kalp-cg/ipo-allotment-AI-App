"""Listing-gain estimate and its public ledger.

The estimate is counted, not modelled: the share of the past year's similar IPOs that listed above their
issue price (see track_record.py). The ledger keeps the last estimate made before each listing and never
touches it again, so the app can show how often the estimates were right.
"""

from __future__ import annotations

from typing import Any

from .base import utc_now_iso
from .track_record import live_gmp, similar

LABEL = "historical-pattern estimate"


def score_ipo(ipo: dict[str, Any], past: list[dict[str, Any]]) -> dict[str, Any]:
    """`past` from track_record.listed(). Empty when there is too little history to compare with."""
    track = similar(ipo, past)
    if not track:
        return {}
    if live_gmp(ipo) is None:  # only the whole board to compare with: the same number for every IPO is no estimate
        return {"track": {k: v for k, v in track.items() if k not in ("chance", "range")}}
    return {"track": track, "ai_score": round(100 * track["chance"]), "probability_band": track["range"], "ai_label": LABEL}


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


def build_predictions_payload(
    ipos: list[dict[str, Any]],
    include_samples: bool = True,
    previous: dict[str, Any] | None = None,
    archive: list[dict[str, Any]] | None = None,
    today: str | None = None,
) -> dict[str, Any]:
    """One row per IPO: the last estimate before its listing day, then what happened.

    Sample rows are demo fixtures: never published with live data.
    """
    ts = utc_now_iso()
    today = today or ts[:10]
    if include_samples:
        rows = {r["ipo_id"]: r for r in _historical_resolved_predictions()}
    else:
        # Rows without a basis are from the earlier formula, which also rewrote them after the listing.
        rows = {r["ipo_id"]: r for r in (previous or {}).get("predictions") or [] if r.get("basis")}
    for ipo in ipos:
        listing = (ipo.get("dates") or {}).get("listing")
        if ipo.get("status") == "listed" or (listing and listing <= today) or "ai_score" not in ipo:
            continue
        rows[ipo["id"]] = {
            "ipo_id": ipo["id"],
            "ipo_name": ipo["name"],
            "made_at": ts,
            "probability": ipo["track"]["chance"],
            "probability_band": ipo["probability_band"],
            "basis": ipo["track"]["label"],
            "actual_gain": None,
            "resolved_at": None,
            "label": LABEL,
        }
    results = {i["id"]: (i["listing_gain_pct"], i["dates"]["listing"]) for i in archive or []
               if isinstance(i.get("listing_gain_pct"), (int, float)) and (i.get("dates") or {}).get("listing")}
    for ipo in ipos:
        listing = (ipo.get("dates") or {}).get("listing")
        if ipo.get("listing_price") and ipo.get("price_max") and listing:
            results.setdefault(ipo["id"], (round(100 * (ipo["listing_price"] / ipo["price_max"] - 1), 2), listing))
    for row in rows.values():
        # Only a listing after the estimate counts as its result.
        if row["actual_gain"] is None and (hit := results.get(row["ipo_id"])) and row["made_at"][:10] < hit[1][:10]:
            row["actual_gain"], row["resolved_at"] = hit
    return {
        "schema_version": 1,
        "generated_at": ts,
        "note": "Listing gain is not the same as a good long-term investment.",
        "predictions": list(rows.values()),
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
