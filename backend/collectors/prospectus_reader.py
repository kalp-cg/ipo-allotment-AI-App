"""Finds each IPO's offer document and pulls the parts where problems hide, with PDF page numbers.

* Link: the IPO page's `prospectus_rhp` field. It is either the SEBI filing page (then we take the
  SEBI-published Abridged Prospectus PDF: a short official summary of the RHP) or a direct RHP PDF on
  the company's or lead manager's site (then we read its "Summary of the Offer Document" and the
  first pages of "Risk Factors").
* The excerpt goes only to the AI writer, marked [page N] so every point can cite its page. It is
  fetched only when an IPO's analysis has to be (re)written, never on every run.
* SEBI's own list of filed RHPs is the second source: when the page has no link yet, or its link is on a
  site that does not let us download.
* All fetches go through polite_fetch (robots.txt and per-domain rate limits).
"""

from __future__ import annotations

import gzip
import io
import logging
import re
import time
from typing import Any, Callable

from collectors.gmp_collector import normalize_name
from collectors.rhp_facts import rhp_facts

SEBI_RHP_LIST = "https://www.sebi.gov.in/sebiweb/home/HomeAction.do?doListing=yes&sid=3&ssid=15&smid=11"

PER_RUN = 6  # IPO pages looked at per run for a missing link
MAX_PDF_BYTES = 40_000_000
MAX_SCAN_PAGES = 1000
EXCERPT_CHARS = 150_000
FACTS_VERSION = 7  # bump to re-read every document's tables after a reader fix
FACTS_PER_RUN = 10  # offer documents downloaded per run just to read their tables; RHP_TABLES_S limits the time
MAX_READ_FAILS = 5  # then stop asking for a document that never downloads
_PAGES: dict[str, list[str]] = {}  # pdf url -> page texts, so one run downloads a document once

_RHP_FIELD = re.compile(r'prospectus_rhp\\?"\s*:\s*\\?"([^"\\]+)')
_SEBI_ABRIDGED = re.compile(r'https://www\.sebi\.gov\.in/sebi_data/commondocs/[^"\'\s<>]+?\.pdf', re.I)
_SEBI_FULL = re.compile(r'https://www\.sebi\.gov\.in/sebi_data/attachdocs/[^"\'\s<>]+?\.pdf', re.I)

FetchText = Callable[[str], str | None]
FetchBytes = Callable[[str], bytes | None]


def rhp_link(ipo_page_html: str) -> str | None:
    m = _RHP_FIELD.search(ipo_page_html or "")
    url = m.group(1).replace("\\/", "/") if m else None
    return url if url and url.startswith("https://") else None


def pdf_from_sebi_page(html: str) -> tuple[str | None, str]:
    """(pdf url, kind): the full RHP (customers, rivals, cash flow, every risk), else the short abridged one."""
    if full := _SEBI_FULL.findall(html or ""):
        return full[0], "rhp"
    abridged = [u for u in _SEBI_ABRIDGED.findall(html or "") if "abridged" in u.lower()]
    return (abridged[0], "abridged") if abridged else (None, "")


def sebi_rhp_pages(listing_html: str) -> dict[str, str]:
    """SEBI's latest filed RHPs: company name (normalized) -> filing page."""
    found = re.findall(
        r'https://www\.sebi\.gov\.in/filings/public-issues/[a-z]{3}-\d{4}/([a-z0-9-]+?)-rhp_\d+\.html', listing_html or "")
    urls = re.findall(
        r'https://www\.sebi\.gov\.in/filings/public-issues/[a-z]{3}-\d{4}/[a-z0-9-]+?-rhp_\d+\.html', listing_html or "")
    out: dict[str, str] = {}
    for slug, url in zip(found, urls):
        if not re.search(r"(?:corrigendum|addendum)-to$", slug):
            out.setdefault(normalize_name(slug.replace("-", " ")), url)  # newest first
    return out


def _on_sebi(ipo: dict[str, Any], pages: dict[str, str]) -> str | None:
    names = [ipo.get("name") or "", *(ipo.get("aliases") or [])]
    # "Oravel Stays (OYO IPO)": the registered name stands before the bracket.
    keys = {normalize_name(re.sub(r"\(.*?\)", " ", str(n))) for n in names}
    return next((pages[k] for k in keys if k in pages), None)


def attach_prospectus_links(
    ipos: list[dict[str, Any]],
    previous_by_id: dict[str, dict[str, Any]],
    fetch_text: FetchText,
    today: str,
) -> list[str]:
    """Sets ipo['prospectus'] = {pdf, kind, page}; looks once a day per IPO until found."""
    warnings: list[str] = []
    looked = 0
    sebi: dict[str, str] | None = None  # SEBI's list: read once, and only when some IPO needs it
    for ipo in ipos:
        prev = (previous_by_id.get(ipo.get("id")) or {}).get("prospectus")
        if prev:
            if prev.get("facts_v") != FACTS_VERSION and prev.get("facts"):
                # The two tables the last version could read wrongly; the rest stays until it is read again.
                prev = {**prev, "facts": {k: v for k, v in prev["facts"].items() if k not in ("money_use", "promoter_cost")}}
            ipo["prospectus"] = prev
        if ipo.get("data_origin") == "sample" or ipo.get("status") not in ("upcoming", "open", "allotment_pending"):
            continue
        known = (prev or {}).get("pdf")
        # A document whose site does not let us download it: SEBI may have the same one.
        stuck = known and prev.get("read_fails") and "facts" not in prev and "sebi.gov.in" not in known
        if (known and not stuck) or (prev or {}).get("sebi_checked_on" if known else "checked_on") == today:
            continue
        source = (ipo.get("profile") or {}).get("source_url")
        if not source or looked >= PER_RUN:
            continue
        info: dict[str, Any] = {"checked_on": today}
        try:
            if sebi is None:
                sebi = {}
                sebi = sebi_rhp_pages(fetch_text(SEBI_RHP_LIST) or "")
            link = _on_sebi(ipo, sebi)
            if link or not known:
                looked += 1
            if not link and not known:
                link = rhp_link(fetch_text(source) or "")
            if link and link.lower().split("?")[0].endswith(".pdf"):
                info.update(pdf=link, kind="rhp", page=link)
            elif link and "sebi.gov.in" in link:
                pdf, kind = pdf_from_sebi_page(fetch_text(link) or "")
                info.update(page=link)
                if pdf:
                    info.update(pdf=pdf, kind=kind)
        except Exception as exc:  # one site down must not stop the run
            warnings.append(f"prospectus {ipo.get('id')}: {type(exc).__name__}: {exc}"[:200])
        # Keep the link people can open when SEBI has nothing better.
        ipo["prospectus"] = {**prev, "sebi_checked_on": today} if known and not info.get("pdf") else info
    return warnings


def _heading(text: str) -> str:
    return re.sub(r"\s+", " ", text[:400]).upper()


# Full RHP: (headings, pages to take, character budget), where analysts find what retail investors miss.
SECTIONS = (
    (("SUMMARY OF THE OFFER DOCUMENT", "SUMMARY OF OFFER DOCUMENT", "OFFER DOCUMENT SUMMARY",
      "SUMMARY OF THE ISSUE DOCUMENT", "SUMMARY OF ISSUE DOCUMENT", "PROSPECTUS SUMMARY"), 10, 8000),
    (("RISK FACTORS",), 12, 24000),
    # What numbers miss: own technology, patents, approvals, capacity, customer concentration, order book, peers.
    (("OUR BUSINESS", "BUSINESS OVERVIEW"), 20, 48000),
    (("INDUSTRY OVERVIEW",), 3, 6000),
    (("MANAGEMENT'S DISCUSSION", "MANAGEMENT\u2019S DISCUSSION", "MANAGEMENTS DISCUSSION", "FINANCIAL CONDITION AND RESULTS OF OPERATIONS"), 3, 6500),
    (("KEY PERFORMANCE INDICATORS",), 1, 2500),
    (("OUTSTANDING LITIGATION",), 3, 4000),
    (("OBJECTS OF THE OFFER", "OBJECTS OF THE ISSUE"), 3, 8000),
    (("CONTINGENT LIABILITIES",), 1, 2000),
    (("RELATED PARTY TRANSACTIONS",), 1, 2000),
)
_BASIS = ("BASIS FOR OFFER PRICE", "BASIS FOR ISSUE PRICE", "BASIS OF OFFER PRICE", "BASIS OF ISSUE PRICE")
_WACA = "COST OF ACQUISITION"
_SHARE = re.compile(r"(?<!LOSS OF )(?<!LOSE )MARKET SHARES? (?:OF|IN)\b|(?:LARGEST|LEADING) [A-Z ,&-]{0,80}(?:IN INDIA|GLOBALLY|IN THE WORLD)"
                    r"[^.]{0,120}(?:MARKET SHARE|IN TERMS OF|BY REVENUE|BY VOLUME)")
# Abridged prospectus: pages ranked by these words.
_KEYWORDS = ("TOP 10", "TOP TEN", "CUSTOMER", "LITIGATION", "CRIMINAL", "WEIGHTED AVERAGE COST", "RISK",
             "OBJECTS", "CONTINGENT", "RELATED PART", "AUDITOR", "REPAYMENT", "PLEDGE", "PROMOTER",
             "PROPRIETARY", "PATENT", "IN-HOUSE", "ORDER BOOK", "MARKET SHARE", "DEFENCE", "CERTIFI",
             "STRENGTHS", "PEER", "INDUSTRY")


# A numbered risk: "2. 57.55% of our loans are personal loans. Any fall ...". Its first lines say what it is.
_RISK_TITLE = re.compile(r"^[ \t]*\d{1,3}\.[ \t]+[A-Z\d\u201c\"(][^\n]{30,}(?:\n[^\n]{20,}){0,3}", re.M)
RISK_PAGES = 70


def _blocks(pages: list[str], chosen: dict[int, int]) -> str:
    out = []
    for i in sorted(chosen):
        # Without the number printed on the page, or the AI cites it instead of the PDF page.
        text = re.sub(r"^\s*(?:Page\s*\|?\s*)?\d{1,3}[ \t]*\n|\n[ \t]*\d{1,3}\s*$", "\n", pages[i])
        text = re.sub(r"[ \t]+", " ", text[: chosen[i]]).strip()
        if text:
            out.append(f"[page {i + 1}]\n{text}\n")
    return "\n".join(out)[:EXCERPT_CHARS]


def excerpt_from_pages(pages: list[str], kind: str) -> str:
    """'[page N]' blocks in page order, at most EXCERPT_CHARS."""
    flat = [re.sub(r"\s+", " ", t).upper() for t in pages]
    chosen: dict[int, int] = {}
    if kind == "abridged":
        score = {i: sum(t.count(k) for k in _KEYWORDS) for i, t in enumerate(flat) if t.strip()}
        size = 0
        for i in sorted(score, key=lambda i: (-score[i], i)):
            if score[i] == 0 or size + len(pages[i]) > EXCERPT_CHARS:
                continue
            chosen[i] = len(pages[i])
            size += len(pages[i])
        return _blocks(pages, chosen)

    def start_of(names: tuple[str, ...]) -> int | None:
        # The chapter itself: its title alone on a line, in capitals. Risk pages only mention "Our Business".
        for i, text in enumerate(pages):
            if "CONTENTS" in flat[i][:400]:
                continue
            for line in [x for x in text.split("\n") if x.strip()][:6]:
                title = re.sub(r"^\s*(?:SECTION\s+[IVXL]+\s*[:\-\u2013]*\s*)?", "", line)
                if title == title.upper() and re.sub(r"\s+", " ", title).strip(" :").startswith(names):
                    return i
        for i, text in enumerate(flat):
            # A heading sits at the very top of its page (after the page number).
            head = text[:160]
            # "Risks relating to our business" is a risk page, not the business chapter.
            if "OUR BUSINESS" in names and "RISK" in head:
                continue
            if "CONTENTS" not in text[:400] and any(n in head for n in names):
                return i
        return None

    has_summary = start_of(SECTIONS[0][0]) is not None
    for names, take, budget in SECTIONS:
        if names == ("RISK FACTORS",) and not has_summary:
            budget += 8000  # the summary's share goes to risks
        start = start_of(names)
        if start is None:
            continue
        for i in range(start, min(start + take, len(pages))):
            if budget <= 0:
                break
            if i not in chosen:
                chosen[i] = min(len(pages[i]), budget)
                budget -= chosen[i]
    # Risks go on for 40 pages and more: past the pages taken whole, keep each risk's opening lines.
    risks = start_of(("RISK FACTORS",))
    if risks is not None:
        pages = list(pages)
        for i in range(risks, min(risks + RISK_PAGES, len(pages))):
            if i > risks and re.match(r"\s*(?:\d+\s+)?SECTION [IVXL]+\b", flat[i]):
                break  # the next section
            titles = "\n".join(m[:450] for m in _RISK_TITLE.findall(pages[i])) if i not in chosen else ""
            if titles:
                pages[i] = titles
                chosen[i] = len(titles)
    # What promoters paid per share sits inside "Basis for Offer Price".
    basis = start_of(_BASIS)
    if basis is not None:
        waca = next((i for i in range(basis, min(basis + 25, len(pages))) if _WACA in flat[i]), basis)
        chosen.setdefault(waca, min(len(pages[waca]), 4000))
    # The promoters' chapter: capitals only, because the glossary and risk pages name it in normal text.
    promoters = next((i for i, t in enumerate(pages)
                      if "OUR PROMOTER" in re.sub(r"\s+", " ", t[:400])[:160] and "CONTENTS" not in flat[i][:400]), None)
    if promoters is not None:
        chosen.setdefault(promoters, min(len(pages[promoters]), 4000))
    # The company's share of its market is stated on a page or two, anywhere in the document.
    claims = {i: len(_SHARE.findall(t)) for i, t in enumerate(flat) if i not in chosen}
    for i in sorted((i for i in claims if claims[i]), key=lambda i: (-claims[i], i))[:2]:
        chosen[i] = min(len(pages[i]), 4000)
    return _blocks(pages, chosen)


def pdf_pages(data: bytes) -> list[str]:
    from pypdf import PdfReader  # pipeline-only dependency

    logging.getLogger("pypdf").setLevel(logging.ERROR)  # broken-xref warnings are harmless and noisy

    reader = PdfReader(io.BytesIO(data))
    pages = []
    for page in reader.pages[:MAX_SCAN_PAGES]:
        try:
            pages.append(page.extract_text() or "")
        except Exception:
            pages.append("")
    return pages


def load_excerpt(ipo: dict[str, Any], fetch_bytes: FetchBytes) -> str:
    """Downloads the PDF and returns the page-marked excerpt; '' when unavailable."""
    info = ipo.get("prospectus") or {}
    if not info.get("pdf"):
        return ""
    pages = load_pages(info["pdf"], fetch_bytes)
    if not pages:
        return ""
    if info.get("facts_v") != FACTS_VERSION:
        info.update(facts=rhp_facts(pages), facts_v=FACTS_VERSION)
    return excerpt_from_pages(pages, info.get("kind", "rhp"))


def load_pages(url: str, fetch_bytes: FetchBytes) -> list[str]:
    if url not in _PAGES:
        data = fetch_bytes(url)
        if data and data.startswith(b"\x1f\x8b"):  # some sites always send it compressed
            data = gzip.decompress(data)
        _PAGES[url] = pdf_pages(data) if data and data.startswith(b"%PDF") else []
    return _PAGES[url]


def read_rhp_tables(
    ipos: list[dict[str, Any]], fetch_bytes: FetchBytes, deadline: float, per_run: int = FACTS_PER_RUN
) -> list[str]:
    """Fills ipo['prospectus']['facts'] (rivals' P/E, promoters' cost, use of money, cash flow) once per document.

    Open IPOs first. A document that does not download is tried again on later runs, MAX_READ_FAILS times; a new
    document link (the RHP replacing a draft) starts over because the prospectus entry is replaced.
    """
    order = {"open": 0, "upcoming": 1, "allotment_pending": 2}
    todo = [
        i for i in sorted(ipos, key=lambda i: order.get(i.get("status", ""), 3))
        if (i.get("prospectus") or {}).get("pdf") and ("facts" not in i["prospectus"] or i["prospectus"].get("facts_v") != FACTS_VERSION)
        and i.get("status") in order
        # A new reader version also gets new tries: the download itself may work now.
        and (i["prospectus"].get("read_fails", 0) < MAX_READ_FAILS or i["prospectus"].get("fails_v") != FACTS_VERSION)
    ]
    warnings: list[str] = []
    for ipo in todo[:per_run]:
        if time.monotonic() > deadline:
            break
        info = ipo["prospectus"]
        try:
            if pages := load_pages(info["pdf"], fetch_bytes):
                info.update(facts=rhp_facts(pages), facts_v=FACTS_VERSION)
                continue
            why = "document did not download"
        except Exception as exc:  # one bad PDF must not stop the run
            why = f"{type(exc).__name__}: {exc}"
        info["read_fails"] = (info.get("read_fails", 0) if info.get("fails_v") == FACTS_VERSION else 0) + 1
        info["fails_v"] = FACTS_VERSION
        warnings.append(f"rhp tables {ipo.get('id')}: {why}"[:200])
    return warnings
