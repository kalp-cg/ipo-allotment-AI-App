"""Keeps every IPO's analysis after it lists (listed_analysis.json), as it was written before listing.

Lets the app compare what the analysis said with how the stock did. No AI is used here: nobody can apply for
a listed IPO, so the free quota goes to the ones people can. It also brings an analysis back when its IPO
was missing from the source for a run.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Callable

from collectors.ipo_profile import detail_url_for, parse_ipo_detail

LOCKIN_PER_RUN = 3  # IPO pages read per run only for anchor lock-in dates
LOCKIN_WINDOW_DAYS = 100  # anchors' last lock-in ends about 90 days after allotment

FetchText = Callable[[str], str | None]


def keep_analyses(
    live_ipos: list[dict[str, Any]],
    archive_ipos: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    fetch_text: FetchText | None,
    ts: str,
) -> tuple[dict[str, Any], list[str]]:
    """Returns (listed_analysis payload, warnings)."""
    items: dict[str, Any] = dict((previous or {}).get("items") or {})
    for ipo in live_ipos:
        if ipo.get("ai"):
            lockin = (ipo.get("profile") or {}).get("anchor_lockin")
            items[ipo["id"]] = {
                **(items.get(ipo["id"]) or {}),
                "ai": ipo["ai"],
                "checks": ipo.get("checks") or [],
                "prospectus": ipo.get("prospectus") or {},
                **({"lockin": lockin} if lockin else {}),
            }
    warnings = _backfill_lockin(archive_ipos, items, fetch_text, ts[:10]) if fetch_text else []
    return {"schema_version": 1, "generated_at": ts, "items": items}, warnings


def _backfill_lockin(
    archive_ipos: list[dict[str, Any]], items: dict[str, Any], fetch_text: FetchText, today: str
) -> list[str]:
    """Anchor lock-in end dates for recent listings (read once from the IPO page)."""
    cutoff = (date.fromisoformat(today) - timedelta(days=LOCKIN_WINDOW_DAYS)).isoformat()
    warnings: list[str] = []
    todo = [
        a for a in archive_ipos
        if a.get("id") and (a.get("dates") or {}).get("listing", "") >= cutoff
        and "lockin" not in (items.get(a["id"]) or {})
        and (items.get(a["id"]) or {}).get("lockin_tried_on") != today
        and detail_url_for(a.get("aggregator_url"))
    ]
    for a in todo[:LOCKIN_PER_RUN]:
        entry = items.setdefault(a["id"], {})
        try:
            found = parse_ipo_detail(fetch_text(detail_url_for(a["aggregator_url"])) or "").get("anchor_lockin")
            if found:
                entry["lockin"] = found
            else:
                entry["lockin_tried_on"] = today
        except Exception as exc:  # one page must not stop the run
            entry["lockin_tried_on"] = today
            warnings.append(f"lockin {a['id']}: {type(exc).__name__}: {exc}"[:200])
    return warnings


def validate_listed_payload(payload: dict[str, Any]) -> list[str]:
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), dict):
        return ["listed_analysis: items must be an object"]
    return []
