"""Analyst checklist computed from published numbers: no AI, so it is always there and never invents.

The checks follow what research analysts read first in an RHP: where the money goes (fresh issue vs
offer for sale), whether revenue and profit grow steadily (and a profit jump just before the IPO),
borrowing, return on equity, margins, the price paid (P/E, against the rivals the RHP names), how much
the promoters keep and what they paid, what the fresh money is for, who the anchor investors are, and
the extra risks of an SME issue. Each check is a fact with its numbers, tagged 'strong', 'watch' or 'info'. Nothing here says
buy, sell, apply or avoid.
"""

from __future__ import annotations

import re
from typing import Any


def _rows(profile: dict[str, Any]) -> tuple[list[str], dict[str, list[float | None]]]:
    fin = profile.get("financials") or {}
    periods = [str(p) for p in fin.get("periods") or []]
    rows = {}
    for r in fin.get("rows") or []:
        label = str(r.get("label", "")).strip().lower()
        rows[label] = [v if isinstance(v, (int, float)) else None for v in r.get("values") or []]
    return periods, rows


def _fy(period: str) -> str:
    """'31 Mar 2026' -> 'FY26'."""
    return "FY" + period[-2:]


def _annual(periods: list[str], values: list[float | None]) -> list[tuple[str, float]]:
    """Full financial years only (31 Mar), oldest first: a quarter would distort growth."""
    out = [(_fy(p), v) for p, v in zip(periods, values) if p.startswith("31 Mar") and v is not None]
    return list(reversed(out))


def _find(rows: dict[str, list[float | None]], *names: str) -> list[float | None]:
    for n in names:
        if n in rows:
            return rows[n]
    return []


def is_lender(profile: dict[str, Any]) -> bool:
    """Banks, NBFCs and microfinance: borrowing is their raw material, so debt is judged differently."""
    text = f"{profile.get('sector', '')} {profile.get('about', '')}".lower()
    return bool(re.search(r"\bnbfc\b|non-banking financ|microfinance|\blending\b|housing finance|small finance bank", text))


# Fund houses and insurers as they appear in anchor lists ("SBI CONSUMPTION OPPORTUNITIES FUND").
_FUND_HOUSES = re.compile(
    r"^(360 one|aditya birla|axis|bajaj finserv|bandhan|bank of india|baroda bnp|canara robeco|dsp|edelweiss|franklin|groww|"
    r"hdfc|helios|hsbc|icici pru\w*|invesco|iti|jm financial|kotak|lic mf|mahindra manulife|mirae|motilal oswal|navi|"
    r"nippon|old bridge|pgim|ppfas|parag parikh|quant|quantum|samco|sbi|shriram|sundaram|tata|taurus|trust ?mf|union|uti|"
    r"whiteoak|zerodha)\b", re.I)
_INSURER = re.compile(r"\binsurance\b", re.I)


def anchor_mix(names: list[str]) -> tuple[int, int]:
    """(Indian mutual fund houses, insurers) among anchor investors. Houses, not schemes: one house often has five."""
    insurers = {n.lower().split("-")[0].strip() for n in names if _INSURER.search(n)}
    houses = {m.group(1).lower() for n in names if not _INSURER.search(n) and (m := _FUND_HOUSES.match(n.strip()))}
    return len(houses), len(insurers)


def _pct(x: float) -> str:
    return f"{x:.0f}%"


def analyst_checks(ipo: dict[str, Any]) -> list[dict[str, str]]:
    profile = ipo.get("profile") or {}
    kpis = profile.get("kpis") or {}
    checks: list[dict[str, str]] = []

    def add(cid: str, tone: str, text: str) -> None:
        checks.append({"id": cid, "tone": tone, "text": text})

    # 1. Where the money goes
    issue = ipo.get("issue_size_cr") or profile.get("issue_size_cr")
    ofs = ipo.get("ofs_cr") or profile.get("ofs_cr") or 0
    fresh = profile.get("fresh_issue_cr") or 0
    if issue and (ofs or fresh):
        ofs_share = 100 * ofs / issue
        if ofs_share >= 75:
            add("ofs", "watch", f"{_pct(ofs_share)} of the ₹{issue:,.0f} Cr issue is an offer for sale: "
                "that money goes to existing shareholders, not into the company.")
        elif ofs_share <= 25:
            add("ofs", "strong", f"{_pct(100 - ofs_share)} of the ₹{issue:,.0f} Cr issue is fresh money "
                "that goes into the company.")
        else:
            add("ofs", "info", f"Issue of ₹{issue:,.0f} Cr: ₹{fresh:,.0f} Cr fresh money for the company, "
                f"₹{ofs:,.0f} Cr offer for sale to existing shareholders.")

    periods, rows = _rows(profile)
    revenue = _annual(periods, _find(rows, "total income", "revenue", "total revenue"))
    pat = _annual(periods, _find(rows, "profit after tax", "pat", "net profit"))
    debt = _annual(periods, _find(rows, "total borrowing", "borrowing", "total debt"))
    worth = _annual(periods, _find(rows, "net worth"))

    # 2. Revenue growth
    if len(revenue) >= 2 and revenue[0][1] > 0:
        (y0, r0), (y1, r1) = revenue[0], revenue[-1]
        years = len(revenue) - 1
        cagr = 100 * ((r1 / r0) ** (1 / years) - 1)
        span = f"{y0} to {y1}"
        if cagr >= 15:
            add("revenue", "strong", f"Income grew about {_pct(cagr)} a year ({span}: ₹{r0:,.0f} Cr to ₹{r1:,.0f} Cr).")
        elif cagr < 0:
            add("revenue", "watch", f"Income fell ({span}: ₹{r0:,.0f} Cr to ₹{r1:,.0f} Cr).")
        else:
            add("revenue", "info", f"Income grew about {_pct(cagr)} a year ({span}: ₹{r0:,.0f} Cr to ₹{r1:,.0f} Cr).")

    # 3. Profit: losses, and a sudden jump right before the IPO
    if pat:
        losses = [y for y, v in pat if v < 0]
        if losses:
            add("loss", "watch", f"Loss-making in {', '.join(losses)}.")
        if len(pat) >= 2:
            (yp, prev), (yl, last) = pat[-2], pat[-1]
            if prev > 0 and last >= 3 * prev:
                add("profit_jump", "watch", f"Profit jumped {last / prev:.1f} times in the year before the IPO "
                    f"({yp} ₹{prev:,.1f} Cr to {yl} ₹{last:,.1f} Cr): check whether it can last.")
            elif prev > 0 and last > prev and not losses:
                add("profit", "strong", f"Profit rose from ₹{prev:,.1f} Cr ({yp}) to ₹{last:,.1f} Cr ({yl}).")
            elif prev > 0 and last < prev:
                add("profit", "watch", f"Profit fell from ₹{prev:,.1f} Cr ({yp}) to ₹{last:,.1f} Cr ({yl}).")
            elif prev <= 0 < last:
                add("profit", "info", f"Turned profitable in {yl} (₹{last:,.1f} Cr) after a loss in {yp}.")

    # 4. Borrowing. Ratios come from the last full year: the source's KPIs can be for a quarter.
    last_worth = worth[-1][1] if worth and worth[-1][1] > 0 else None
    de = debt[-1][1] / last_worth if debt and last_worth else kpis.get("Debt / Equity")
    if isinstance(de, (int, float)):
        if is_lender(profile):
            add("debt", "info", f"Debt is {de:.2f} times the owners' money. That is how a lender works (it borrows "
                "to lend), so bad loans, cost of funds and capital adequacy tell you more.")
        elif de > 1:
            add("debt", "watch", f"High borrowing: debt is {de:.2f} times the owners' money (debt/equity).")
        elif de <= 0.3:
            add("debt", "strong", f"Low borrowing: debt/equity {de:.2f}.")
        else:
            add("debt", "info", f"Debt/equity {de:.2f}.")

    # 5. Returns and margin
    if pat and last_worth and pat[-1][0] == worth[-1][0]:
        roe, year = 100 * pat[-1][1] / last_worth, pat[-1][0]
        if roe > 60:
            add("roe", "watch", f"Return on equity {roe:.0f}% in {year} is unusually high: often a sign of a "
                "very small equity base. Read the balance sheet.")
        elif roe >= 15:
            add("roe", "strong", f"Return on equity {roe:.1f}% in {year}: earns well on shareholders' money.")
        elif 0 <= roe < 8:
            add("roe", "watch", f"Return on equity only {roe:.1f}% in {year}.")
    if pat and revenue and pat[-1][0] == revenue[-1][0] and revenue[-1][1] > 0:
        margin, year = 100 * pat[-1][1] / revenue[-1][1], pat[-1][0]
        if 0 <= margin < 3:
            add("margin", "watch", f"Thin profit margin: {margin:.1f}% of income was left as profit in {year}.")

    rhp = (ipo.get("prospectus") or {}).get("facts") or {}
    ocf = _annual(periods, _find(rows, "operating cash flow", "cash from operating", "cash flow from operating", "net cash from operating"))
    ocf_page: int | None = None
    if not ocf and isinstance(rhp.get("cash_flow"), dict):
        cf = rhp["cash_flow"]
        cf_page = cf.get("page")
        series = cf.get("series") if isinstance(cf.get("series"), dict) else {}
        if series:
            ocf = sorted(
                ((str(y), float(v)) for y, v in series.items() if isinstance(v, (int, float))),
                key=lambda kv: kv[0],
            )
            ocf_page = int(cf_page) if isinstance(cf_page, int) else None
        elif cf.get("year") and isinstance(cf.get("ocf_cr"), (int, float)):
            ocf = [(str(cf["year"]), float(cf["ocf_cr"]))]
            ocf_page = int(cf_page) if isinstance(cf_page, int) else None

    if ocf and pat:
        pat_by_year = dict(pat)
        rev_by_year = dict(revenue)
        matched = [(y, v, pat_by_year[y]) for y, v in ocf if y in pat_by_year]
        if matched:
            year, ocf_val, pat_val = matched[-1]
            rev_val = rev_by_year.get(year)
            unit_outlier = ocf_page is not None and rev_val is not None and rev_val > 0 and abs(ocf_val) > 5.0 * rev_val
            cite = f", p. {ocf_page}" if ocf_page else ""
            if not unit_outlier:
                if pat_val > 0 and ocf_val < 0:
                    add("cash_flow", "watch", f"Reported ₹{pat_val:,.1f} Cr profit in {year}, but operating cash flow was negative (₹{ocf_val:,.1f} Cr{cite}).")
                elif pat_val > 0 and ocf_val >= pat_val:
                    add("cash_flow", "strong", f"Cash-backed profit in {year}: operating cash flow (₹{ocf_val:,.1f} Cr{cite}) covered net profit (₹{pat_val:,.1f} Cr).")
                elif pat_val > 0:
                    add("cash_flow", "info", f"Operating cash flow in {year} was ₹{ocf_val:,.1f} Cr{cite} against net profit of ₹{pat_val:,.1f} Cr.")

    # 6. Price, against the listed rivals the company itself names in its RHP
    peers = rhp.get("peer_pe")
    pe_pre, pe_post = profile.get("pe_pre"), profile.get("pe_post")
    if isinstance(pe_post, (int, float)) and pe_post > 0:
        priced = f"Priced at {pe_post:.1f} times earnings after the issue (P/E)" + (
            f", {pe_pre:.1f} before it" if isinstance(pe_pre, (int, float)) else "")
        if peers:
            rivals = (f"listed rivals named in the RHP trade at {peers['average']:.1f} on average "
                      f"({peers['low']:.1f} to {peers['high']:.1f}, p. {peers['page']})")
            if pe_post > peers["high"]:
                add("pe", "watch", f"{priced}: above every listed rival named in the RHP ({rivals}).")
            else:
                add("pe", "info", f"{priced}; {rivals}.")
        else:
            add("pe", "watch" if pe_post >= 50 else "info",
                f"{priced}. Compare with listed companies in the same business.")
    elif peers:
        add("pe", "info", f"Listed rivals named in the RHP trade at {peers['average']:.1f} times earnings on "
            f"average ({peers['low']:.1f} to {peers['high']:.1f}, p. {peers['page']}).")

    # 6b. Price when P/E says nothing: a loss-maker against its income, a lender against its own money.
    cap = profile.get("market_cap_cr")
    if isinstance(cap, (int, float)) and cap > 0:
        if is_lender(profile) and last_worth:
            book = last_worth + fresh
            add("value", "info", f"Valued at ₹{cap:,.0f} Cr at the top price: about {cap / book:.1f} times the owners' money "
                f"({worth[-1][0]} net worth" + (" plus the fresh issue" if fresh else "") + "), the usual yardstick for a lender.")
        elif pat and pat[-1][1] < 0 and revenue and revenue[-1][1] > 0:
            add("value", "info", f"There is no profit, so P/E does not work here. At the top price the company is valued at "
                f"₹{cap:,.0f} Cr, {cap / revenue[-1][1]:.1f} times its {revenue[-1][0]} income.")

    # 7. Promoters
    pre, post = profile.get("promoter_holding_pre"), profile.get("promoter_holding_post")
    if isinstance(post, (int, float)) and 0 < post <= 100 and (not isinstance(pre, (int, float)) or post <= pre):
        if post < 50:
            known = isinstance(pre, (int, float))
            # A fall at the IPO is normal: new shares and the offer for sale both lower it.
            add("promoter", "watch" if known and pre - post > 15 else "info",
                f"Promoters hold {post:.1f}% after the IPO" + (f" (from {pre:.1f}%)" if known else "")
                + ". Some fall is normal in an IPO, because new shares are issued or existing ones are offered"
                + (". Promoters were already below 50% before it, so other shareholders hold the majority."
                   if known and pre < 50 else "."))
        elif isinstance(pre, (int, float)):
            add("promoter", "info", f"Promoters go from {pre:.1f}% to {post:.1f}% after the IPO.")

    pledge = rhp.get("pledge")
    if pledge and pledge["pledged"]:
        part = f"{pledge['percent']:g}% of the promoters' shares" if pledge.get("percent") else "shares linked to the promoters"
        add("pledge", "watch", f"The prospectus lists {part} as pledged to a lender (p. {pledge['page']}). If that loan is not repaid, "
            "the lender can take or sell the pledged shares.")
    elif pledge:
        add("pledge", "info", f"The prospectus says promoters have not pledged their shares for loans (p. {pledge['page']}).")

    # 8. What the promoters paid, against the issue price (bonus shares lower the average)
    cost, price = rhp.get("promoter_cost"), ipo.get("price_max")
    if cost and cost.get("average", 0) > 0 and isinstance(price, (int, float)) and price > 0:
        add("promoter_cost", "info", f"Promoters paid ₹{cost['average']:,.2f} a share on average (bonus "
            f"shares included, p. {cost['page']}); the issue price is ₹{price:,.0f}, "
            f"{price / cost['average']:,.1f} times that.")

    # 9. What the fresh money is for (amounts the RHP states; parts still blank are left out)
    use = rhp.get("money_use")
    stated = (use or {}).get("stated_cr")
    if use and use.get("shares") and not (stated and fresh and stated > 1.02 * fresh):  # more than the issue: misread
        names = {"factory": "factory, machines or buildings", "working_capital": "day-to-day running (working capital)",
                 "loans": "repaying loans", "acquisition": "buying or funding other companies",
                 "lending": "more capital to lend from", "marketing": "brand and marketing",
                 "technology": "research and technology", "general": "general purposes", "other": "other stated uses"}
        parts = sorted(use["shares"].items(), key=lambda kv: -kv[1])
        text = ", ".join(f"{v}% {names.get(k, k)}" for k, v in parts)
        tone = "watch" if use["shares"].get("loans", 0) >= 50 else "info"
        head = (f"₹{stated:,.0f} Cr of the ₹{fresh:,.0f} Cr fresh money has a stated use (p. {use['page']})" if stated and fresh
                else f"Fresh money (stated amounts, p. {use['page']})")
        add("money_use", tone, f"{head}: {text}."
            + (" Repaying loans cuts interest but does not add new capacity." if tone == "watch" else ""))

    # 10. Anchor investors: who put money in the day before, judged by type and not by fame
    anchor = profile.get("anchor") or {}
    names = [n for n in anchor.get("names") or [] if isinstance(n, str)]
    if anchor.get("published") and names and anchor.get("amount_cr"):
        houses, insurers = anchor_mix(names)
        took = f"{len(names)} anchor investor{'' if len(names) == 1 else 's'} took ₹{anchor['amount_cr']:,.0f} Cr a day before opening"
        kinds = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in ((houses, "Indian mutual fund house"), (insurers, "insurer")) if n]
        add("anchor", "strong" if houses >= 5 else "info",
            f"{took}, among them {' and '.join(kinds)}." if kinds
            else f"{took}. No Indian mutual fund or insurer is named among them.")

    # 11. SME
    if str(ipo.get("category", "")).lower() == "sme":
        price, lot = ipo.get("price_max"), ipo.get("lot_size")
        min_inv = f" Minimum bid is ₹{price * lot / 1e5:.2f} lakh." if price and lot else ""
        add("sme", "watch", "SME issue: smaller company, exchange-approved (lighter checks than mainboard), "
            "and trading can be thin after listing (few buyers on some days)." + min_inv)
    return checks
