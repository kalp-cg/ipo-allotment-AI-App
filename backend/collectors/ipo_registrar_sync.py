"""Registrar dropdown syncing, BSE allotment notices, and IPOji status badge checks."""

from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from typing import Any, Callable

from .base import DomainRateLimiter, FetchResult, RobotsChecker, make_source, polite_fetch
from .gmp_collector import normalize_name
from .ipo_ipoji_sync import (
    INTEGRATED_DROPDOWN_URL,
    INTEGRATED_TICKER_URL,
    apply_ipoji_list_badges,
    parse_integrated_live_options,
)
from .ipo_lifecycle import IST, REGISTRAR_LIST_ENDPOINTS

BSE_ANNOUNCEMENTS_ENDPOINT = (
    "https://api.bseindia.com/BseIndiaAPI/api/AnnGetData/w?strCat=-1&strPrevDate=&strScrip=&strSearch=Basis%20of%20Allotment&strToDate=&strType=C"
)

_REGISTRAR_BROWSER_UA = (
    "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Mobile Safari/537.36"
)
_REGISTRAR_NOISE = frozenset({
    "ltd", "limited", "pvt", "private", "india", "industries", "industry",
    "infra", "technologies", "technology", "tech", "services", "service",
    "solutions", "projects", "products", "enterprises", "enterprise",
    "holdings", "holding", "ipo", "sme", "ncd", "the", "and", "co", "corp",
})


def _ipoji_url(ipo: dict[str, Any]) -> str:
    url = str(ipo.get("ipoji_url") or "").strip()
    return url or f"https://www.ipoji.com/ipo/{ipo['id'].replace('_', '-')}-ipo"


def _awaiting_anchor(ipo: dict[str, Any], profile: dict[str, Any] | None, now: datetime) -> bool:
    anchor = (profile or {}).get("anchor") or {}
    today_ist = now.astimezone(IST).date().isoformat()
    return (
        ipo.get("status") in ("upcoming", "open")
        and not anchor.get("published")
        and bool(anchor.get("date"))
        and anchor["date"] <= today_ist
    )


def _registrar_http_get(
    url: str,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    limiter: DomainRateLimiter | None = None,
    timeout: float = 8.0,
) -> str:
    """Rate-limited HTTPS helper for public registrar company-list endpoints."""
    if limiter is not None:
        limiter.wait(url)
    default_headers = {
        "User-Agent": _REGISTRAR_BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-IN,en;q=0.9",
        **(headers or {}),
    }
    req = urllib.request.Request(url, data=data, headers=default_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}: {exc.reason}") from exc


def check_allotment_live_on_registrar(
    ipo: dict[str, Any],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    page_cache: dict[str, tuple[bool, str, str | None]] | None = None,
    fetch_fn: Callable[..., FetchResult] = polite_fetch,
) -> tuple[bool, str | None]:
    """Polite check of registrar IPO dropdown/list (no PAN, no captcha), cached per endpoint."""
    adapter_id = ipo.get("adapter_id", "")
    endpoint = REGISTRAR_LIST_ENDPOINTS.get(adapter_id)
    if not endpoint:
        return False, None

    urls = [endpoint["url"], *endpoint.get("alt_urls", [])]
    html_lower = ""
    last_err: str | None = None

    for url in urls:
        if page_cache is not None and url in page_cache:
            ok, cached_text, cached_err = page_cache[url]
        else:
            res = fetch_fn(url, robots=robots, limiter=limiter, timeout=6.0)
            ok = res.ok
            cached_text = res.text.lower() if res.ok else ""
            cached_err = None if res.ok else res.error
            if page_cache is not None:
                page_cache[url] = (ok, cached_text, cached_err)
        if ok and cached_text:
            html_lower = cached_text
            last_err = None
            break
        last_err = cached_err

    if not html_lower:
        return False, last_err

    for alias in [ipo.get("name", ""), *ipo.get("aliases", [])]:
        clean = re.sub(r"\s+(ltd|limited)\.?$", "", alias.strip().lower())
        if len(clean) >= 5 and clean in html_lower:
            return True, None
    return False, None


def _check_allotment_badges(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    previous_by_id: dict[str, dict[str, Any]],
    now_utc: datetime | None = None,
    fetch_fn: Callable[..., FetchResult] = polite_fetch,
    ipoji_url_fn: Callable[[dict[str, Any]], str] = _ipoji_url,
    ipoji_cards: list[dict[str, Any]] | None = None,
    live_errors: list[str] | None = None,
) -> None:
    """Backup for registrars that block us: IPOji's own "Allotment Out" label, from the allotment day on."""
    if ipoji_cards:
        apply_ipoji_list_badges(ipos, ipoji_cards, ts, now_utc=now_utc)
    today = (now_utc or datetime.now(timezone.utc)).astimezone(IST).date().isoformat()
    for ipo in ipos:
        due = str((ipo.get("dates") or {}).get("allotment") or "9999")[:10] <= today
        if (
            ipo.get("status") != "allotment_pending"
            or ipo.get("allotment_live")
            or not due
            or previous_by_id.get(ipo["id"], {}).get("allotment_live")
        ):
            continue
        url = ipoji_url_fn(ipo)
        res = fetch_fn(url, robots=robots, limiter=limiter, timeout=10.0)
        if not res.ok and live_errors is not None:
            live_errors.append(f"IPOji status {ipo['id']}: {res.error}")
        slug = url.rsplit("/", 1)[1]
        if res.ok and re.search(rf'data-ipo-slug="{re.escape(slug)}"\s+data-ipo-status="Allotment Out"', res.text):
            ipo["allotment_live"] = True
            ipo["status"] = "allotment_out"
            ipo["detected_at"] = ipo.get("detected_at") or ts
            ipo["allotment_sources"] = sorted(set(ipo.get("allotment_sources", []) + ["ipoji_status"]))
            ipo.setdefault("sources", {})["allotment_live"] = make_source("IPOji status (unofficial)", False, ts)


def _check_bse_allotment_notices(
    ipos: list[dict[str, Any]],
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    ts: str,
    live_errors: list[str],
    fetch_fn: Callable[..., FetchResult] = polite_fetch,
) -> None:
    """Checks BSE Basis of Allotment corporate announcements when allowed."""
    res = fetch_fn(BSE_ANNOUNCEMENTS_ENDPOINT, robots=robots, limiter=limiter, timeout=6.0)
    if not res.ok:
        live_errors.append(f"BSE Announcements: {res.error}")
        return
    text_lower = res.text.lower()
    if "basis of allotment" not in text_lower and "allotment" not in text_lower:
        return
    for ipo in ipos:
        if ipo.get("status") not in ("open", "allotment_pending") or ipo.get("allotment_live"):
            continue
        for alias in [ipo.get("name", ""), *ipo.get("aliases", [])]:
            clean = re.sub(r"\s+(ltd|limited)\.?$", "", alias.strip().lower())
            if len(clean) >= 5 and clean in text_lower:
                ipo["allotment_live"] = True
                ipo["status"] = "allotment_out"
                ipo["detected_at"] = ipo.get("detected_at") or ts
                ipo["allotment_sources"] = sorted(set(ipo.get("allotment_sources", []) + ["bse_basis_of_allotment"]))
                ipo["sources"]["allotment_live"] = make_source("BSE Allotment Notice", True, ts)
                break


def _registrar_tokens(raw: str) -> list[str]:
    cleaned = html.unescape(raw).lower().replace("&", " ")
    cleaned = re.sub(r"\s*-\s*sme\s*ipo$", "", cleaned)
    cleaned = re.sub(r"\([^)]*\)", " ", cleaned)
    return [t for t in re.findall(r"[a-z0-9]+", cleaned) if t not in _REGISTRAR_NOISE]


def _token_match(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 5 and (a + "s" == b or b + "s" == a))


def _score_registrar_match(cand_tokens: list[str], opt_tokens: list[str]) -> int:
    if not cand_tokens or not opt_tokens:
        return -1
    if len(cand_tokens) == len(opt_tokens) and all(_token_match(a, b) for a, b in zip(cand_tokens, opt_tokens)):
        return 1000
    cand_compact, opt_compact = "".join(cand_tokens), "".join(opt_tokens)
    if cand_compact == opt_compact:
        return 1000
    hits = sum(1 for ct in cand_tokens if any(_token_match(ct, ot) for ot in opt_tokens))
    if hits == len(cand_tokens) and (hits >= 2 or len(cand_compact) >= 7):
        return 300 + hits * 50 - min(49, max(0, len(opt_tokens) - hits) * 5)
    if (
        len(cand_compact) >= 8
        and len(opt_compact) >= 8
        and min(len(cand_compact), len(opt_compact)) * 10 >= max(len(cand_compact), len(opt_compact)) * 6
        and (opt_compact.startswith(cand_compact) or cand_compact.startswith(opt_compact))
    ):
        return 250
    return -1


def _bind_registrar_matches(
    ipos: list[dict[str, Any]],
    live_by_adapter: dict[str, list[tuple[str, str]]],
    ts: str,
    now_utc: datetime | None = None,
) -> None:
    """Binds registrar company IDs and flips allotment_live conservatively."""
    today = (now_utc or datetime.now(timezone.utc)).astimezone(IST).date()
    index = {
        aid: {normalize_name(re.sub(r"\s*-\s*sme\s*ipo$", "", html.unescape(cname), flags=re.I)): cid for cid, cname in opts}
        for aid, opts in live_by_adapter.items()
    }
    tokenized = {
        aid: [(cid, _registrar_tokens(cname)) for cid, cname in opts]
        for aid, opts in live_by_adapter.items()
    }
    for ipo in ipos:
        raw_name = ipo.get("name", "")
        target = normalize_name(raw_name)
        if len(target) < 5:
            continue
        known = ipo.get("adapter_id", "")
        candidates = [known] if known in index else list(index)
        aid = next((a for a in candidates if target in index[a]), None)
        matched_cid = index[aid][target] if aid is not None else ""
        if aid is None:
            best_score, best_aid, best_cid = -1, None, ""
            name_pool = [raw_name, *(str(a) for a in (ipo.get("aliases") or []) if len(str(a).strip()) >= 5)]
            for cand in name_pool:
                cand_tokens = _registrar_tokens(cand)
                if not cand_tokens:
                    continue
                for a in candidates:
                    for cid, opt_tokens in tokenized.get(a, ()):
                        score = _score_registrar_match(cand_tokens, opt_tokens)
                        if score > best_score:
                            best_score, best_aid, best_cid = score, a, cid
            if best_score <= 0 or best_aid is None:
                continue
            aid, matched_cid = best_aid, best_cid
        if matched_cid:
            ipo["registrar_company_id"] = matched_cid
        if known not in REGISTRAR_LIST_ENDPOINTS:
            ipo["adapter_id"] = aid
            ipo["registrar"] = REGISTRAR_LIST_ENDPOINTS[aid]["name"]
            ipo["registrar_url"] = REGISTRAR_LIST_ENDPOINTS[aid]["url"]
        allot_raw = str((ipo.get("dates") or {}).get("allotment") or "")[:10]
        try:
            allotment_day = date.fromisoformat(allot_raw)
        except ValueError:
            allotment_day = None
        if ipo.get("status") == "allotment_pending" and allotment_day is not None and today >= allotment_day:
            ipo["allotment_live"] = True
            ipo["status"] = "allotment_out"
            ipo["detected_at"] = ipo.get("detected_at") or ts
            ipo["allotment_sources"] = sorted(set(ipo.get("allotment_sources", []) + ["registrar_api_dropdown"]))
            ipo.setdefault("sources", {})["allotment_live"] = make_source(
                f"{REGISTRAR_LIST_ENDPOINTS[aid]['name']} IPO list", True, ts
            )


def _sync_live_registrar_dropdowns(
    ipos: list[dict[str, Any]],
    ts: str,
    registrar_health: dict[str, dict[str, Any]],
    live_errors: list[str],
    now_utc: datetime | None = None,
    limiter: DomainRateLimiter | None = None,
    fetch_fn: Callable[[str, dict[str, str] | None, bytes | None], str] | None = None,
    only: set[str] | None = None,
) -> None:
    """Polls registrar company-list endpoints (or `only` subset) and binds live IDs."""
    lim = limiter or DomainRateLimiter(min_interval_sec=0.5)
    get_fn = fetch_fn or (lambda url, headers=None, data=None: _registrar_http_get(url, headers=headers, data=data, limiter=lim))
    live_by_adapter: dict[str, list[tuple[str, str]]] = {}

    def _select_options(page: str, select_id: str) -> list[tuple[str, str]]:
        block = re.search(rf'<select[^>]*id=["\']{select_id}["\'][^>]*>(.*?)</select>', page, re.S | re.I)
        if not block:
            return []
        return [
            (cid.strip(), cname.strip())
            for cid, cname in re.findall(r'<option[^>]*value=["\']([^"\']+)["\'][^>]*>([^<]+)</option>', block.group(1), re.I)
            if cid and cid != "0" and "select" not in cname.lower()
        ]

    def _load_integrated() -> list[tuple[str, str]]:
        link_html, new_html = "", ""
        last_exc: Exception | None = None
        for idx, url in enumerate((INTEGRATED_TICKER_URL, INTEGRATED_DROPDOWN_URL)):
            try:
                body = get_fn(url, None, None)
                if idx == 0:
                    link_html = body
                else:
                    new_html = body
            except Exception as exc:
                last_exc = exc
        if not link_html and not new_html and last_exc is not None:
            raise last_exc
        return parse_integrated_live_options(link_html, new_html)

    loaders: dict[str, Callable[[], list[tuple[str, str]]]] = {
        "mufg_intime": lambda: re.findall(
            r"<company_id>(\d+)</company_id>.*?<companyname>(.*?)</companyname>",
            json.loads(get_fn("https://in.mpms.mufg.com/Initial_Offer/IPO.aspx/GetDetails", {"Content-Type": "application/json"}, b"{}")).get("d", ""),
            re.S,
        ),
        "bigshare": lambda: _select_options(
            get_fn("https://ipo.bigshareonline.com/IPO_Status.html", {"Referer": "https://ipo.bigshareonline.com/"}, None),
            "ddlCompany",
        ),
        "skyline": lambda: _select_options(get_fn("https://www.skylinerta.com/display_application.php", None, None), "company"),
        "integrated": _load_integrated,
    }

    for aid, fn in loaders.items():
        if only is not None and aid not in only:
            continue
        try:
            opts = fn()
            live_by_adapter[aid] = [(cid.strip(), cname.strip()) for cid, cname in opts]
            registrar_health[aid] = {"name": REGISTRAR_LIST_ENDPOINTS[aid]["name"], "ok": True, "error": None, "at": ts}
        except Exception as exc:
            registrar_health[aid] = {"name": REGISTRAR_LIST_ENDPOINTS[aid]["name"], "ok": False, "error": str(exc), "at": ts}
            live_errors.append(f"{aid}: {exc}")

    if only is None or "kfintech" in only:
        kfin_errors: list[str] = []
        parsed_kfin = False
        for kfin_base in ("https://ipostatus.kfintech.com", "https://ris.kfintech.com/ipostatus"):
            kfin_headers = {"Referer": f"{kfin_base}/", "Accept": "*/*"}
            try:
                main_js = ""
                raw_manifest = get_fn(f"{kfin_base}/asset-manifest.json", kfin_headers, None)
                try:
                    manifest = json.loads(raw_manifest)
                    main_js = str((manifest.get("files") or {}).get("main.js") or "").lstrip("./")
                except ValueError:
                    main_js = ""
                if not main_js:
                    index_html = raw_manifest if "<script" in raw_manifest else get_fn(f"{kfin_base}/", kfin_headers, None)
                    js_match = re.search(r'<script[^>]+src=["\']([^"\']*main[^"\']*\.js)["\']', index_html, re.I)
                    main_js = js_match.group(1).lstrip("./") if js_match else ""
                if main_js:
                    js_url = main_js if main_js.startswith("http") else f"{kfin_base}/{main_js}"
                    js = get_fn(js_url, kfin_headers, None)
                    m = re.search(r"""JSON\.parse\('(\[\{"clientId".*?\])'\)""", js)
                    if m:
                        rows = json.loads(m.group(1))
                        live_by_adapter["kfintech"] = [(str(x["clientId"]), str(x["name"])) for x in rows if x.get("clientId")]
                        registrar_health["kfintech"] = {"name": REGISTRAR_LIST_ENDPOINTS["kfintech"]["name"], "ok": True, "error": None, "at": ts}
                        parsed_kfin = True
                        break
                kfin_errors.append(f"{kfin_base}: clientId list not found in main bundle")
            except Exception as exc:
                kfin_errors.append(f"{kfin_base}: {exc}")
        if not parsed_kfin:
            msg = " | ".join(kfin_errors) or "clientId list not found in main bundle"
            registrar_health["kfintech"] = {"name": REGISTRAR_LIST_ENDPOINTS["kfintech"]["name"], "ok": False, "error": msg, "at": ts}
            live_errors.append(f"kfintech: {msg}")

    _bind_registrar_matches(ipos, live_by_adapter, ts, now_utc=now_utc)
