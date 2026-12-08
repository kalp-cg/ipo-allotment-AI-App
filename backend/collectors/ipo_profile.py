"""Company profile from the aggregator's public IPO detail page (unofficial).

Gives the app (and the AI writer) grounded facts that exchange feeds do not carry:
the company logo, what the business does, strengths, restated financials, KPIs and
promoter holding. Everything here is secondary data and is labelled unofficial.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from typing import Any

_CELL = r'<td[^>]*class="{cls}"[^>]*>(.*?)</td>'


def _text(fragment: str) -> str:
    return html_lib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment))).strip()


def _num(s: str) -> float | None:
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", s)
    return float(m.group(0).replace(",", "")) if m else None


def detail_url_for(gmp_url: str | None) -> str | None:
    """/gmp/<slug>/<id>/ and /ipo/<slug>/<id>/ share slug and id on the aggregator."""
    if not gmp_url or "/gmp/" not in gmp_url:
        return None
    return gmp_url.replace("/gmp/", "/ipo/", 1)


def _logo(page: str) -> str | None:
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for node in data if isinstance(data, list) else [data]:
            image = node.get("image") if isinstance(node, dict) else None
            if isinstance(image, str) and "/images/ipo/" in image:
                return image
    return None


def _info_cell(page: str, label: str) -> str | None:
    m = re.search(rf"<td>{re.escape(label)}</td>\s*<td[^>]*>(.*?)</td>", page, re.S)
    return m.group(1) if m else None


def _table_rows(table_html: str, label_cls: str, value_cls: str) -> list[tuple[str, list[str]]]:
    rows = []
    for row in re.findall(r"<tr.*?</tr>", table_html, re.S):
        label = re.search(_CELL.format(cls=label_cls), row, re.S)
        if label:
            rows.append((_text(label.group(1)), [_text(v) for v in re.findall(_CELL.format(cls=value_cls), row, re.S)]))
    return rows


def _next_text(page: str) -> str:
    """Text the Next.js page streams in self.__next_f pushes (anchor data lives only there)."""
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', page)
    out = []
    for c in chunks:
        try:
            out.append(json.loads(f'"{c}"'))
        except ValueError:
            continue
    return "".join(out)


def parse_anchor(page: str) -> dict[str, Any]:
    """Anchor round: its scheduled date always; shares, price and investors once published."""
    text = _next_text(page)
    anchor: dict[str, Any] = {}
    if m := re.search(r'"timetable_anchor_bid_dt":"(\d{4}-\d{2}-\d{2})', text):
        anchor["date"] = m.group(1)
    m = re.search(
        r"A total of ([\d,]+) shares at a price of Rs\.?\s*([\d,.]+) per share will be allotted to the anchor investors",
        text,
    )
    if m:
        shares, price = int(m.group(1).replace(",", "")), float(m.group(2).replace(",", ""))
        names = []
        for href, title in re.findall(r'href="(/report/ipos-by-anchor-investor/[^"]+)"\s*title="([^"]+)"', text):
            name = html_lib.unescape(title).removesuffix(" Performance").strip()
            if name and name not in names:
                names.append(name)
        anchor.update(
            published=True,
            shares=shares,
            price=price,
            amount_cr=round(shares * price / 1e7, 2),
            investors=len(names),
            top_investors=names[:3],
            names=names,
        )
    return anchor


def anchor_file_url(page: str) -> str | None:
    """The exchange's own anchor list, linked from an IPO page once it is out."""
    m = re.search(
        r"https://nsearchives\.nseindia\.com/content/ipo/ANCHOR_[A-Za-z0-9&_-]+\.zip"
        r"|https://www\.bseindia\.com/downloads/[A-Za-z0-9/_-]*/[A-Za-z0-9_-]*anchor[A-Za-z0-9_$-]*\.(?:pdf|zip)",
        page,
        re.I,
    )
    return m.group(0) if m else None


def parse_ipo_detail(page: str) -> dict[str, Any]:
    profile: dict[str, Any] = {}
    if logo := _logo(page):
        profile["logo_url"] = logo
    if anchor := parse_anchor(page):
        profile["anchor"] = anchor
    # Anchor investors may trade half their shares after the first date, the rest after the second.
    lockin = re.findall(r'timetable_anchor_lockin_end_dt_([12])\\?"\s*:\s*\\?"(\d{4}-\d{2}-\d{2})', page)
    if lockin:
        profile["anchor_lockin"] = {("half" if k == "1" else "rest"): d for k, d in lockin}

    about = re.search(r'id="about-company".*?</div></div></div>', page, re.S)
    if about:
        block = about.group(0)
        if m := re.search(r'Sector - <span class="ipo-acc-chip-val">(.*?)</span>', block, re.S):
            profile["sector"] = _text(m.group(1))
        if m := re.search(r'Incorporated</span><span class="ipo-acc-chip-val">(.*?)</span>', block, re.S):
            profile["incorporated"] = _text(m.group(1))
        prose = re.search(r'<div class="ipo-acc-prose">(.*?)(?:<strong>|</div>)', block, re.S)
        if prose:
            paragraphs = [_text(p) for p in re.findall(r"<p>(.*?)</p>", prose.group(1), re.S)]
            profile["about"] = " ".join(p for p in paragraphs if p)
        strengths = re.search(r"Strengths</strong>\s*<ul>(.*?)</ul>", block, re.S)
        if strengths:
            profile["strengths"] = [_text(li) for li in re.findall(r"<li>(.*?)</li>", strengths.group(1), re.S)]

    fin = re.search(r'<table class="table fin-table-new">(.*?)</table>', page, re.S)
    if fin:
        periods = [_text(h) for h in re.findall(r'<th class="fin-th-val">(.*?)</th>', fin.group(1), re.S)][1:]
        rows = [
            {"label": label, "values": [_num(v) for v in values]}
            for label, values in _table_rows(fin.group(1), "fin-td-label", "fin-td-val")
        ]
        if periods and rows:
            profile["financials"] = {"unit": "₹ Cr", "periods": periods, "rows": rows}

    kpis: dict[str, float] = {}
    for table in re.findall(r'<table class="kpi-table">(.*?)</table>', page, re.S):
        for label, values in _table_rows(table, "kpi-td-label", "kpi-td-val"):
            if not values:
                continue
            if label == "Promoter Holding":
                profile["promoter_holding_pre"] = _num(values[0])
                if len(values) > 1:
                    profile["promoter_holding_post"] = _num(values[1])
            elif label == "Market Cap":
                profile["market_cap_cr"] = _num(values[0])
            elif label == "P/E (x)":
                profile["pe_pre"] = _num(values[0])
                if len(values) > 1:
                    profile["pe_post"] = _num(values[1])
            elif (v := _num(values[0])) is not None:
                kpis[label] = v  # latest period only
    if kpis:
        profile["kpis"] = kpis

    for key, label in (("issue_size_cr", "Issue Size"), ("fresh_issue_cr", "Fresh Issue"), ("ofs_cr", "Offer for Sale")):
        m = re.search(rf"<td>\s*{label}</td>\s*<td[^>]*>(.*?)</td>", page, re.S)
        if m and (v := _num(_text(m.group(1)))) is not None:
            profile[key] = v
    if cell := _info_cell(page, "IPO Listing At"):
        profile["listing_at"] = _text(cell)
    if cell := _info_cell(page, "Lead Managers"):
        names = [_text(d) for d in re.findall(r"<div[^>]*>(.*?)<button", cell, re.S)]
        profile["lead_managers"] = [n for n in names if n] or [_text(cell)]
    if cell := _info_cell(page, "Registrar"):
        names = [_text(d) for d in re.findall(r"<div[^>]*>(.*?)<button", cell, re.S)]
        profile["registrar_name"] = (names or [_text(cell)])[0]
    data = _next_text(page)
    if m := re.search(r'"registrarInfo":\[\{[^\]]*?"registrar_name":"([^"]+)"', data):
        profile["registrar_name"] = html_lib.unescape(m.group(1)).strip()
    if m := re.search(r'"face_value":"?(\d+(?:\.\d+)?)', data):
        profile["face_value"] = _num(m.group(1))
    if m := re.search(r'"issue_price_lower":"?(\d+(?:\.\d+)?)', data):
        profile["price_low"] = _num(m.group(1))
    return profile
