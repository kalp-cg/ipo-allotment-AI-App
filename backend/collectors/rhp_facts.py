"""Hard numbers read straight from an offer document's text (no AI).

What research analysts read in every RHP:
- rivals' P/E ("Industry Peer Group P/E": highest / lowest / average), in Basis for Offer Price;
- what the promoters paid per share ("average cost of acquisition"), in the offer summary;
- what the fresh money is for ("Objects of the Issue": factory, working capital, loans...);
- operating cash flow ("Net cash flow from operating activities"), in Restated Cash Flows;
- whether promoters' shares are pledged to a lender, in Risk Factors and Capital Structure.

Each finder returns None when the table is missing or unclear: a wrong number is worse than none.
"""

from __future__ import annotations

import re
from typing import Any

_NUM = r"(\d{1,3}(?:,\d{2,3})*(?:\.\d+)?|\d+(?:\.\d+)?)"


def _f(s: str) -> float:
    return float(s.replace(",", ""))


def peer_pe(pages: list[str]) -> dict[str, Any] | None:
    """Highest / lowest / average P/E of the listed rivals the company itself chose."""
    pat = re.compile(
        rf"Highest\s+{_NUM}([^\n]*)\n\s*Lowest\s+{_NUM}([^\n]*)\n\s*(?:Industry\s+)?Average\s+{_NUM}", re.I
    )
    for n, text in enumerate(pages, 1):
        if not re.search(r"P\s*/\s*E", text):
            continue
        m = pat.search(text)
        if not m:
            continue
        hi, lo, avg = _f(m.group(1)), _f(m.group(3)), _f(m.group(5))
        if not (0 < lo <= avg <= hi < 1000):
            continue
        out: dict[str, Any] = {"high": hi, "low": lo, "average": avg, "page": n}
        for key, rest in (("high_name", m.group(2)), ("low_name", m.group(4))):
            name = re.sub(r"\s{2,}.*$|\s+\d[\d,]*\.\d+\s*$", "", rest.strip()).strip()
            if re.search(r"[A-Za-z]{3}", name):
                out[key] = name
        return out
    return None


def promoter_cost(pages: list[str]) -> dict[str, Any] | None:
    """Weighted average price the promoters paid per share (bonus shares make it look low)."""
    head = re.compile(r"(average\s+cost\s+of\s+acquisition[^\n]*promoter|promoter[^\n]*average\s+cost\s+of\s+acquisition)", re.I)
    row = re.compile(r"(\d{1,3}(?:,\d{2,3}){1,4})\s+(\d+(?:\.\d+)?|negligible|nil)(?=(?:[#*^@$]|\(\d\))*(?:\s|$))", re.I)
    # What follows the promoters' rows.
    end = re.compile(r"\n\W*(?:As\s+)?certified\b|\n\W*Notes?\b|\n\s*Investor\b|\n[^\n\d]{0,30}Selling\s+Shareholders?\b|\n\s*\d+\.\s+Weighted", re.I)
    for n, text in enumerate(pages, 1):
        # "Transacted by our Promoters, Selling Shareholders, ..." is everybody's trades of the last year.
        m = next((h for h in head.finditer(text) if not re.search(r"transacted", h.group(0), re.I)), None)
        if not m:
            continue
        here = text[m.end():]
        for block in (here, f"{here}\n{pages[n]}" if n < len(pages) else here):  # the table can go on over the page
            first = row.search(block)
            stop = end.search(block, first.end()) if first and first.start() < 1500 else None
            if stop:
                break
        if not stop or stop.start() - first.start() > 2500:
            continue  # no clear end: the next table's numbers would be counted too
        block = block[: stop.start()]
        # One table for promoters and outside investors: the rows can't be told apart, so no number.
        if re.search(r"investor|other\s+selling", m.group(0) + block[: first.start()], re.I):
            return None
        # Sellers in the same table, and no "Promoters" line above the promoters' own rows: the same problem.
        title = text[m.start():].split("\n", 1)[0]
        if re.search("selling", title, re.I) and not re.search(r"\n\W*(?:A\W+)?Promoters?\b", block[: first.start()], re.I):
            continue
        shares = cost = 0.0
        for s, c in row.findall(block):
            qty, price = _f(s), float(c) if c[0].isdigit() else 0.0
            if qty >= 1000 and price < 100_000:
                shares += qty
                cost += qty * price
        if cost:
            return {"average": round(cost / shares, 2), "page": n}
    return None


_USES = (
    ("loans", r"repay|pre-?\s*pay|borrowing|loan"),
    ("lending", r"tier.{0,3}i\b|capital base|onward lending|capital adequacy"),
    ("marketing", r"brand|marketing|advertis"),
    ("technology", r"research|r\s?&\s?d\b|technology|software|product development|cloud"),
    ("factory", r"capital expenditure|capex|machinery|plant|facility|factory|construction|civil work|equipment|renovation"),
    ("working_capital", r"working capital"),
    ("acquisition", r"acqui|invest(?:ment)? in\b.*(?:subsidiar|associate|limited)"),
    ("general", r"general corporate"),
)


def money_use(pages: list[str]) -> dict[str, Any] | None:
    """Share of the stated fresh-issue amounts by purpose, and their total in ₹ Cr when the unit is clear.

    Amounts still '[●]' are left out. A purpose we have no name for counts as 'other': leaving it out once
    made the ₹90 Cr of loans look like all of Atomberg's fresh money.
    """
    head = re.compile(r"OBJECTS\s+OF\s+THE\s+(?:ISSUE|OFFER)\s*:?\s*\n|Utili[sz]ation\s+of\s+(?:the\s+)?Net\s+Proceeds", re.I)
    amount = re.compile(r"([A-Za-z][^\d\[\]●]{6,300}?)\s+(\d{1,3}(?:,\d{2,3})+\.\d{2}|\d+\.\d{2})(?=\s)")
    for n, text in enumerate(pages, 1):
        if re.search(r"\.{8,}", text):  # table of contents
            continue
        for m in head.finditer(text):  # a page can name the section in prose before the table
            block = " ".join(text[m.end(): m.end() + 2500].split())
            start = block.find("Particulars")
            if start < 0:
                continue
            block = block[start:]
            stop = re.search(r"Net (?:Issue )?Proceeds|Total|For further details", block, re.I)
            block = block[: stop.start()] if stop else block
            # "General corporate purposes" is the last row: the next table on the page is about something else.
            if last := re.search(r"general corporate purposes?[\s\d()*#^]*?(?:\[●\]|\d[\d,]*\.\d{2}(?=\s|$)|$)", block, re.I):
                block = block[: last.end()] + " "
            parts: dict[str, float] = {}
            for label, value in amount.findall(block):
                if re.search(r"gross proceeds|fresh issue|offer for sale|expenses", label, re.I):
                    parts = {}  # how the issue adds up, not what the money is for
                    break
                use = next((u for u, words in _USES if re.search(words, label, re.I)), "other")
                parts[use] = parts.get(use, 0.0) + _f(value)
            total = sum(parts.values())
            if total > 0 and set(parts) != {"other"}:
                divisor = _unit_divisor(block[:300], text[max(0, m.start() - 300): m.end() + 600])
                return {"shares": {k: round(100 * v / total) for k, v in parts.items()}, "page": n,
                        **({"stated_cr": round(total / divisor, 2)} if divisor else {})}
    return None


_UNIT_CUES = (
    (1.0, re.compile(r"(?:₹|Rs\.?|INR|\bin)\s*(?:in\s+)?crores?\b", re.I)),
    (10.0, re.compile(r"(?:₹|Rs\.?|INR|\bin)\s*(?:in\s+)?millions?\b", re.I)),
    (100.0, re.compile(r"(?:₹|Rs\.?|INR|\bin)\s*(?:in\s+)?(?:lakhs?|lacs?)\b", re.I)),
    (10_000.0, re.compile(r"(?:₹|rs\.?|inr|amounts?)[^\n]{0,25}\bthousands?\b", re.I)),
)
_COL_TOKEN = re.compile(
    r"(?P<stub>(?:June|Jun|September|Sep|Sept|December|Dec)\s+\d{1,2},?\s*(?:20)?\d{2}"
    r"|(?:31|30|29|28)[./-](?:06|09|12)[./-](?:20)?\d{2}"
    r"|\b(?:3M|6M|9M|Three|Six|Nine)\s+(?:months?|FY\s*\d{2,4})\b)"
    r"|(?P<mar>(?:March|Mar)\s+31,?\s*(?:20)?\d{2}|31[./-]03[./-](?:20)?\d{2})"
    r"|(?P<fy>(?:FY|Fiscal(?:\s+Year)?)\s*(?:\d{4}-)?(?P<y>\d{2,4}))",
    re.I,
)
_CF_ROW = re.compile(
    r"Net\s+cash\s+(?:flows?\s+)?(?:generated\s+)?(?:from|used\s+in|/\s*\(?used\s+in\)?)"
    r"[\s\S]{0,80}?operating\s+activities(?:\s*\([A-Z]\))?",
    re.I,
)
_CF_NUM = re.compile(r"\(\s*\d[\d,]*(?:\.\d+)?\s*\)|[-−]?\d[\d,]*(?:\.\d+)?")


def _unit_divisor(header_window: str, page_head: str) -> float | None:
    for region in (header_window, page_head[:2200]):
        for divisor, pat in _UNIT_CUES:
            if pat.search(region):
                return divisor
    return None


def _parse_columns(header_window: str) -> list[tuple[str, bool]]:
    """Extracts column headers as ('FY26', True) for full years and ('STUB', False) for interim periods."""
    part = re.search(r"Particulars\b", header_window, re.I)
    region = header_window[part.start():] if part else header_window[-1400:]
    stop = re.search(r"(?:Cash\s+flows?\s+from\s+operating|Profit\s+before\s+tax)", region, re.I)
    if stop:
        region = region[: stop.start()]
    cols: list[tuple[str, bool]] = []
    for m in _COL_TOKEN.finditer(region):
        if m.group("stub"):
            cols.append(("STUB", False))
        elif m.group("mar"):
            yr = re.findall(r"\d{2,4}", m.group("mar"))[-1]
            cols.append((f"FY{yr[-2:]}", True))
        elif m.group("fy"):
            yr = m.group("y")
            cols.append((f"FY{yr[-2:]}", True))
    if not cols and re.search(r"year(?:s)?\s+ended\s+March\s+31", region, re.I):
        for yr in re.findall(r"\b(20[12]\d)\b", region):
            cols.append((f"FY{yr[-2:]}", True))
    return cols


def _signed_number(token: str) -> float:
    clean = token.strip()
    if clean.startswith("(") and clean.endswith(")"):
        return -float(clean[1:-1].replace(",", "").strip())
    return float(clean.replace("−", "-").replace(",", ""))


def operating_cash_flow(pages: list[str]) -> dict[str, Any] | None:
    """Latest annual Net Cash from Operating Activities in Rs Cr from Restated Cash Flows."""
    for n, text in enumerate(pages, 1):
        if re.search(r"\.{8,}", text):
            continue
        if not re.search(r"cash\s+flows?\s+from\s+operating\s+activities", text, re.I):
            continue
        m_row = _CF_ROW.search(text)
        if not m_row:
            continue
        header_window = text[max(0, m_row.start() - 2500): m_row.start()]
        divisor = _unit_divisor(header_window, text)
        if not divisor:
            continue
        cols = _parse_columns(header_window)
        if not any(is_fy for _, is_fy in cols):
            continue
        tail = text[m_row.end(): m_row.end() + 260].split("\n")
        num_line = tail[0].strip() or (tail[1].strip() if len(tail) > 1 else "")
        raw_vals = _CF_NUM.findall(num_line)
        if len(raw_vals) != len(cols):
            continue
        series: dict[str, float] = {}
        for (fy, is_fy), raw in zip(cols, raw_vals):
            if is_fy and fy not in series:
                series[fy] = round(_signed_number(raw) / divisor, 2)
        if len(series) < 2:  # one year alone is a merger or part-reconciliation table
            continue
        latest_fy = max(series)
        return {"year": latest_fy, "ocf_cr": series[latest_fy], "series": series, "page": n}
    return None


_OCF_LINE = re.compile(r"net\s+cash[^\n]{0,50}\n?[^\n]{0,40}operating\s+activities\s*:?\s*(?:\([A-Z]\))?\s*", re.I)
_YEAR_HEAD = re.compile(r"(?:March\s+31,?\s*|31(?:st)?\s+March,?\s*|Fiscals?\s+|FY\s*)(20\d\d)(?:-(\d\d)\b)?", re.I)


def _oldest_first(text: str) -> bool:
    """Years printed 2024, 2025, 2026 in a row: these tables are not read, as newest-first is assumed."""
    years = [int(y) for y in re.findall(r"\b20[12]\d", text)]
    return any(b == a + 1 and c == a + 2 for a, b, c in zip(years, years[1:], years[2:]))


def cash_flow_seen_twice(pages: list[str]) -> dict[str, Any] | None:
    """For layouts operating_cash_flow cannot read: a row of 3 or 4 numbers, newest first (a part-year may lead).

    Trusted only when the last full year's number is printed on another page too: a wrongly cut row, or a
    part-reconciliation, is not repeated."""
    rows: dict[tuple[str, ...], list[int]] = {}
    for n, text in enumerate(pages, 1):
        for m in _OCF_LINE.finditer(text):
            line = text[m.end(): m.end() + 260].split("\n", 1)[0]
            if not re.search(r"[A-Za-z₹%]", line) and len(row := tuple(_CF_NUM.findall(line))) in (3, 4):
                rows.setdefault(row, []).append(n)
    for row, found in sorted(rows.items(), key=lambda kv: -len(kv[1])):
        latest_raw = row[-3].strip("()-− ")
        if "." not in latest_raw or sum(latest_raw in text for text in pages) < 2:
            continue
        units = {d for n in found if (d := _unit_divisor("", pages[n - 1]))}
        for n in found:
            years = {int(m.group(1)[:2] + m.group(2)) if m.group(2) else int(m.group(1)) for m in _YEAR_HEAD.finditer(pages[n - 1])}
            if len(units) != 1 or _oldest_first(pages[n - 1]) or not years or not {max(years) - 1, max(years) - 2} <= years:
                continue
            divisor = next(iter(units))
            series = {f"FY{(max(years) - k) % 100}": round(_signed_number(v) / divisor, 2) for k, v in enumerate(row[-3:])}
            latest = f"FY{max(years) % 100}"
            return {"year": latest, "ocf_cr": series[latest], "series": series, "page": n}
    return None


_CUSTOMERS = {
    "top1": re.compile(r"\b(?:top|largest)\s+(?:(?:1|one)\s+)?customer\b", re.I),
    "top10": re.compile(r"\btop\s+(?:10|ten)\s+customers?\b", re.I),
}
# "Revenue from top customer - Government of India(1) \n1,900.81 85.53 2,465.23 96.83 ..."
_CUSTOMER_ROW = re.compile(r"(?:(?!customer|contribut|table|includ)[^\d,:.%]){0,60}(?:\(\d\))?\s*((?:[\d,]+(?:\.\d+)?\s*%?[ \t]*){3,8})(?:\n|$)", re.I)
# "our top 10 customers contributed to 45.29%, 55.53%, 56.25% and 54.06% of our Revenue from Operations"
_CUSTOMER_SAID = re.compile(r"(?:(?!customer|supplier)[^%:]){0,140}?((?:\d{1,3}(?:\.\d+)?\s?%[,\s]*(?:and\s+)?){3,4})\s*of\s+(?:our\s+)?(?:total\s+)?(?:revenue|income)", re.I)
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _year_share(numbers: list[float]) -> float | None:
    """The last full year's % of a row: 3 years, or a part-year and 3 years; % alone or after each amount."""
    if len(numbers) in (6, 8):
        numbers = numbers[1::2]
    if len(numbers) not in (3, 4) or not all(0 < x <= 100 for x in numbers):
        return None
    return numbers[-3]


def customer_share(pages: list[str]) -> dict[str, Any] | None:
    """How much of the last full year's income came from the ten biggest customers, and from the biggest one."""
    for n, text in enumerate(pages, 1):
        out: dict[str, Any] = {}
        for key, label in _CUSTOMERS.items():
            for m in label.finditer(text):
                before = text[max(0, m.start() - 120): m.start()].lower()
                other = max((x.start() for x in re.finditer(r"order\s+book|receivable|purchase", before)), default=-1)
                if other > max(before.rfind("revenue"), before.rfind("income")):
                    continue
                found = _CUSTOMER_ROW.match(text, m.end()) or _CUSTOMER_SAID.match(text, m.end())
                share = _year_share([_f(x) for x in _NUMBER.findall(found.group(1))]) if found else None
                if share is not None:
                    out[key] = share
                    break
        ten, one = out.get("top10"), out.get("top1")
        if ten and one and not (one < ten <= 10 * one or ten >= 99):  # one of the two is something else
            continue
        if ten and not _oldest_first(text):
            return {**out, "page": n}
    return None


# "Promoters' Contribution ... not pledged" covers only the locked-in 20%, so it never counts as "none".
_NOT_PLEDGED = re.compile(
    r"none of the [^.]{0,120}?(?:promoters?|promoter group)[^.]{0,80}?(?:are|is|ha(?:ve|s) been)[^.]{0,60}?pledge"
    r"|promoters?[^.]{0,40}? ha(?:ve|s) not[^.]{0,20}? pledge"
    r"|promoters?[^.]{0,80}?(?:are|is) (?:not|free)[^.]{0,60}?pledge", re.I)
_PLEDGED = re.compile(
    r"(?:held by|of|by) (?:[\w’']+ ){0,3}promoters?\b[^.]{0,160}?"
    r"(?:has|have|had|are|is|were) (?:been |currently |also )*(?:pledged|encumbered)"
    r"|promoters? ha(?:s|ve) (?:[a-z]+ ){0,3}pledged", re.I)
_PLEDGE_TOTAL = re.compile(
    rf"percentage of promoter(?:s[’']?)? shareholding.{{0,900}}?\bTotal\s+{_NUM}\s+{_NUM}\s*%?\s+{_NUM}", re.I)


def promoter_pledge(pages: list[str]) -> dict[str, Any] | None:
    """Whether any promoter shares are pledged to a lender. One pledge outweighs any "none are pledged"
    line, which may cover only some promoters. "percent" is the part of the promoters' own shares."""
    none_page = None
    found: dict[str, Any] | None = None
    for n, page in enumerate(pages, 1):
        if "pledge" not in page.lower():
            continue
        text = re.sub(r"\s+", " ", page)
        for sentence in re.split(r"(?<=[a-z)\]”\"])\.\s+(?=[A-Z0-9(“])", text):
            if "pledge" not in sentence.lower() or re.search(r"minimum|promoters?[’']? contribution", sentence, re.I):
                continue
            if _NOT_PLEDGED.search(sentence):
                none_page = none_page or n
            elif _PLEDGED.search(sentence):
                found = found or {"pledged": True, "page": n}
        if found and (m := _PLEDGE_TOTAL.search(text)) and 0 < _f(m.group(2)) <= 100:
            return {"pledged": True, "page": n, "percent": _f(m.group(2))}
    return found or ({"pledged": False, "page": none_page} if none_page else None)


def rhp_facts(pages: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, finder in (
        ("peer_pe", peer_pe),
        ("promoter_cost", promoter_cost),
        ("money_use", money_use),
        ("cash_flow", lambda p: operating_cash_flow(p) or cash_flow_seen_twice(p)),
        ("customers", customer_share),
        ("pledge", promoter_pledge),
    ):
        try:
            if found := finder(pages):
                out[key] = found
        except Exception:  # an odd document must not stop the run
            continue
    return out
