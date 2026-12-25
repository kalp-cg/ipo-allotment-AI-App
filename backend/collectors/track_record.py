"""What really happened to the past year's IPOs, measured from ipos_archive.json. No AI, no weights.

Everything the app says about listing gains comes from here: how often IPOs like this one (same board,
same grey-market premium) listed above their issue price, the middle, best and worst result, and where
those shares trade now. Counts of real listings, so each number can be checked.

Known limit, published with the numbers: the archive has the last GMP before listing, while a live
IPO's GMP can still move until then.
"""

from __future__ import annotations

import math
import re
from statistics import median
from collections import Counter
from typing import Any

# (lowest GMP % of the band, words for it); highest band first.
GMP_BANDS = ((60, "a GMP above 60%"), (30, "a GMP of 30 to 60%"), (15, "a GMP of 15 to 30%"),
             (5, "a GMP of 5 to 15%"), (0.01, "a GMP of up to 5%"), (-math.inf, "no GMP"))
# Times the whole issue was bid for at the close; the app finds the live IPO's own row.
DEMAND_BANDS = ((0, 2), (2, 5), (5, 10), (10, 30), (30, 100), (100, None))
MIN_GROUP = 10  # a smaller group is joined with the band below it
RECENT = 30  # listings that count as "lately"
MIN_LEAD = 5  # a lead manager with fewer past IPOs has no record to speak of
BACKTEST_FROM = 120  # the backtest starts once this many earlier listings are known
BOARD = {"mainboard": "Mainboard", "sme": "SME"}


def listed(archive: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Past IPOs with a known result, oldest first."""
    rows = []
    for i in archive:
        price, gain = i.get("price_max"), i.get("listing_gain_pct")
        if i.get("category") in BOARD and price and isinstance(gain, (int, float)):
            rows.append({
                "id": i["id"], "name": i["name"], "board": i["category"], "date": (i.get("dates") or {}).get("listing") or "",
                "gmp": None if i.get("gmp_inr") is None else 100 * i["gmp_inr"] / price, "gain": gain, "now": i.get("ltp_gain_pct"),
                "sub": i.get("subscription_total"), "lead": i.get("lead_manager"),
            })
    _name_leads(rows)
    return sorted(rows, key=lambda r: r["date"])


def _name_leads(rows: list[dict[str, Any]]) -> None:
    """The source's bank name and bank id often belong to two different banks of the same issue. The id leads; it gets
    the name it has in at least 70% of its IPOs, and an id without such a name is left out: no bank is given another's results."""
    names: dict[int, Counter[str]] = {}
    for r in rows:
        if r["lead"]:
            names.setdefault(r["lead"]["id"], Counter())[r["lead"]["name"]] += 1
    for r in rows:
        if r["lead"]:
            name, n = names[r["lead"]["id"]].most_common(1)[0]
            r["lead"] = {"id": r["lead"]["id"], "name": name} if n >= 0.7 * names[r["lead"]["id"]].total() else None


def _stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    gains = [r["gain"] for r in rows]
    now = [r["now"] for r in rows if isinstance(r["now"], (int, float))]
    return {
        "n": len(rows),
        "up": sum(g > 0 for g in gains),
        "median": round(median(gains), 1),
        "worst": round(min(gains), 1),
        "best": round(max(gains), 1),
        **({"now_n": len(now), "above_now": sum(v > 0 for v in now), "median_now": round(median(now), 1)} if now else {}),
    }


def _band(gmp: float | None) -> int:
    if gmp is None:
        return -1  # not known: in no GMP group, which is not the same as "no GMP"
    return next(k for k, (low, _) in enumerate(GMP_BANDS) if gmp >= low)


def _group(rows: list[dict[str, Any]], board: str, gmp: float | None) -> tuple[str, list[dict[str, Any]]]:
    """Past IPOs like this one and the words that describe them. gmp None = not quoted yet: the whole board."""
    same = [r for r in rows if r["board"] == board]
    if gmp is None:
        return f"{BOARD[board]} IPOs", same
    top = bottom = _band(gmp)
    while True:
        group = [r for r in same if top <= _band(r["gmp"]) <= bottom]
        if len(group) >= MIN_GROUP:
            break
        if bottom < len(GMP_BANDS) - 2:  # never mix "no GMP" into a band that has one
            bottom += 1
        elif top > 0 and bottom < len(GMP_BANDS) - 1:
            top -= 1
        else:
            break
    words = GMP_BANDS[top][1] if top == bottom else (
        f"a GMP above {GMP_BANDS[bottom][0]:g}%" if top == 0 else f"a GMP of {GMP_BANDS[bottom][0]:g} to {GMP_BANDS[top - 1][0]:g}%")
    return f"{BOARD[board]} IPOs with {words}", group


def _chance(group: list[dict[str, Any]], board_rows: list[dict[str, Any]]) -> float:
    """Share that listed above the issue price, pulled a little towards the whole board's share when few."""
    base = sum(r["gain"] > 0 for r in board_rows) / len(board_rows)
    return (sum(r["gain"] > 0 for r in group) + 2 * base) / (len(group) + 2)


def _interval(p: float, n: int) -> tuple[int, int]:
    """Wilson 90% interval in %: a small group gives a wide one."""
    z = 1.645
    mid = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return round(100 * max(0.0, mid - half)), round(100 * min(1.0, mid + half))


def live_gmp(ipo: dict[str, Any]) -> float | None:
    """GMP % of a live IPO. None: no source gave one, which does not mean there is no GMP."""
    return float(ipo["gmp_pct"]) if isinstance(ipo.get("gmp_pct"), (int, float)) else None


def similar(ipo: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """ipo['track']: how IPOs like this one did. `rows` from listed(); the IPO itself is left out."""
    board = ipo.get("category")
    if re.search(r"\b(invit|reit)\b", str(ipo.get("name")), re.I):
        return None  # a trust that pays out rent or tolls, not a company like the others
    rows = [r for r in rows if r["id"] != ipo.get("id")]
    board_rows = [r for r in rows if r["board"] == board]
    if len(board_rows) < RECENT:
        return None
    label, group = _group(rows, board, live_gmp(ipo))
    if not group:
        return None
    p = _chance(group, board_rows)
    low, high = _interval(p, len(group))
    out = {
        "label": label, **_stats(group), "chance": round(p, 3), "range": f"{low}-{high}%",
        "examples": [{"name": r["name"], "gain": r["gain"], "now": r["now"]} for r in reversed(group[-3:])],
    }
    if ipo.get("status") != "listed":
        out["demand"] = _by_demand(board_rows)
    lead = (ipo.get("profile") or {}).get("lead_manager")
    led = [r for r in rows if lead and r["lead"] and r["lead"]["id"] == lead["id"] and r["board"] == board]
    if len(led) >= MIN_LEAD:
        out["lead"] = {"name": led[-1]["lead"]["name"], **_stats(led)}
    return out


def _by_demand(board_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """How past IPOs of this board listed, by their final subscription. [low, high) times."""
    out = []
    for low, high in DEMAND_BANDS:
        group = [r for r in board_rows if r["sub"] and low <= r["sub"] and (high is None or r["sub"] < high)]
        if len(group) >= MIN_GROUP:
            s = _stats(group)
            out.append({"from": low, "to": high, **{k: s[k] for k in ("n", "up", "median", "worst")}})
    return out


def _backtest(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each listing estimated only from the ones before it, then compared with what happened."""
    seen: list[tuple[float, bool]] = []
    for k in range(BACKTEST_FROM, len(rows)):
        r = rows[k]
        before = [x for x in rows[:k] if x["date"] < r["date"]]
        board_rows = [x for x in before if x["board"] == r["board"]]
        _, group = _group(before, r["board"], r["gmp"])
        if group:
            seen.append((_chance(group, board_rows), r["gain"] > 0))
    out = []
    for low, high in ((0, 40), (40, 70), (70, 90), (90, 101)):
        hit = [(p, up) for p, up in seen if low <= 100 * p < high]
        if hit:
            out.append({"label": f"{low}-{min(high, 100)}%", "n": len(hit),
                        "expected": round(100 * sum(p for p, _ in hit) / len(hit)),
                        "actual": round(100 * sum(up for _, up in hit) / len(hit))})
    return out


def build_track_record(archive: list[dict[str, Any]], ts: str) -> dict[str, Any]:
    """track_record.json: the 'Reality check' screen."""
    rows = listed(archive)
    boards: dict[str, Any] = {}
    for board in BOARD:
        mine = [r for r in rows if r["board"] == board]
        if len(mine) < RECENT:
            continue
        held = [100 * ((100 + r["now"]) / (100 + r["gain"]) - 1) for r in mine
                if isinstance(r["now"], (int, float)) and r["gain"] > -100]
        gmp_rows = []
        for k, (_, words) in enumerate(GMP_BANDS):
            group = [r for r in mine if _band(r["gmp"]) == k]
            if group:
                gmp_rows.append({"label": words, **_stats(group)})
        leads: dict[int, list[dict[str, Any]]] = {}
        for r in mine:
            if r["lead"]:
                leads.setdefault(r["lead"]["id"], []).append(r)
        boards[board] = {
            **_stats(mine),
            "recent": _stats(mine[-RECENT:]),
            # Purchased at the listing price and kept until now.
            **({"held_median": round(median(held), 1)} if held else {}),
            "gmp": gmp_rows,
            "leads": sorted(
                ({"name": g[-1]["lead"]["name"], **_stats(g)} for g in leads.values() if len(g) >= MIN_LEAD),
                key=lambda x: -x["n"],
            ),
        }
    return {
        "schema_version": 1,
        "generated_at": ts,
        "from": rows[0]["date"] if rows else None,
        "to": rows[-1]["date"] if rows else None,
        "n": len(rows),
        "boards": boards,
        "backtest": _backtest(rows),
        "note": "Past listings, not a promise."
                + (" GMP here is the last one before listing; it can move until then." if any(r["gmp"] is not None for r in rows) else ""),
    }


def validate_track_record(data: Any) -> list[str]:
    if not isinstance(data, dict) or not isinstance(data.get("boards"), dict):
        return ["track_record: missing boards"]
    return [] if data["boards"] else ["track_record: no listed IPOs to measure"]
