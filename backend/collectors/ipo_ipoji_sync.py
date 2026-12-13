"""SSR HTML parsers and helpers for IPOji calendar discovery, Integrated Registry polling, and IPO Premium anchor files."""

from __future__ import annotations

import copy
import html as html_lib
import re
from datetime import date, datetime, timezone
from typing import Any, Callable

from .base import DomainRateLimiter, FetchResult, RobotsChecker, make_source, polite_fetch
from .gmp_collector import normalize_name
from .ipo_lifecycle import IST, _gmp_series, _normalize_company_name
from .ipo_profile import anchor_file_url

IPOJI_LIST_URL = "https://www.ipoji.com/ipo"
IPOPREMIUM_HOME = "https://www.ipopremium.in/"
INTEGRATED_TICKER_URL = "https://ipostatus.integratedregistry.in/RegistrarsToSTALink.aspx"
INTEGRATED_DROPDOWN_URL = "https://ipostatus.integratedregistry.in/RegistrarsToSTANew.aspx"

_NON_COMPANY_SLIDE_WORDS = ("compliance", "calendar", "holiday", "notice", "disclaimer")


def _strip_tags(fragment: str) -> str:
    return html_lib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment))).strip()


def _ipoji_detail_url(ipo: dict[str, Any]) -> str:
    url = str(ipo.get("ipoji_url") or "").strip()
    return url or f"https://www.ipoji.com/ipo/{ipo['id'].replace('_', '-')}-ipo"


def _parse_ipoji_dates(card_html: str) -> tuple[str, str] | None:
    """Extracts verified (open_iso, close_iso) dates, rejecting TBA sentinel dates like 2050-01-01."""
    date_block = re.search(r'<div[^>]*class=["\'][^"\']*ipo-card-date[^"\']*["\'][^>]*>(.*?)</div>', card_html, re.S)
    if not date_block:
        return None
    times = re.findall(r'<time[^>]*datetime=["\'](\d{4}-\d{2}-\d{2})["\'][^>]*>(.*?)</time>', date_block.group(1), re.S | re.I)
    if len(times) < 2:
        return None
    open_iso, open_label = times[0][0], _strip_tags(times[0][1]).lower()
    close_iso, close_label = times[1][0], _strip_tags(times[1][1]).lower()
    if not open_label or not close_label or "tba" in open_label or "tba" in close_label:
        return None
    try:
        d_open, d_close = date.fromisoformat(open_iso), date.fromisoformat(close_iso)
    except ValueError:
        return None
    if d_open.year >= 2040 or d_close.year >= 2040 or d_close < d_open:
        return None
    return open_iso, close_iso


def _parse_ipoji_price_band(val: str) -> tuple[float, float]:
    clean = _strip_tags(val)
    if not clean or "n/a" in clean.lower():
        return 0.0, 0.0
    nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", clean)]
    if not nums:
        return 0.0, 0.0
    pmin = nums[0]
    pmax = nums[1] if len(nums) >= 2 and nums[1] >= pmin else pmin
    return (pmin, pmax) if pmin > 0 and pmax >= pmin else (0.0, 0.0)


def _parse_ipoji_issue_size(val: str) -> float | None:
    clean = _strip_tags(val)
    if not clean or "n/a" in clean.lower():
        return None
    m = re.search(r"₹?\s*([\d,]+(?:\.\d+)?)\s*(?:Cr|Crore|Crores)\b", clean, re.I)
    return float(m.group(1).replace(",", "")) if m else None


def parse_ipoji_list_cards(page: str) -> list[dict[str, Any]]:
    """Parses SSR IPO cards from https://www.ipoji.com/ipo, keeping only cards with real Open/Close dates."""
    cards: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()
    for m in re.finditer(r'(<article\b[^>]*id=["\']ipo-card-ipo-list-([^"\']+)["\'][^>]*>.*?</article>)', page, re.S | re.I):
        block, id_slug = m.group(1), m.group(2).strip()
        href_m = re.search(r'data-agent-href=["\']/ipo/([^"\']+)["\']', block, re.I)
        slug = (href_m.group(1) if href_m else id_slug).strip("/")
        if not slug or slug in seen_slugs:
            continue

        dates = _parse_ipoji_dates(block)
        if not dates:
            continue

        h3_m = re.search(r'<h3\b[^>]*class=["\'][^"\']*ipo-card-name[^"\']*["\'][^>]*>(.*?)</h3>', block, re.S | re.I)
        title_m = re.search(r'<h3\b[^>]*title=["\']([^"\']+)["\']', block, re.I)
        name = _strip_tags(h3_m.group(1)) if h3_m else ""
        if not name and title_m:
            name = re.sub(r"\s+(?:limited|ltd)\.?\s*ipo$|\s+ipo$", "", html_lib.unescape(title_m.group(1)).strip(), flags=re.I)
        name = re.sub(r"\s+ipo$", "", name, flags=re.I).strip()
        if not name:
            continue

        seen_slugs.add(slug)
        ipotype_m = re.search(r'data-ipotype=["\']([^"\']+)["\']', block, re.I)
        board_m = re.search(r'data-ipo-board=["\']([^"\']+)["\']', block, re.I)
        ipotype = html_lib.unescape(ipotype_m.group(1)).strip() if ipotype_m else ""
        board_raw = (board_m.group(1) if board_m else "").strip().lower()
        is_sme = "sme" in f"{ipotype} {board_raw}".lower()
        if "nse sme" in ipotype.lower():
            exchanges = "NSE Emerge"
        elif "bse sme" in ipotype.lower():
            exchanges = "BSE SME"
        else:
            exchanges = "NSE Emerge" if is_sme else "NSE, BSE"

        badge_m = re.search(r'<span[^>]*class=["\'][^"\']*ipo-card-status-badge[^"\']*["\'][^>]*>(.*?)</span>', block, re.S | re.I)
        badge_text = _strip_tags(badge_m.group(1)) if badge_m else ""

        pmin, pmax = 0.0, 0.0
        lot_size = 0
        issue_size_cr: float | None = None
        for label_raw, val_raw in re.findall(
            r'<span[^>]*class=["\'][^"\']*ipo-card-secondary-label[^"\']*["\'][^>]*>(.*?)</span>\s*'
            r'<span[^>]*class=["\'][^"\']*ipo-card-body-value[^"\']*["\'][^>]*>(.*?)</span>',
            block,
            re.S | re.I,
        ):
            label = _strip_tags(label_raw).lower()
            if "offer price" in label or "price band" in label:
                pmin, pmax = _parse_ipoji_price_band(val_raw)
            elif "lot size" in label:
                digits = re.sub(r"[^\d]", "", _strip_tags(val_raw))
                lot_size = int(digits) if digits else 0
            elif "issue size" in label:
                issue_size_cr = _parse_ipoji_issue_size(val_raw)

        cards.append(
            {
                "slug": slug,
                "name": name,
                "open": dates[0],
                "close": dates[1],
                "category": "sme" if is_sme else "mainboard",
                "listing_exchanges": exchanges,
                "price_min": pmin,
                "price_max": pmax,
                "lot_size": lot_size,
                "issue_size_cr": issue_size_cr,
                "allotment_out": "allotment out" in badge_text.lower(),
                "detail_url": f"https://www.ipoji.com/ipo/{slug}",
            }
        )
    return cards


def fetch_ipoji_cards(
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    live_errors: list[str] | None = None,
    fetch_fn: Callable[..., FetchResult] = polite_fetch,
) -> list[dict[str, Any]]:
    """Fetches IPOji main IPO list safely; returns parsed date-verified cards."""
    res = fetch_fn(IPOJI_LIST_URL, robots=robots, limiter=limiter, timeout=12.0)
    if not res.ok:
        if live_errors is not None:
            live_errors.append(f"IPOji list: {res.error}")
        return []
    return parse_ipoji_list_cards(res.text)


def _name_keys(name: str) -> list[str]:
    """Every way one company is written: "Oravel Stays (OYO IPO)" is also "Oravel Stays" and "OYO"."""
    base = re.sub(r"\s+details$", "", name.strip(), flags=re.I)
    parts = [name, base, re.sub(r"\([^)]*\)", " ", base), *re.findall(r"\(([^)]*)\)", base)]
    return [k for k in dict.fromkeys(normalize_name(p) for p in parts) if len(k) >= 3 and k != "india"]


def _index_by_name(ipos: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Normalized name -> IPO. An IPO's own name always wins over another one's alias."""
    index: dict[str, dict[str, Any]] = {}
    for names in (lambda i: [i.get("name")], lambda i: i.get("aliases") or []):
        for ipo in ipos:
            for name in names(ipo):
                for key in _name_keys(str(name or "")):
                    index.setdefault(key, ipo)
    return index


def _match_cards(ipos: list[dict[str, Any]], cards: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Card slug -> the IPO we already have, by name, else by the same board, dates and price (Fibe is Social Worth)."""
    index = _index_by_name(ipos)
    found = {}
    for card in cards:
        if hit := next((index[k] for k in _name_keys(card["name"]) if k in index), None):
            found[card["slug"]] = hit

    def facts(category: Any, opens: Any, closes: Any, price: Any) -> tuple[Any, ...] | None:
        return (category, opens, closes, float(price)) if opens and closes and price else None

    taken = {id(i) for i in found.values()}
    free_ipos: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for ipo in ipos:
        dates = ipo.get("dates") or {}
        key = facts(ipo.get("category"), dates.get("open"), dates.get("close"), ipo.get("price_max"))
        if key and id(ipo) not in taken:
            free_ipos.setdefault(key, []).append(ipo)
    free_cards: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for card in cards:
        key = facts(card["category"], card["open"], card["close"], card["price_max"])
        if key and card["slug"] not in found:
            free_cards.setdefault(key, []).append(card)
    for key, left in free_cards.items():
        if len(left) == 1 and len(free_ipos.get(key, [])) == 1:  # two of a kind: do not guess
            found[left[0]["slug"]] = free_ipos[key][0]
    return found


def merge_ipoji_cards(
    ipos: list[dict[str, Any]],
    cards: list[dict[str, Any]],
    ts: str,
    now_utc: datetime | None = None,
    previous_by_id: dict[str, dict[str, Any]] | None = None,
) -> None:
    """Adds date-verified upcoming/open IPOs from IPOji and enriches existing entries without duplicating."""
    today_ist = (now_utc or datetime.now(timezone.utc)).astimezone(IST).date().isoformat()
    matched = _match_cards(ipos, cards)
    prev_index = _index_by_name([dict(p, id=pid) for pid, p in (previous_by_id or {}).items() if isinstance(p, dict)])
    existing_ids = {i["id"] for i in ipos if i.get("id")}
    src = make_source("IPOji Calendar (unofficial)", False, ts)

    for card in cards:
        norm = normalize_name(card["name"])
        if len(norm) < 3:
            continue
        existing = matched.get(card["slug"])
        if existing is not None:
            existing["ipoji_url"] = card["detail_url"]
            if card["name"] not in existing.setdefault("aliases", []):
                existing["aliases"].append(card["name"])  # registrars may list it under this name
            dates = existing.setdefault("dates", {})
            dates.setdefault("open", card["open"])
            dates.setdefault("close", card["close"])
            if not existing.get("price_max") and card["price_max"] > 0:
                existing["price_min"] = card["price_min"]
                existing["price_max"] = card["price_max"]
                existing.setdefault("sources", {})["price_band"] = dict(src)
            elif (
                existing.get("price_min")
                and existing.get("price_min") == existing.get("price_max")
                and 0 < card["price_min"] < existing["price_max"]
                and 0.5 * existing["price_max"] <= card["price_min"]
            ):
                existing["price_min"] = card["price_min"]
            if not existing.get("lot_size") and card["lot_size"] > 0:
                existing["lot_size"] = card["lot_size"]
            if not existing.get("issue_size_cr") and card["issue_size_cr"]:
                existing["issue_size_cr"] = card["issue_size_cr"]
            continue

        # Only create brand-new records for upcoming or currently open IPOs with known dates.
        if card["close"] < today_ist:
            continue
        prev = next((prev_index[k] for k in _name_keys(card["name"]) if k in prev_index), {})
        ipo_id = prev.get("id") or re.sub(r"[^a-z0-9]+", "_", _normalize_company_name(card["name"])).strip("_")
        if not ipo_id or ipo_id in existing_ids:
            continue
        existing_ids.add(ipo_id)
        pmin, pmax = card["price_min"], card["price_max"]
        entry: dict[str, Any] = {
            "id": ipo_id,
            "name": card["name"],
            "aliases": [card["name"]],
            "category": card["category"],
            "listing_exchanges": card["listing_exchanges"],
            "status": "open" if card["open"] <= today_ist else "upcoming",
            "registrar": "Check RHP / Exchange",
            "adapter_id": "generic_manual",
            "registrar_url": "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx",
            "lot_size": card["lot_size"],
            "price_min": pmin,
            "price_max": pmax,
            "issue_size_cr": card["issue_size_cr"] or 0.0,
            "subscription": {"retail": 0.0, "nii": 0.0, "qib": 0.0, "total": 0.0},
            "gmp_inr": 0,
            "gmp_pct": 0.0,
            "gmp_history": _gmp_series(pmax or 100.0, [("Latest", 0)]),
            "dates": {"open": card["open"], "close": card["close"]},
            "allotment_live": False,
            "detected_at": None,
            "allotment_sources": [],
            "ipoji_url": card["detail_url"],
            "data_origin": "live",
            "sources": {
                "price_band": dict(src),
                "subscription": make_source("Pending live bidding", False, ts),
                "gmp": make_source("Not Available", False, ts),
                "allotment_live": dict(src),
            },
        }
        if prev:  # the main source missed it this time: keep its registrar, allotment date and profile
            entry = {
                **entry,
                **copy.deepcopy(prev),
                "status": entry["status"],
                "dates": {**(prev.get("dates") or {}), **entry["dates"]},
                "ipoji_url": card["detail_url"],
            }
            if pmax and not prev.get("price_max"):
                entry.update(price_min=pmin, price_max=pmax)
            entry.pop("missing_since", None)
        ipos.append(entry)


def apply_ipoji_list_badges(
    ipos: list[dict[str, Any]],
    cards: list[dict[str, Any]],
    ts: str,
    now_utc: datetime | None = None,
) -> int:
    """Marks due allotment_pending IPOs whose IPOji list card badge already says 'Allotment Out'."""
    matched = _match_cards(ipos, cards)
    out_ids = {id(matched[c["slug"]]) for c in cards if c.get("allotment_out") and c["slug"] in matched}
    today = (now_utc or datetime.now(timezone.utc)).astimezone(IST).date().isoformat()
    updated = 0
    for ipo in ipos:
        due = str((ipo.get("dates") or {}).get("allotment") or "9999")[:10] <= today
        if ipo.get("status") != "allotment_pending" or not due or ipo.get("allotment_live"):
            continue
        if id(ipo) in out_ids:
            ipo["allotment_live"] = True
            ipo["status"] = "allotment_out"
            ipo["detected_at"] = ipo.get("detected_at") or ts
            ipo["allotment_sources"] = sorted(set(ipo.get("allotment_sources", []) + ["ipoji_status"]))
            ipo.setdefault("sources", {})["allotment_live"] = make_source("IPOji status (unofficial)", False, ts)
            updated += 1
    return updated


def parse_integrated_live_options(link_html: str, new_html: str = "") -> list[tuple[str, str]]:
    """Extracts live company names (and IDs where present) from Integrated Registry pages."""
    ddl_by_norm: dict[str, tuple[str, str]] = {}
    block = re.search(r'<select[^>]*id=["\']CompDdl2["\'][^>]*>(.*?)</select>', new_html, re.S | re.I)
    if block:
        for cid, cname in re.findall(r'<option[^>]*value=["\']([^"\']*)["\'][^>]*>([^<]+)</option>', block.group(1), re.I):
            clean_id, clean_name = cid.strip(), html_lib.unescape(cname).strip()
            if clean_id and clean_id != "0" and "select" not in clean_name.lower():
                ddl_by_norm[normalize_name(clean_name)] = (clean_id, clean_name)

    results: list[tuple[str, str]] = list(ddl_by_norm.values())
    # A new IPO gets its slide weeks earlier, with an "Offer Document" button; only "Check Allotment" means out.
    for slide in re.split(r'class="wn-slide[ "]', re.sub(r"<!--.*?-->", "", link_html, flags=re.S))[1:]:
        img = re.search(r"<img\b[^>]*wn-slide-img[^>]*>", slide, re.S | re.I)
        if not img or not re.search(r'wn-info-cta"[^>]*>\s*check\s+allotment', slide, re.I):
            continue
        img_tag = img.group(0)
        alt_m = re.search(r'\balt=["\']([^"\']+)["\']', img_tag, re.I)
        src_m = re.search(r'\bsrc=["\'][^"\']*?/([^/"\']+)\.(?:jpe?g|png|webp)["\']', img_tag, re.I)
        raw = html_lib.unescape(alt_m.group(1) if alt_m else (src_m.group(1) if src_m else "")).replace("_", " ").strip()
        if not raw or any(w in raw.lower() for w in _NON_COMPANY_SLIDE_WORDS):
            continue
        norm = normalize_name(raw)
        if len(norm) >= 5 and norm not in ddl_by_norm:
            ddl_by_norm[norm] = ("", raw)
            results.append(("", raw))
    return results


def _ipopremium_url(ipo: dict[str, Any], home: str) -> str | None:
    slug = ipo["id"].replace("_", "-")
    for url, theirs in re.findall(r'href="(https://www\.ipopremium\.in/view/ipo/\d+/([a-z0-9-]+))"', home):
        theirs = re.sub(r"-(ltd|limited)$", "", theirs)
        short, long = sorted((slug, theirs), key=len)
        if short == long or (len(short) >= 8 and long.startswith(short + "-")):
            return url
    return None


def find_anchor_file(
    ipo: dict[str, Any],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    fetch_fn: Callable[..., FetchResult] = polite_fetch,
) -> str | None:
    """Finds the published anchor list PDF/ZIP on IPOji or IPO Premium."""
    res = fetch_fn(_ipoji_detail_url(ipo), robots=robots, limiter=limiter, timeout=10.0)
    if res.ok and (found := anchor_file_url(res.text)):
        return found
    home = fetch_fn(IPOPREMIUM_HOME, robots=robots, limiter=limiter, timeout=10.0)
    url = _ipopremium_url(ipo, home.text) if home.ok else None
    detail = fetch_fn(url, robots=robots, limiter=limiter, timeout=10.0) if url else None
    m = re.search(r'href="(https://assets\.ipopremium\.in/[^"]*anchor[^"]*\.(?:pdf|zip))"', detail.text, re.I) if detail and detail.ok else None
    return m.group(1) if m else None
