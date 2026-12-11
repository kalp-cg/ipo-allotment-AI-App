"""Waits between pipeline runs, looking every minute for an allotment or anchor list due today.

Ends early when one comes out, so the next run (which notifies) starts at once instead of minutes later.
Usage: python3 watch_now.py <seconds>
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from collectors.base import DomainRateLimiter, RobotsChecker
from collectors.ipo_collector import (
    IST,
    _awaiting_anchor,
    _check_allotment_badges,
    _sync_live_registrar_dropdowns,
    find_anchor_file,
)
from collectors.market_flows import collect_flows

LOOK_EVERY = 30  # IPO pages when due today
REGISTRARS_EVERY = 30  # fast registrar lists when due today
FLOWS_EVERY = 25  # FII/DII check cadence during evening rush
FLOWS_WINDOW = ((17, 50), (18, 45))
FAST_REGISTRARS = {"mufg_intime", "skyline", "integrated", "kfintech"}


def due_now(ipos: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    today = now.astimezone(IST).date().isoformat()
    return [
        i for i in ipos
        if (i.get("status") == "allotment_pending" and str((i.get("dates") or {}).get("allotment") or "9999")[:10] <= today)
        or (_awaiting_anchor(i, i.get("profile"), now) and not i.get("anchor_file"))
    ]


def flows_due_now(flows: dict[str, Any] | None, now: datetime) -> bool:
    ist = now.astimezone(IST)
    if ist.weekday() >= 5 or not (FLOWS_WINDOW[0] <= (ist.hour, ist.minute) <= FLOWS_WINDOW[1]):
        return False
    days = (flows or {}).get("days") or []
    return not days or days[0].get("date") != ist.date().isoformat()


def is_flows_out(
    previous: dict[str, Any] | None,
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    now: datetime | None = None,
) -> bool:
    check_now = now or datetime.now(timezone.utc)
    today = check_now.astimezone(IST).date().isoformat()
    # Probe without checked_at so the watch loop controls cadence directly.
    probe = {k: v for k, v in (previous or {}).items() if k != "checked_at"} if isinstance(previous, dict) else None
    payload, status = collect_flows(probe, True, robots=robots, limiter=limiter, now_utc=check_now)
    days = payload.get("days") or []
    return bool(status.get("ok") and days and days[0].get("date") == today)


def is_out(ipo: dict[str, Any], robots: RobotsChecker, limiter: DomainRateLimiter) -> bool:
    if ipo["status"] == "allotment_pending":
        probe = dict(ipo)
        _check_allotment_badges([probe], robots, limiter, "", {})
        return probe["status"] == "allotment_out"
    return bool(find_anchor_file(ipo, robots, limiter))


def out_at_registrar(waiting: list[dict[str, Any]]) -> list[str]:
    """Checks fast registrars directly (one list request per registrar for all pending IPOs)."""
    probes = [dict(i, sources=dict(i.get("sources") or {})) for i in waiting if i["status"] == "allotment_pending"]
    only = {i.get("adapter_id") for i in probes} & FAST_REGISTRARS
    if only:
        _sync_live_registrar_dropdowns(probes, "", {}, [], only=only)
    return [i["id"] for i in probes if i["status"] == "allotment_out"]


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def main() -> int:
    end = time.monotonic() + float(sys.argv[1])
    data_dir = Path(__file__).parent / "data"
    ipos = (_load_json(data_dir / "ipos.json") or {}).get("ipos", [])
    flows = _load_json(data_dir / "market_flows.json")
    now = datetime.now(timezone.utc)
    waiting = due_now(ipos, now)
    watch_flows = flows_due_now(flows, now)
    watching = [i["id"] for i in waiting] + (["market_flows"] if watch_flows else [])
    print("Watching:", watching)
    robots, limiter = RobotsChecker(), DomainRateLimiter()
    registrars_at = look_at = flows_at = 0.0
    active_intervals = ([LOOK_EVERY] if waiting else []) + ([FLOWS_EVERY] if watch_flows else [])
    step = min(active_intervals) if active_intervals else 0
    while (left := end - time.monotonic()) > 0:
        time.sleep(min(step, left) if step else left)
        now_tick = time.monotonic()
        if watch_flows and now_tick - flows_at >= FLOWS_EVERY:
            flows_at = now_tick
            now_utc = datetime.now(timezone.utc)
            if not flows_due_now(flows, now_utc):
                watch_flows = False
            elif is_flows_out(flows, robots, limiter, now=now_utc):
                print("Out: market_flows")
                return 0
        if waiting and now_tick - registrars_at >= REGISTRARS_EVERY:
            registrars_at = now_tick
            if out := out_at_registrar(waiting):
                print("Out at the registrar:", out)
                return 0
        if waiting and now_tick - look_at >= LOOK_EVERY:
            look_at = now_tick
            for ipo in waiting:
                if is_out(ipo, robots, limiter):
                    print("Out:", ipo["id"])
                    return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
