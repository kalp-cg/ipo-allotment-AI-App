"""Analyses of already-listed IPOs, written from their pre-IPO documents only.

Lets the app compare what the analysis said (hard to copy, checklist) with how the stock did.
A few IPOs per run, newest listing first, within the time the job has left. An analysis is
written once; an IPO whose page or AI call fails is retried the next day. The model never sees
listing or market prices: facts come from the IPO page and the prospectus, as for live IPOs.
"""

from __future__ import annotations

import time
from datetime import date, timedelta
from typing import Any, Callable

from collectors.ai_writer import Caller, write_ai_summaries
from collectors.ipo_checks import analyst_checks
from collectors.ipo_profile import detail_url_for, parse_ipo_detail
from collectors.prospectus_reader import pdf_from_sebi_page, rhp_link

PER_RUN = 2
MIN_SECONDS = 90  # time one analysis needs (page, PDF, model)
LOCKIN_PER_RUN = 3  # IPO pages read per run only for anchor lock-in dates
LOCKIN_WINDOW_DAYS = 100  # anchors' last lock-in ends about 90 days after allotment

FetchText = Callable[[str], str | None]


def _prospectus(page_html: str, fetch_text: FetchText) -> dict[str, Any]:
    link = rhp_link(page_html)
    if link and link.lower().split("?")[0].endswith(".pdf"):
        return {"pdf": link, "kind": "rhp", "page": link}
    if link and "sebi.gov.in" in link:
        pdf, kind = pdf_from_sebi_page(fetch_text(link) or "")
        return {"pdf": pdf, "kind": kind, "page": link} if pdf else {"page": link}
    return {}


def analyse_listed(
    archive_ipos: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    fetch_text: FetchText,
    caller: Caller | None,
    excerpt_loader: Callable[[dict[str, Any]], str] | None,
    ts: str,
    deadline: float,
    per_run: int = PER_RUN,
) -> tuple[dict[str, Any], list[str]]:
    """Returns (listed_analysis payload, warnings)."""
    items: dict[str, Any] = dict((previous or {}).get("items") or {})
    warnings: list[str] = []
    today = ts[:10]
    todo = [
        a for a in sorted(archive_ipos, key=lambda a: (a.get("dates") or {}).get("listing", ""), reverse=True)
        if a.get("id") and not (items.get(a["id"]) or {}).get("ai")
        and (items.get(a["id"]) or {}).get("tried_on") != today
        and detail_url_for(a.get("aggregator_url"))
    ]
    if caller is None:
        return {"schema_version": 1, "generated_at": ts, "items": items}, warnings

    for a in todo[:per_run]:
        left = deadline - time.monotonic()
        if left < MIN_SECONDS:  # out of AI time this run; the rest wait for the next one
            break
        entry: dict[str, Any] = {"tried_on": today}
        try:
            html = fetch_text(detail_url_for(a["aggregator_url"])) or ""
            profile = parse_ipo_detail(html)
            if not profile.get("about"):
                raise ValueError("no company profile on the IPO page")
            ipo = {
                "id": a["id"], "name": a["name"], "category": a.get("category"),
                "price_max": a.get("price_max"), "issue_size_cr": a.get("issue_size_cr"),
                "status": "pre_listing",  # analysed as it stood before listing
                "data_origin": "live", "profile": profile,
                "prospectus": _prospectus(html, fetch_text),
            }
            entry["prospectus"] = ipo["prospectus"]
            entry["lockin"] = profile.get("anchor_lockin") or {}
            warnings += write_ai_summaries(
                [ipo], {}, ts, caller=caller, max_calls=1, excerpt_loader=excerpt_loader, budget_s=left
            )
            entry["checks"] = analyst_checks(ipo)  # after the document was read: its tables add checks
            if ipo.get("ai"):
                entry["ai"] = ipo["ai"]
        except Exception as exc:  # one IPO must not stop the run
            warnings.append(f"listed {a['id']}: {type(exc).__name__}: {exc}"[:200])
        items[a["id"]] = entry
    warnings += _backfill_lockin(archive_ipos, items, fetch_text, today)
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
