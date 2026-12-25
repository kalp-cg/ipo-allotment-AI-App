"""News collector with URL/title deduplication, clustering, alias matching, and SEBI-safe tags."""

from __future__ import annotations

import hashlib
import html
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

from .base import DomainRateLimiter, RobotsChecker, polite_fetch, utc_now_iso
from .gmp_collector import SHOW_GMP

ALLOWED_TAGS = {
    "SEBI approval",
    "Opens",
    "Anchor",
    "GMP",
    "Allotment",
    "Listing",
    "Results",
    "Risk",
    "Other",
}

BANNED_ADVICE_RE = re.compile(
    r"\b(buy|sell|apply|avoid|guaranteed|sure\s+shot|must\s+apply|hold\s+long\s+term)\b",
    re.IGNORECASE,
)


# GMP headlines are left out (see SHOW_GMP), but not the warnings about it.
_GMP_NEWS = re.compile(r"^(?!.*\bsebi\b).*(\bgmp\b|\bgr[ea]y[ -]market\b)", re.I | re.S)


def normalize_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url.strip())
    query = urllib.parse.parse_qs(parsed.query)
    filtered = {k: v for k, v in query.items() if not k.startswith("utm_") and k not in ("fbclid", "gclid")}
    clean_query = urllib.parse.urlencode(filtered, doseq=True)
    return urllib.parse.urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), "", clean_query, ""))


def normalize_title(title: str) -> str:
    lowered = title.lower()
    cleaned = re.sub(r"[^a-z0-9\s]", " ", lowered)
    return re.sub(r"\s+", " ", cleaned).strip()


def infer_tag(headline: str) -> str:
    h = headline.lower()
    if "sebi" in h or "drhp" in h or "rhp" in h:
        return "SEBI approval"
    if "anchor" in h:
        return "Anchor"
    if "allot" in h or "basis of allotment" in h:
        return "Allotment"
    if "list" in h or "debut" in h:
        return "Listing"
    if "gmp" in h or "grey market" in h:
        return "GMP"
    if "open" in h or "price band" in h or "subscri" in h:
        return "Opens"
    if "result" in h or "q1" in h or "q2" in h or "q3" in h or "q4" in h:
        return "Results"
    if "risk" in h or "warning" in h or "probe" in h:
        return "Risk"
    return "Other"


# Market news: which share a headline is about, and whether the news itself is good or bad
# for that company. Plain keyword rules (no AI); "neutral" whenever the signals disagree.
_POSITIVE = re.compile(
    r"\b(bags?|bagged|wins?|won|secures?|secured|bags? .*order|order win|profit (rises|jumps|surges|soars|grows|doubles|up)"
    r"|net profit up|record (high|profit|revenue|sales)|upgrades?d?|dividend|bonus|buyback|nod|approval for|receives approval"
    r"|jumps?|surges?|soars?|rall(y|ies)|zooms?|hits 52-week high|upper circuit|beats estimates|turnaround|expands?|commissions?"
    r"|climbs?|surging|soaring|jumping|rallying|bounces? back|ends? [\d.]+ ?(pc|%) higher|multibaggers?|52-week highs?|fully (booked|subscribed)"
    r"|(booked|subscribed) [\d.]+ ?(x|times)|gets sebi approval|investment plan|plans? .{0,25}investment|capacity expansion)\b",
    re.IGNORECASE,
)
_NEGATIVE = re.compile(
    r"\b(loss (widens|narrows)?|net loss|profit (falls|declines|drops|slumps|down|dips)|falls?|slumps?|tanks?|crash(es|ed)?"
    r"|plunges?|declines?|penalty|fined?|raids?|probe|downgrades?d?|resigns?|default|fraud|lower circuit|hits 52-week low"
    r"|misses estimates|layoffs?|bans?|show-cause|tax demand|gst notice|crashed"
    r"|drops?|dropped|falling|slipping|tumbling|plunging|sinking|crashing|slips?|slipped|tumbles?|sinks?|skids?|wipeout|wealth eroders?|protests?|woes|unpaid|quits|exodus"
    r"|blocks|aborts?|laggards|52-week lows?|tepid|sell .{0,30}shares worth|insolvency|ed (raid|probe|attaches))\b",
    re.IGNORECASE,
)
# Tip-sheet stories ("3 stocks to buy") are recommendations, not news: never published.
_TIPS = re.compile(r"(?i)\b(stocks? to buy|to buy (today|now|for)|should you buy|recommends?|target price|buy or sell|top picks?|stock picks?|sees? (up to )?[\d.]+% (rise|upside|gain)|sees? (a )?(rise|upside) of|upside of|brokerages? (see|bet|bullish))\b")
_COMPANY_LEAD = re.compile(
    r"^([A-Z][\w&.'-]*(?:\s+(?:[A-Z0-9][\w&.'-]*|&|of)){0,4}?)\s+(?:shares?\b|stock\b|Q[1-4]\b|results?\b|bags?\b|bagged\b"
    r"|wins?\b|won\b|secures?\b|board\b|gets?\b|receives?\b|announces?\b|reports?\b|posts?\b|signs?\b|acquires?\b"
    r"|hits?\b|jumps?\b|surges?\b|falls?\b|rall(?:y|ies)\b|slumps?\b|tanks?\b|declares?\b|net\b|profit\b|arm\b|unit\b"
    r"|plans?\b|launches?\b|to\b|says?\b|approves?\b|IPO\b|SME\b|unveils?\b|fixes\b|sets\b|raises\b|files\b)"
)
_NOT_COMPANY = {
    "sensex", "nifty", "market", "markets", "stocks", "stock", "top", "best", "these", "why", "how", "what", "here",
    "sebi", "rbi", "india", "indian", "wall", "global", "us", "the", "this", "fii", "fiis", "dii", "diis", "gold", "rupee",
    "from", "who", "can", "is", "will",
}


def news_company(headline: str) -> str | None:
    m = _COMPANY_LEAD.match(headline.strip())
    if not m:
        return None
    name = re.sub(r"(?i)\s+(ltd|limited)\.?$", "", m.group(1)).strip()
    name = re.split(r"['’]s\b", name)[0].strip()  # "Vedanta's Anil Agarwal plans" -> Vedanta
    if name.split()[0].lower() in _NOT_COMPANY or " among " in headline[: len(name) + 8].lower():
        return None
    return name


_AMONG = re.compile(r"^([A-Z][\w&.'-]*(?:\s+[A-Z0-9][\w&.'-]*){0,3}),?\s+among\s+\d+")


def news_company_any(headline: str) -> str | None:
    """news_company, plus 'Patanjali Foods among 7 stocks ...' (one named share, not 'A and B among ...')."""
    found = news_company(headline)
    if found:
        return found
    m = _AMONG.match(headline.strip())
    if m and m.group(1).split()[0].lower() not in _NOT_COMPANY:
        return re.sub(r"(?i)\s+(ltd|limited)\.?$", "", m.group(1))
    return None


def news_sentiment(headline: str) -> str:
    pos, neg = len(_POSITIVE.findall(headline)), len(_NEGATIVE.findall(headline))
    return "positive" if pos > neg else "negative" if neg > pos else "neutral"


def _published(item: dict[str, Any]) -> datetime:
    raw = str(item.get("published_at") or "")
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return datetime.min.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def match_ipo_id(headline: str, ipos: list[dict[str, Any]]) -> str | None:
    h_lower = headline.lower()
    for ipo in ipos:
        isin = (ipo.get("isin") or "").lower()
        if isin and isin in h_lower:
            return ipo["id"]
        candidates = [ipo.get("name", ""), *ipo.get("aliases", [])]
        for alias in candidates:
            clean = re.sub(r"\s+(ltd|limited)\.?$", "", alias.strip().lower())
            if len(clean) >= 4 and clean in h_lower:
                return ipo["id"]
    return None


def deduplicate_and_cluster(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen_urls: set[str] = set()
    clusters: dict[str, dict[str, Any]] = {}

    for item in items:
        norm_url = normalize_url(item["url"])
        norm_t = normalize_title(item["headline"])
        if norm_url in seen_urls:
            continue
        seen_urls.add(norm_url)

        # Cluster by first 6 normalized words so similar headlines group together
        cluster_key = " ".join(norm_t.split()[:6])
        if cluster_key in clusters:
            existing = clusters[cluster_key]
            existing["cluster_count"] = existing.get("cluster_count", 1) + 1
            existing.setdefault("related_links", []).append({"source": item["source"], "url": norm_url})
            # Prefer official source as primary item
            if item.get("official") and not existing.get("official"):
                existing["headline"] = item["headline"]
                existing["source"] = item["source"]
                existing["url"] = norm_url
                existing["official"] = True
        else:
            copy_item = dict(item)
            copy_item["url"] = norm_url
            copy_item["cluster_count"] = 1
            copy_item["related_links"] = []
            clusters[cluster_key] = copy_item

    return list(clusters.values())


def parse_rss_items(
    xml_text: str,
    source_name: str,
    official: bool,
    fallback_ts: str | None = None,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    root = ET.fromstring(xml_text)
    for node in root.findall(".//item"):
        title = html.unescape(html.unescape((node.findtext("title") or "").strip()))
        link = (node.findtext("link") or "").strip()
        pub_date = (node.findtext("pubDate") or fallback_ts or utc_now_iso()).strip()
        if not title or not link:
            continue
        item_id = hashlib.sha256(f"{source_name}:{link}".encode("utf-8")).hexdigest()[:12]
        items.append(
            {
                "id": item_id,
                "headline": title,
                "source": source_name,
                "official": official,
                "published_at": pub_date,
                "url": link,
                "tag": infer_tag(title),
                "ipo_id": None,
                "ai_summary": None,
                "is_ai_written": False,
            }
        )
    return items


def seed_news(now: str | None = None) -> list[dict[str, Any]]:
    ts = now or utc_now_iso()
    return [
        {
            "id": "n_bharat_allot_1",
            "headline": "Bharat Grid Energy Basis of Allotment published; KFinTech status page live",
            "source": "NSE Corporate Filings",
            "official": True,
            "published_at": ts,
            "url": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
            "tag": "Allotment",
            "ipo_id": "bharat_grid_2026",
            "ai_summary": "Official basis of allotment filing is live and registrar page lists Bharat Grid Energy.",
            "is_ai_written": True,
        },
        {
            "id": "n_bharat_allot_2",
            "headline": "Bharat Grid Energy IPO allotment status out on KFinTech portal",
            "source": "Market Wire RSS",
            "official": False,
            "published_at": ts,
            "url": "https://example.com/news/bharat-grid-allotment?utm_source=rss",
            "tag": "Allotment",
            "ipo_id": "bharat_grid_2026",
            "ai_summary": None,
            "is_ai_written": False,
        },
        {
            "id": "n_kaveri_anchor_1",
            "headline": "Kaveri Microelectronics raises ₹262 Cr from anchor investors ahead of IPO open",
            "source": "BSE Exchange Filing",
            "official": True,
            "published_at": ts,
            "url": "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx",
            "tag": "Anchor",
            "ipo_id": "kaveri_semicon_2026",
            "ai_summary": "Anchor book allocation completed at the upper price band of ₹745 per share.",
            "is_ai_written": True,
        },
        {
            "id": "n_saurashtra_open_1",
            "headline": "Saurashtra Precision Castings SME IPO sets price band at ₹118-124",
            "source": "NSE Emerge",
            "official": True,
            "published_at": ts,
            "url": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
            "tag": "Opens",
            "ipo_id": "saurashtra_precision_sme_2026",
            "ai_summary": None,
            "is_ai_written": False,
        },
    ]


def validate_news_payload(data: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return ["news payload must contain 'items' list"]
    for idx, item in enumerate(data["items"]):
        for req in ("id", "headline", "source", "published_at", "url", "tag"):
            if not item.get(req):
                errors.append(f"News[{idx}] missing {req}")
        if item.get("tag") not in ALLOWED_TAGS:
            errors.append(f"News[{idx}] invalid tag {item.get('tag')}")
        ai_sum = item.get("ai_summary") or ""
        if BANNED_ADVICE_RE.search(ai_sum):
            errors.append(f"News[{idx}] ai_summary contains banned advisory phrase")
    return errors


DEFAULT_RSS_FEEDS: list[tuple[str, str, bool]] = [
    ("https://economictimes.indiatimes.com/markets/ipos/fpos/rssfeeds/14655708.cms", "ET Markets IPO", False),
    ("https://www.bseindia.com/data/xml/notices.xml", "BSE Notices", True),
]
# Company and stock news (robots.txt allows both; fetched politely).
MARKET_RSS_FEEDS: list[tuple[str, str, bool]] = [
    ("https://economictimes.indiatimes.com/markets/stocks/news/rssfeeds/2146842.cms", "Economic Times", False),
    ("https://www.livemint.com/rss/companies", "Mint", False),
]
MAX_MARKET_ITEMS = 400
NEWS_KEEP_DAYS = 10  # older headlines stay searchable in the app for this long


def collect_news(
    ipos: list[dict[str, Any]],
    rss_feeds: list[tuple[str, str, bool]] | None = None,
    use_live_network: bool = False,
    robots: RobotsChecker | None = None,
    limiter: DomainRateLimiter | None = None,
    include_samples: bool | None = None,
    now_utc: datetime | None = None,
    previous: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    ts = utc_now_iso(now_utc)
    if include_samples is None:
        include_samples = not use_live_network
    items = seed_news(ts) if include_samples else []
    for item in items:
        item["sample"] = True
    warnings: list[str] = []
    feeds = rss_feeds if rss_feeds is not None else DEFAULT_RSS_FEEDS + MARKET_RSS_FEEDS
    market_urls = {url for url, _, _ in MARKET_RSS_FEEDS}

    if use_live_network and feeds:
        r = robots or RobotsChecker()
        lim = limiter or DomainRateLimiter()
        for url, source_name, official in feeds:
            res = polite_fetch(url, robots=r, limiter=lim, timeout=8.0)
            if not res.ok:
                warnings.append(f"{source_name}: {res.error}")
                continue
            try:
                parsed = parse_rss_items(res.text, source_name, official, fallback_ts=ts)
            except Exception as exc:
                warnings.append(f"{source_name} XML parse error: {exc}")
                continue
            kind = "market" if url in market_urls else "ipo"
            for item in parsed:
                item["kind"] = kind
            items.extend(i for i in parsed if not (kind == "market" and _TIPS.search(i["headline"])))

    # Last run's headlines (live only) so a share's news stays findable for NEWS_KEEP_DAYS; fresh copies win.
    if use_live_network and previous:
        cutoff = (now_utc or datetime.now(timezone.utc)).timestamp() - NEWS_KEEP_DAYS * 86400
        items.extend(dict(p) for p in previous if not p.get("sample") and _published(p).timestamp() >= cutoff)

    if not SHOW_GMP:
        items = [i for i in items if not _GMP_NEWS.search(i["headline"])]
    for item in items:
        item.setdefault("kind", "ipo")
        if not item.get("ipo_id"):
            item["ipo_id"] = match_ipo_id(item["headline"], ipos)
        ipo_name = next((i.get("name") for i in ipos if i.get("id") == item["ipo_id"]), None)
        item["company"] = ipo_name or news_company_any(item["headline"])
        item["sentiment"] = news_sentiment(item["headline"])
    # Exchange circulars ("Daily Bulletin", surveillance lists, T-bill auctions) are noise unless about an IPO we track.
    items = [i for i in items if not (i.get("official") and not i.get("sample") and not i.get("ipo_id"))]

    clustered = sorted(deduplicate_and_cluster(items), key=_published, reverse=True)
    market = [i for i in clustered if i["kind"] == "market"][MAX_MARKET_ITEMS:]
    clustered = [i for i in clustered if i not in market]
    for item in clustered:  # one date format for the app: ISO UTC
        when = _published(item)
        if when.year > 1:
            item["published_at"] = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "schema_version": 1,
        "generated_at": ts,
        "data_mode": "sample" if include_samples and not use_live_network else ("mixed" if include_samples else "live"),
        "items": clustered,
    }
    status = {
        "ok": True,
        "last_success_at": ts,
        "warnings": warnings,
        "count": len(clustered),
    }
    return payload, status
