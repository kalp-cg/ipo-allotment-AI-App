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

LOOK_EVERY = 60  # IPO pages
REGISTRARS_EVERY = 120  # the registrars' own lists
FAST_REGISTRARS = {"mufg_intime", "skyline"}  # those that answer us; Bigshare and KFintech refuse, so are not pressed


def due_now(ipos: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    today = now.astimezone(IST).date().isoformat()
    return [
        i for i in ipos
        if (i.get("status") == "allotment_pending" and str((i.get("dates") or {}).get("allotment") or "9999")[:10] <= today)
        or (_awaiting_anchor(i, i.get("profile"), now) and not i.get("anchor_file"))
    ]


def is_out(ipo: dict[str, Any], robots: RobotsChecker, limiter: DomainRateLimiter) -> bool:
    if ipo["status"] == "allotment_pending":
        probe = dict(ipo)
        _check_allotment_badges([probe], robots, limiter, "", {})
        return probe["status"] == "allotment_out"
    return bool(find_anchor_file(ipo, robots, limiter))


def out_at_registrar(waiting: list[dict[str, Any]]) -> list[str]:
    """IPOs whose result can now be checked at their registrar: one request per registrar, for all of them."""
    probes = [dict(i, sources=dict(i.get("sources") or {})) for i in waiting if i["status"] == "allotment_pending"]
    only = {i.get("adapter_id") for i in probes} & FAST_REGISTRARS
    if only:
        _sync_live_registrar_dropdowns(probes, "", {}, [], only=only)
    return [i["id"] for i in probes if i["status"] == "allotment_out"]


def main() -> int:
    end = time.monotonic() + float(sys.argv[1])
    ipos = json.loads((Path(__file__).parent / "data" / "ipos.json").read_text(encoding="utf-8"))["ipos"]
    waiting = due_now(ipos, datetime.now(timezone.utc))
    print("Watching:", [i["id"] for i in waiting])
    robots, limiter = RobotsChecker(), DomainRateLimiter()
    registrars_at = 0.0
    while (left := end - time.monotonic()) > 0:
        time.sleep(min(LOOK_EVERY, left) if waiting else left)
        if waiting and time.monotonic() - registrars_at >= REGISTRARS_EVERY:
            registrars_at = time.monotonic()
            if out := out_at_registrar(waiting):
                print("Out at the registrar:", out)
                return 0
        for ipo in waiting:
            if is_out(ipo, robots, limiter):
                print("Out:", ipo["id"])
                return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
