"""IPO collector and allotment_live orchestration facade.

Delegates lifecycle/validation, sample fixtures, exchange/GMP scraping, and registrar
dropdown syncing to single-responsibility modules while preserving public & test-patch symbols.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .base import DomainRateLimiter, RobotsChecker, make_source, polite_fetch, utc_now_iso
from .gmp_collector import IST, SHOW_GMP, clean_gmp_history
from .ipo_aggregator_sync import (
    BSE_LIVE_ENDPOINT,
    GMP_BACKFILL_PER_RUN,
    MISSING_KEEP,
    NSE_LIVE_ENDPOINTS,
    PROFILE_MAX_AGE,
    PROFILE_MAX_FETCHES_PER_RUN,
    PROFILE_VERSION,
    _append_live_exchange_ipos as _impl_append_live_exchange_ipos,
    _attach_profiles as _impl_attach_profiles,
    _backfill_gmp_history as _impl_backfill_gmp_history,
    _keep_missing,
    _merge_live_gmp as _impl_merge_live_gmp,
)
from .ipo_ipoji_sync import (
    IPOPREMIUM_HOME,
    fetch_ipoji_cards,
    find_anchor_file as _impl_find_anchor_file,
    merge_ipoji_cards,
)
from .ipo_lifecycle import (
    IST,
    REGISTRAR_LIST_ENDPOINTS,
    _apply_profile_facts,
    _enrich_ipo_details,
    _gmp_series,
    _min_lot_tiers,
    _normalize_company_name,
    compute_data_health,
    effective_lifecycle_status,
    keep_allotment_out,
    validate_ipos_payload,
)
from .ipo_registrar_sync import (
    BSE_ANNOUNCEMENTS_ENDPOINT,
    _awaiting_anchor,
    _bind_registrar_matches,
    _check_allotment_badges as _impl_check_allotment_badges,
    _check_bse_allotment_notices as _impl_check_bse_allotment_notices,
    _ipoji_url,
    _sync_live_registrar_dropdowns as _impl_sync_live_registrar_dropdowns,
    check_allotment_live_on_registrar as _impl_check_allotment_live_on_registrar,
)
from .ipo_seed import _historical_listed_ipo, seed_ipos
from .subscription_collector import attach_subscriptions

__all__ = [
    "IST",
    "IPOPREMIUM_HOME",
    "NSE_LIVE_ENDPOINTS",
    "BSE_LIVE_ENDPOINT",
    "BSE_ANNOUNCEMENTS_ENDPOINT",
    "REGISTRAR_LIST_ENDPOINTS",
    "MISSING_KEEP",
    "PROFILE_MAX_FETCHES_PER_RUN",
    "PROFILE_MAX_AGE",
    "PROFILE_VERSION",
    "GMP_BACKFILL_PER_RUN",
    "effective_lifecycle_status",
    "compute_data_health",
    "keep_allotment_out",
    "validate_ipos_payload",
    "seed_ipos",
    "check_allotment_live_on_registrar",
    "collect_ipos",
    "polite_fetch",
    "make_source",
    "utc_now_iso",
]


def check_allotment_live_on_registrar(
    ipo: dict[str, Any],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    page_cache: dict[str, tuple[bool, str, str | None]] | None = None,
) -> tuple[bool, str | None]:
    return _impl_check_allotment_live_on_registrar(
        ipo, robots, limiter, page_cache=page_cache, fetch_fn=polite_fetch
    )


def find_anchor_file(
    ipo: dict[str, Any],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
) -> str | None:
    return _impl_find_anchor_file(ipo, robots, limiter, fetch_fn=polite_fetch)


def _check_allotment_badges(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    previous_by_id: dict[str, dict[str, Any]],
    now_utc: datetime | None = None,
    ipoji_cards: list[dict[str, Any]] | None = None,
    live_errors: list[str] | None = None,
) -> None:
    _impl_check_allotment_badges(
        ipos,
        robots,
        limiter,
        ts,
        previous_by_id,
        now_utc=now_utc,
        fetch_fn=polite_fetch,
        ipoji_url_fn=_ipoji_url,
        ipoji_cards=ipoji_cards,
        live_errors=live_errors,
    )


def _check_bse_allotment_notices(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    live_errors: list[str],
) -> None:
    _impl_check_bse_allotment_notices(ipos, robots, limiter, ts, live_errors, fetch_fn=polite_fetch)


def _append_live_exchange_ipos(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    live_errors: list[str],
) -> None:
    _impl_append_live_exchange_ipos(ipos, robots, limiter, ts, live_errors, fetch_fn=polite_fetch)


def _append_ipoji_ipos(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    live_errors: list[str],
    now_utc: datetime | None = None,
    previous_by_id: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    for ipo in ipos:  # names and page found on earlier runs, for when IPOji does not answer
        prev = (previous_by_id or {}).get(ipo["id"], {})
        ipo["aliases"] = list(dict.fromkeys([*(ipo.get("aliases") or []), *(prev.get("aliases") or [])]))
        if prev.get("ipoji_url"):
            ipo["ipoji_url"] = prev["ipoji_url"]
    cards = fetch_ipoji_cards(robots, limiter, live_errors=live_errors, fetch_fn=polite_fetch)
    if cards:
        merge_ipoji_cards(ipos, cards, ts, now_utc=now_utc, previous_by_id=previous_by_id)
    return cards


def _merge_live_gmp(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    live_errors: list[str],
    previous_history: dict[str, list[dict[str, Any]]],
    now_utc: datetime | None = None,
) -> None:
    _impl_merge_live_gmp(
        ipos,
        robots,
        limiter,
        ts,
        live_errors,
        previous_history,
        now_utc=now_utc,
        fetch_fn=polite_fetch,
    )


def _backfill_gmp_history(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    live_errors: list[str],
    previous_by_id: dict[str, dict[str, Any]],
    now: datetime,
    budget: int = GMP_BACKFILL_PER_RUN,
    force: bool = False,
) -> None:
    _impl_backfill_gmp_history(
        ipos,
        robots,
        limiter,
        live_errors,
        previous_by_id,
        now,
        fetch_fn=polite_fetch,
        budget=budget,
        force=force,
    )


def _attach_profiles(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    live_errors: list[str],
    previous_by_id: dict[str, dict[str, Any]],
    now_utc: datetime | None = None,
    budget: int = PROFILE_MAX_FETCHES_PER_RUN,
    force: bool = False,
) -> None:
    _impl_attach_profiles(
        ipos,
        robots,
        limiter,
        ts,
        live_errors,
        previous_by_id,
        now_utc=now_utc,
        fetch_fn=polite_fetch,
        ipoji_url_fn=_ipoji_url,
        awaiting_anchor_fn=_awaiting_anchor,
        apply_profile_facts_fn=_apply_profile_facts,
        find_anchor_fn=_impl_find_anchor_file,
        budget=budget,
        force=force,
    )


def _sync_live_registrar_dropdowns(
    ipos: list[dict[str, Any]],
    ts: str,
    registrar_health: dict[str, dict[str, Any]],
    live_errors: list[str],
    now_utc: datetime | None = None,
    only: set[str] | None = None,
) -> None:
    _impl_sync_live_registrar_dropdowns(
        ipos,
        ts,
        registrar_health,
        live_errors,
        now_utc=now_utc,
        only=only,
    )


def collect_ipos(
    use_live_network: bool = False,
    robots: RobotsChecker | None = None,
    limiter: DomainRateLimiter | None = None,
    now_utc: datetime | None = None,
    include_samples: bool | None = None,
    previous_payload: dict[str, Any] | None = None,
    backfill: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Returns (ipos_payload, collector_status).

    Offline runs publish labelled sample fixtures. Live runs publish only what the
    exchanges/registrars returned, unless include_samples is set for demos.
    """
    ts = utc_now_iso(now_utc)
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
        ipoji_cards = _append_ipoji_ipos(ipos, r, lim, ts, live_errors, now_utc=now_utc, previous_by_id=previous_by_id)
        _keep_missing(ipos, previous_by_id, ts, live_errors, now_utc or datetime.now(timezone.utc))
        for ipo in ipos:  # before the steps below, which pick their IPOs by status
            ipo["status"] = effective_lifecycle_status(ipo, now_utc=now_utc)
        profile_cap = max(100, len(ipos)) if backfill else PROFILE_MAX_FETCHES_PER_RUN
        gmp_cap = max(100, len(ipos)) if backfill else GMP_BACKFILL_PER_RUN
        _attach_profiles(ipos, r, lim, ts, live_errors, previous_by_id, now_utc=now_utc, budget=profile_cap, force=backfill)
        if SHOW_GMP:
            _backfill_gmp_history(ipos, r, lim, live_errors, previous_by_id, now_utc or datetime.now(timezone.utc), budget=gmp_cap, force=backfill)
        today_ist = (now_utc or datetime.now(timezone.utc)).astimezone(IST).date()
        for ipo in ipos:
            ipo["gmp_history"] = clean_gmp_history(ipo.get("gmp_history") or [], today_ist)
        attach_subscriptions(
            ipos,
            lambda u: polite_fetch(u, robots=r, limiter=lim, timeout=10.0),
            previous_by_id,
            live_errors,
            ts,
            groww_fetch=lambda u: polite_fetch(u, robots=r, limiter=lim, timeout=10.0),
        )
        _sync_live_registrar_dropdowns(ipos, ts, registrar_health, live_errors, now_utc=now_utc)
        _check_bse_allotment_notices(ipos, r, lim, ts, live_errors)
        _check_allotment_badges(ipos, r, lim, ts, previous_by_id, now_utc=now_utc, ipoji_cards=ipoji_cards, live_errors=live_errors)
        for ipo in ipos:
            prev = previous_by_id.get(ipo["id"], {})
            if prev.get("allotment_live") and ipo.get("allotment_live") and prev.get("detected_at"):
                ipo["detected_at"] = prev["detected_at"]
                if prev.get("allotment_sources"):
                    ipo["allotment_sources"] = sorted(
                        set(ipo.get("allotment_sources", [])) | set(prev["allotment_sources"])
                    )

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
