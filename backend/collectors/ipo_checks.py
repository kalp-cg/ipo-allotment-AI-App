"""Analyst checklist computed from published numbers: no AI, so it is always there and never invents.

The checks follow what research analysts read first in an RHP: where the money goes (fresh issue vs
offer for sale), whether revenue and profit grow steadily (and a profit jump just before the IPO),
borrowing, return on equity, margins, the price paid (P/E, against the rivals the RHP names), how much
the promoters keep and what they paid, what the fresh money is for, who the anchor investors are, and
the extra risks of an SME issue. Each check is a fact with its numbers, tagged 'strong', 'watch' or 'info'. Nothing here says
buy, sell, apply or avoid.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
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


def _latest_months(profile: dict[str, Any]) -> tuple[int, str, float, str, float] | None:
    """Profit of the part-year after the last full one: (months, period, profit, 'FY26', FY26 profit)."""
    periods, rows = _rows(profile)
    values = _find(rows, "profit after tax")
    full = _annual(periods, values)
    if not full or not periods or values[0] is None or periods[0].startswith("31 Mar"):
        return None
    try:
        end = datetime.strptime(periods[0], "%d %b %Y")
    except ValueError:
        return None
    months = (end.year - 2000 - int(full[-1][0][2:])) * 12 + end.month - 3
    return (months, periods[0], values[0], *full[-1]) if 0 < months < 12 else None


def full_year_pe(profile: dict[str, Any]) -> None:
    """P/E after the issue on the last full year's profit. The source multiplies the latest 3 or 6 months up to a
    year, so one strong (or seasonal) half made a share at 80 times earnings look like 26. That one is kept apart."""
    cap, periods_rows = profile.get("market_cap_cr"), _rows(profile)
    pat = _annual(periods_rows[0], _find(periods_rows[1], "profit after tax"))
    if not pat or not isinstance(cap, (int, float)) or cap <= 0:
        return
    source, full = profile.get("pe_post"), round(cap / pat[-1][1], 2) if pat[-1][1] > 0 else None
    if source == full:
        return
    latest = _latest_months(profile)
    if latest and latest[2] > 0:
        profile["pe_annualised"] = round(cap / (latest[2] * 12 / latest[0]), 2)
    profile["pe_post"] = full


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


def _rs(x: float) -> str:
    """₹7.6, and −₹7.6 rather than ₹-7.6."""
    return f"{'−' if x < 0 else ''}₹{abs(x):,.1f}"


def _pct(x: float) -> str:
    return f"{x:.0f}%"


def analyst_checks(ipo: dict[str, Any]) -> list[dict[str, str]]:
    profile = ipo.get("profile") or {}
    kpis = profile.get("kpis") or {}
    checks: list[dict[str, str]] = []

    def add(cid: str, tone: str, text: str, hi: str, gu: str) -> None:
        checks.append({"id": cid, "tone": tone, "text": text, "text_hi": hi, "text_gu": gu})

    # 1. Where the money goes
    issue = ipo.get("issue_size_cr") or profile.get("issue_size_cr")
    ofs = ipo.get("ofs_cr") or profile.get("ofs_cr") or 0
    fresh = profile.get("fresh_issue_cr") or 0
    if issue and (ofs or fresh):
        ofs_share = 100 * ofs / issue
        if ofs_share >= 75:
            add("ofs", "watch", f"{_pct(ofs_share)} of the ₹{issue:,.0f} Cr issue is an offer for sale: "
                "that money goes to existing shareholders, not into the company.",
                f"₹{issue:,.0f} Cr के इश्यू का {_pct(ofs_share)} ऑफर फॉर सेल है: यह पैसा मौजूदा शेयरधारकों को जाता है, कंपनी में नहीं।",
                f"₹{issue:,.0f} Cr ના ઇશ્યૂનો {_pct(ofs_share)} ઓફર ફોર સેલ છે: આ પૈસા હાલના શેરધારકોને જાય છે, કંપનીમાં નહીં.")
        elif ofs_share <= 25:
            add("ofs", "strong", f"{_pct(100 - ofs_share)} of the ₹{issue:,.0f} Cr issue is fresh money "
                "that goes into the company.",
                f"₹{issue:,.0f} Cr के इश्यू का {_pct(100 - ofs_share)} नया पैसा है, जो कंपनी में जाता है।",
                f"₹{issue:,.0f} Cr ના ઇશ્યૂનો {_pct(100 - ofs_share)} નવા પૈસા છે, જે કંપનીમાં જાય છે.")
        else:
            add("ofs", "info", f"Issue of ₹{issue:,.0f} Cr: ₹{fresh:,.0f} Cr fresh money for the company, "
                f"₹{ofs:,.0f} Cr offer for sale to existing shareholders.",
                f"₹{issue:,.0f} Cr का इश्यू: ₹{fresh:,.0f} Cr कंपनी के लिए नया पैसा, ₹{ofs:,.0f} Cr मौजूदा शेयरधारकों के लिए ऑफर फॉर सेल।",
                f"₹{issue:,.0f} Cr નો ઇશ્યૂ: ₹{fresh:,.0f} Cr કંપની માટે નવા પૈસા, ₹{ofs:,.0f} Cr હાલના શેરધારકો માટે ઓફર ફોર સેલ.")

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
        nums_hi = f"{y0} से {y1}: ₹{r0:,.0f} Cr से ₹{r1:,.0f} Cr"
        nums_gu = f"{y0} થી {y1}: ₹{r0:,.0f} Cr થી ₹{r1:,.0f} Cr"
        if cagr >= 15:
            add("revenue", "strong", f"Income grew about {_pct(cagr)} a year ({span}: ₹{r0:,.0f} Cr to ₹{r1:,.0f} Cr).",
                f"आय हर साल लगभग {_pct(cagr)} बढ़ी ({nums_hi})।", f"આવક દર વર્ષે આશરે {_pct(cagr)} વધી ({nums_gu}).")
        elif cagr < 0:
            add("revenue", "watch", f"Income fell ({span}: ₹{r0:,.0f} Cr to ₹{r1:,.0f} Cr).",
                f"आय घटी ({nums_hi})।", f"આવક ઘટી ({nums_gu}).")
        else:
            add("revenue", "info", f"Income grew about {_pct(cagr)} a year ({span}: ₹{r0:,.0f} Cr to ₹{r1:,.0f} Cr).",
                f"आय हर साल लगभग {_pct(cagr)} बढ़ी ({nums_hi})।", f"આવક દર વર્ષે આશરે {_pct(cagr)} વધી ({nums_gu}).")

    # 3. Profit: losses, and a sudden jump right before the IPO
    if pat:
        losses = [y for y, v in pat if v < 0]
        if losses:
            add("loss", "watch", f"Loss-making in {', '.join(losses)}.",
                f"{', '.join(losses)} में घाटा।", f"{', '.join(losses)} માં ખોટ.")
        if len(pat) >= 2:
            (yp, prev), (yl, last) = pat[-2], pat[-1]
            if prev > 0 and last >= 3 * prev:
                add("profit_jump", "watch", f"Profit jumped {last / prev:.1f} times in the year before the IPO "
                    f"({yp} {_rs(prev)} Cr to {yl} {_rs(last)} Cr): check whether it can last.",
                    f"IPO से पहले वाले साल में मुनाफा {last / prev:.1f} गुना उछला ({yp} {_rs(prev)} Cr से {yl} {_rs(last)} Cr): "
                    "जांचें कि यह टिक पाएगा या नहीं।",
                    f"IPO પહેલાંના વર્ષમાં નફો {last / prev:.1f} ગણો ઉછળ્યો ({yp} {_rs(prev)} Cr થી {yl} {_rs(last)} Cr): "
                    "તે ટકી શકશે કે નહીં તે ચકાસો.")
            elif prev > 0 and last > prev and not losses:
                add("profit", "strong", f"Profit rose from {_rs(prev)} Cr ({yp}) to {_rs(last)} Cr ({yl}).",
                    f"मुनाफा {_rs(prev)} Cr ({yp}) से बढ़कर {_rs(last)} Cr ({yl}) हुआ।",
                    f"નફો {_rs(prev)} Cr ({yp}) થી વધીને {_rs(last)} Cr ({yl}) થયો.")
            elif prev > 0 and last < prev:
                add("profit", "watch", f"Profit fell from {_rs(prev)} Cr ({yp}) to {_rs(last)} Cr ({yl}).",
                    f"मुनाफा {_rs(prev)} Cr ({yp}) से घटकर {_rs(last)} Cr ({yl}) हुआ।",
                    f"નફો {_rs(prev)} Cr ({yp}) થી ઘટીને {_rs(last)} Cr ({yl}) થયો.")
            elif prev <= 0 < last:
                add("profit", "info", f"Turned profitable in {yl} ({_rs(last)} Cr) after a loss in {yp}.",
                    f"{yp} में घाटे के बाद {yl} में मुनाफे में आई ({_rs(last)} Cr)।",
                    f"{yp} માં ખોટ પછી {yl} માં નફામાં આવી ({_rs(last)} Cr).")

    # 3b. The months since: the pace a buyer is really paying for
    if (latest := _latest_months(profile)) and latest[4] > 0:
        months, end, profit, year, before = latest
        pace = profit * 12 / months / before
        if pace >= 1.5 or pace <= 0.7:
            fast = pace > 1
            add("latest", "watch",
                f"The {months} months to {end} made {_rs(profit)} Cr profit, against {_rs(before)} Cr in all of {year}: "
                + ("a much faster pace just before the IPO. Check whether it can last." if fast else
                   "a much slower pace. Check whether the business is seasonal or slowing."),
                f"{end} तक के {months} महीनों में {_rs(profit)} Cr मुनाफा, जबकि पूरे {year} में {_rs(before)} Cr: "
                + ("IPO से ठीक पहले रफ्तार बहुत तेज़। जांचें कि यह टिक पाएगी या नहीं।" if fast else
                   "रफ्तार बहुत धीमी। जांचें कि कारोबार मौसमी है या धीमा पड़ रहा है।"),
                f"{end} સુધીના {months} મહિનામાં {_rs(profit)} Cr નફો, જ્યારે આખા {year} માં {_rs(before)} Cr: "
                + ("IPO ની બરાબર પહેલાં ઝડપ ઘણી વધારે. તે ટકી શકશે કે નહીં તે ચકાસો." if fast else
                   "ઝડપ ઘણી ઓછી. ધંધો મોસમી છે કે ધીમો પડી રહ્યો છે તે ચકાસો."))

    # 4. Borrowing. Ratios come from the last full year: the source's KPIs can be for a quarter.
    last_worth = worth[-1][1] if worth and worth[-1][1] > 0 else None
    de = debt[-1][1] / last_worth if debt and last_worth else kpis.get("Debt / Equity")
    if isinstance(de, (int, float)):
        if is_lender(profile):
            add("debt", "info", f"Debt is {de:.2f} times the owners' money. That is how a lender works (it borrows "
                "to lend), so bad loans, cost of funds and capital adequacy tell you more.",
                f"कर्ज़ मालिकों के पैसे का {de:.2f} गुना है। उधार देने वाली कंपनी ऐसे ही काम करती है (वह उधार लेकर उधार देती है), "
                "इसलिए खराब कर्ज़, फंड की लागत और पूंजी पर्याप्तता ज़्यादा बताते हैं।",
                f"દેવું માલિકોના પૈસાના {de:.2f} ગણું છે. ધિરાણ આપતી કંપની આ રીતે જ કામ કરે છે (તે ઉધાર લઈને ધિરાણ આપે છે), "
                "એટલે ખરાબ લોન, ભંડોળની કિંમત અને મૂડી પર્યાપ્તતા વધુ કહે છે.")
        elif de > 1:
            add("debt", "watch", f"High borrowing: debt is {de:.2f} times the owners' money (debt/equity).",
                f"ज़्यादा कर्ज़: कर्ज़ मालिकों के पैसे का {de:.2f} गुना है (debt/equity)।",
                f"વધુ દેવું: દેવું માલિકોના પૈસાના {de:.2f} ગણું છે (debt/equity).")
        elif de <= 0.3:
            add("debt", "strong", f"Low borrowing: debt/equity {de:.2f}.",
                f"कम कर्ज़: debt/equity {de:.2f}।", f"ઓછું દેવું: debt/equity {de:.2f}.")
        else:
            add("debt", "info", f"Debt/equity {de:.2f}.", f"Debt/equity {de:.2f}।", f"Debt/equity {de:.2f}.")

    # 5. Returns and margin
    if pat and last_worth and pat[-1][0] == worth[-1][0]:
        roe, year = 100 * pat[-1][1] / last_worth, pat[-1][0]
        if roe > 60:
            add("roe", "watch", f"Return on equity {roe:.0f}% in {year} is unusually high: often a sign of a "
                "very small equity base. Read the balance sheet.",
                f"{year} में इक्विटी पर रिटर्न {roe:.0f}% असामान्य रूप से ज़्यादा है: अक्सर यह बहुत छोटे इक्विटी आधार का संकेत होता है। "
                "बैलेंस शीट पढ़ें।",
                f"{year} માં ઇક્વિટી પર વળતર {roe:.0f}% અસામાન્ય રીતે વધુ છે: ઘણી વાર તે બહુ નાના ઇક્વિટી આધારની નિશાની હોય છે. "
                "બેલેન્સ શીટ વાંચો.")
        elif roe >= 15:
            add("roe", "strong", f"Return on equity {roe:.1f}% in {year}: earns well on shareholders' money.",
                f"{year} में इक्विटी पर रिटर्न {roe:.1f}%: शेयरधारकों के पैसे पर अच्छी कमाई।",
                f"{year} માં ઇક્વિટી પર વળતર {roe:.1f}%: શેરધારકોના પૈસા પર સારી કમાણી.")
        elif 0 <= roe < 8:
            add("roe", "watch", f"Return on equity only {roe:.1f}% in {year}.",
                f"{year} में इक्विटी पर रिटर्न सिर्फ {roe:.1f}%।", f"{year} માં ઇક્વિટી પર વળતર ફક્ત {roe:.1f}%.")
    if pat and revenue and pat[-1][0] == revenue[-1][0] and revenue[-1][1] > 0:
        margin, year = 100 * pat[-1][1] / revenue[-1][1], pat[-1][0]
        if 0 <= margin < 3:
            add("margin", "watch", f"Thin profit margin: {margin:.1f}% of income was left as profit in {year}.",
                f"कम मुनाफा मार्जिन: {year} में आय का सिर्फ {margin:.1f}% मुनाफे के रूप में बचा।",
                f"ઓછું નફાનું માર્જિન: {year} માં આવકનો ફક્ત {margin:.1f}% નફા તરીકે બચ્યો.")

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

    if ocf and pat and not is_lender(profile):  # lending more uses cash: normal for a lender
        pat_by_year = dict(pat)
        rev_by_year = dict(revenue)
        matched = [(y, v, pat_by_year[y]) for y, v in ocf if y in pat_by_year]
        if matched and matched[-1][0] == pat[-1][0]:  # an older year would look like news
            year, ocf_val, pat_val = matched[-1]
            rev_val = rev_by_year.get(year)
            unit_outlier = ocf_page is not None and rev_val is not None and rev_val > 0 and abs(ocf_val) > 5.0 * rev_val
            cite = f", p. {ocf_page}" if ocf_page else ""
            if not unit_outlier:
                if pat_val > 0 and ocf_val < 0:
                    below, of = sum(v < 0 for _, v, _ in matched), len(matched)
                    often = f" It was negative in {below} of the last {of} years." if of > 1 else ""
                    often_hi = f" पिछले {of} में से {below} साल यह नेगेटिव रहा।" if of > 1 else ""
                    often_gu = f" છેલ્લા {of} માંથી {below} વર્ષ તે નેગેટિવ રહ્યો." if of > 1 else ""
                    add("cash_flow", "watch", f"Reported {_rs(pat_val)} Cr profit in {year}, but operating cash flow was negative ({_rs(ocf_val)} Cr{cite}).{often}",
                        f"{year} में {_rs(pat_val)} Cr मुनाफा दिखाया, पर ऑपरेटिंग कैश फ्लो नेगेटिव था ({_rs(ocf_val)} Cr{cite})।{often_hi}",
                        f"{year} માં {_rs(pat_val)} Cr નફો બતાવ્યો, પણ ઓપરેટિંગ કેશ ફ્લો નેગેટિવ હતો ({_rs(ocf_val)} Cr{cite}).{often_gu}")
                elif pat_val > 0 and ocf_val >= pat_val:
                    add("cash_flow", "strong", f"Cash-backed profit in {year}: operating cash flow ({_rs(ocf_val)} Cr{cite}) covered net profit ({_rs(pat_val)} Cr).",
                        f"{year} में नकदी वाला मुनाफा: ऑपरेटिंग कैश फ्लो ({_rs(ocf_val)} Cr{cite}) ने शुद्ध मुनाफे ({_rs(pat_val)} Cr) को पूरा किया।",
                        f"{year} માં રોકડવાળો નફો: ઓપરેટિંગ કેશ ફ્લો ({_rs(ocf_val)} Cr{cite}) એ ચોખ્ખા નફા ({_rs(pat_val)} Cr) ને આવરી લીધો.")
                elif pat_val > 0:
                    add("cash_flow", "info", f"Operating cash flow in {year} was {_rs(ocf_val)} Cr{cite} against net profit of {_rs(pat_val)} Cr.",
                        f"{year} में ऑपरेटिंग कैश फ्लो {_rs(ocf_val)} Cr{cite} था, जबकि शुद्ध मुनाफा {_rs(pat_val)} Cr।",
                        f"{year} માં ઓપરેટિંગ કેશ ફ્લો {_rs(ocf_val)} Cr{cite} હતો, જ્યારે ચોખ્ખો નફો {_rs(pat_val)} Cr.")

    # 5b. Dependence on a few customers
    if (buyers := rhp.get("customers")) and revenue:
        year, ten, one, page = revenue[-1][0], buyers["top10"], buyers.get("top1"), buyers["page"]
        few = ten >= 70 or (one or 0) >= 25
        add("customers", "watch" if few else "info",
            f"The 10 biggest customers brought {ten:.0f}% of income in {year}" + (f", the biggest one alone {one:.0f}%" if one else "")
            + f" (p. {page})." + (" Losing one of them would hurt." if few else ""),
            f"{year} में {ten:.0f}% आय 10 सबसे बड़े ग्राहकों से आई" + (f", अकेले सबसे बड़े से {one:.0f}%" if one else "")
            + f" (p. {page})।" + (" इनमें से एक भी गया तो असर पड़ेगा।" if few else ""),
            f"{year} માં {ten:.0f}% આવક 10 સૌથી મોટા ગ્રાહકો પાસેથી આવી" + (f", એકલા સૌથી મોટા પાસેથી {one:.0f}%" if one else "")
            + f" (p. {page})." + (" તેમાંથી એક પણ જાય તો અસર પડે." if few else ""))

    # 6. Price, against the listed rivals the company itself names in its RHP
    peers = rhp.get("peer_pe")
    pe_pre, pe_post = profile.get("pe_pre"), profile.get("pe_post")
    if isinstance(pe_post, (int, float)) and pe_post > 0:
        priced = f"Priced at {pe_post:.1f} times earnings after the issue (P/E)" + (
            f", {pe_pre:.1f} before it" if isinstance(pe_pre, (int, float)) else "")
        before = isinstance(pe_pre, (int, float))
        priced_hi = f"इश्यू के बाद कमाई का {pe_post:.1f} गुना भाव (P/E)" + (f", पहले {pe_pre:.1f}" if before else "")
        priced_gu = f"ઇશ્યૂ પછી કમાણીના {pe_post:.1f} ગણો ભાવ (P/E)" + (f", પહેલાં {pe_pre:.1f}" if before else "")
        if annualised := profile.get("pe_annualised"):
            priced += f", on the last full year's profit; {annualised:.1f} if the latest months' pace holds for a year"
            priced_hi += f", पिछले पूरे साल के मुनाफे पर; हाल के महीनों की रफ्तार पूरे साल रहे तो {annualised:.1f}"
            priced_gu += f", છેલ્લા પૂરા વર્ષના નફા પર; તાજેતરના મહિનાઓની ઝડપ આખું વર્ષ રહે તો {annualised:.1f}"
        # One rival at 495 lifts the average to 236: then the average says nothing.
        if peers and peers["high"] > 5 * peers["low"]:
            add("pe", "watch" if pe_post > peers["high"] else "info",
                f"{priced}. Listed rivals named in the RHP range too widely to compare by their average: "
                f"{peers['low']:.1f} to {peers['high']:.1f} (p. {peers['page']}).",
                f"{priced_hi}। RHP में बताई गई लिस्टेड साथी कंपनियों का दायरा इतना बड़ा है कि औसत से तुलना नहीं हो सकती: "
                f"{peers['low']:.1f} से {peers['high']:.1f} (p. {peers['page']})।",
                f"{priced_gu}. RHP માં જણાવેલી લિસ્ટેડ સાથી કંપનીઓનો ગાળો એટલો મોટો છે કે સરેરાશથી સરખામણી ન થઈ શકે: "
                f"{peers['low']:.1f} થી {peers['high']:.1f} (p. {peers['page']}).")
        elif peers:
            rivals = (f"listed rivals named in the RHP trade at {peers['average']:.1f} on average "
                      f"({peers['low']:.1f} to {peers['high']:.1f}, p. {peers['page']})")
            range_hi = f"{peers['low']:.1f} से {peers['high']:.1f}, p. {peers['page']}"
            range_gu = f"{peers['low']:.1f} થી {peers['high']:.1f}, p. {peers['page']}"
            rivals_hi = f"RHP में बताई गई लिस्टेड साथी कंपनियां औसतन {peers['average']:.1f} पर ट्रेड होती हैं ({range_hi})"
            rivals_gu = f"RHP માં જણાવેલી લિસ્ટેડ સાથી કંપનીઓ સરેરાશ {peers['average']:.1f} પર ટ્રેડ થાય છે ({range_gu})"
            if pe_post > peers["high"]:
                add("pe", "watch", f"{priced}: above every listed rival named in the RHP. {rivals[0].upper()}{rivals[1:]}.",
                    f"{priced_hi}: RHP में बताई हर लिस्टेड साथी कंपनी से ऊपर। {rivals_hi}।",
                    f"{priced_gu}: RHP માં જણાવેલી દરેક લિસ્ટેડ સાથી કંપની કરતાં ઉપર. {rivals_gu}.")
            else:
                add("pe", "info", f"{priced}; {rivals}.", f"{priced_hi}; {rivals_hi}।", f"{priced_gu}; {rivals_gu}.")
        else:
            add("pe", "watch" if pe_post >= 50 else "info",
                f"{priced}. Compare with listed companies in the same business.",
                f"{priced_hi}। इसी कारोबार की लिस्टेड कंपनियों से तुलना करें।",
                f"{priced_gu}. આ જ ધંધાની લિસ્ટેડ કંપનીઓ સાથે સરખાવો.")
    elif peers:
        add("pe", "info", f"Listed rivals named in the RHP trade at {peers['average']:.1f} times earnings on "
            f"average ({peers['low']:.1f} to {peers['high']:.1f}, p. {peers['page']}).",
            f"RHP में बताई गई लिस्टेड साथी कंपनियां औसतन कमाई के {peers['average']:.1f} गुना पर ट्रेड होती हैं "
            f"({peers['low']:.1f} से {peers['high']:.1f}, p. {peers['page']})।",
            f"RHP માં જણાવેલી લિસ્ટેડ સાથી કંપનીઓ સરેરાશ કમાણીના {peers['average']:.1f} ગણા પર ટ્રેડ થાય છે "
            f"({peers['low']:.1f} થી {peers['high']:.1f}, p. {peers['page']}).")

    # 6b. Price when P/E says nothing: a loss-maker against its income, a lender against its own money.
    cap = profile.get("market_cap_cr")
    if isinstance(cap, (int, float)) and cap > 0:
        if is_lender(profile) and last_worth:
            book = last_worth + fresh
            add("value", "info", f"Valued at ₹{cap:,.0f} Cr at the top price: about {cap / book:.1f} times the owners' money "
                f"({worth[-1][0]} net worth" + (" plus the fresh issue" if fresh else "") + "), the usual yardstick for a lender.",
                f"टॉप प्राइस पर ₹{cap:,.0f} Cr का मूल्यांकन: मालिकों के पैसे का लगभग {cap / book:.1f} गुना "
                f"({worth[-1][0]} नेट वर्थ" + (" और फ्रेश इश्यू" if fresh else "") + "), उधार देने वाली कंपनी के लिए आम पैमाना।",
                f"ટોચના ભાવે ₹{cap:,.0f} Cr નું મૂલ્યાંકન: માલિકોના પૈસાના આશરે {cap / book:.1f} ગણું "
                f"({worth[-1][0]} નેટ વર્થ" + (" વત્તા ફ્રેશ ઇશ્યૂ" if fresh else "") + "), ધિરાણ આપતી કંપની માટે સામાન્ય માપદંડ.")
        elif pat and pat[-1][1] < 0 and revenue and revenue[-1][1] > 0:
            add("value", "info", f"There is no profit, so P/E does not work here. At the top price the company is valued at "
                f"₹{cap:,.0f} Cr, {cap / revenue[-1][1]:.1f} times its {revenue[-1][0]} income.",
                f"मुनाफा नहीं है, इसलिए यहां P/E काम नहीं करता। टॉप प्राइस पर कंपनी का मूल्यांकन ₹{cap:,.0f} Cr है, "
                f"जो उसकी {revenue[-1][0]} की आय का {cap / revenue[-1][1]:.1f} गुना है।",
                f"નફો નથી, એટલે અહીં P/E કામ નથી કરતો. ટોચના ભાવે કંપનીનું મૂલ્યાંકન ₹{cap:,.0f} Cr છે, "
                f"જે તેની {revenue[-1][0]} ની આવકના {cap / revenue[-1][1]:.1f} ગણું છે.")

    # 7. Promoters
    pre, post = profile.get("promoter_holding_pre"), profile.get("promoter_holding_post")
    if isinstance(post, (int, float)) and 0 < post <= 100 and (not isinstance(pre, (int, float)) or post <= pre):
        if post < 50:
            known = isinstance(pre, (int, float))
            # A fall at the IPO is normal: new shares and the offer for sale both lower it.
            minority = known and pre < 50
            add("promoter", "watch" if known and pre - post > 15 else "info",
                f"Promoters hold {post:.1f}% after the IPO" + (f" (from {pre:.1f}%)" if known else "")
                + ". Some fall is normal in an IPO, because new shares are issued or existing ones are offered"
                + (". Promoters were already below 50% before it, so other shareholders hold the majority."
                   if known and pre < 50 else "."),
                f"IPO के बाद प्रमोटरों के पास {post:.1f}% है" + (f" ({pre:.1f}% से)" if known else "")
                + "। IPO में कुछ गिरावट आम है, क्योंकि नए शेयर जारी होते हैं या मौजूदा शेयर ऑफर किए जाते हैं"
                + ("। प्रमोटर पहले से ही 50% से नीचे थे, इसलिए बहुमत दूसरे शेयरधारकों के पास है।" if minority else "।"),
                f"IPO પછી પ્રમોટરો પાસે {post:.1f}% છે" + (f" ({pre:.1f}% માંથી)" if known else "")
                + ". IPO માં થોડો ઘટાડો સામાન્ય છે, કારણ કે નવા શેર બહાર પડે છે કે હાલના શેર ઓફર થાય છે"
                + (". પ્રમોટરો પહેલેથી 50% થી નીચે હતા, એટલે બહુમતી બીજા શેરધારકો પાસે છે." if minority else "."))
        elif isinstance(pre, (int, float)):
            add("promoter", "info", f"Promoters go from {pre:.1f}% to {post:.1f}% after the IPO.",
                f"IPO के बाद प्रमोटर {pre:.1f}% से {post:.1f}% पर आते हैं।",
                f"IPO પછી પ્રમોટર {pre:.1f}% થી {post:.1f}% પર આવે છે.")

    pledge = rhp.get("pledge")
    if pledge and pledge["pledged"]:
        part = f"{pledge['percent']:g}% of the promoters' shares" if pledge.get("percent") else "shares linked to the promoters"
        part_hi = f"प्रमोटरों के {pledge['percent']:g}% शेयर" if pledge.get("percent") else "प्रमोटरों से जुड़े शेयर"
        part_gu = f"પ્રમોટરોના {pledge['percent']:g}% શેર" if pledge.get("percent") else "પ્રમોટરો સાથે જોડાયેલા શેર"
        add("pledge", "watch", f"The prospectus lists {part} as pledged to a lender (p. {pledge['page']}). If that loan is not repaid, "
            "the lender can take or sell the pledged shares.",
            f"प्रॉस्पेक्टस में {part_hi} किसी कर्ज़दाता के पास गिरवी दर्ज हैं (p. {pledge['page']})। अगर वह कर्ज़ नहीं चुका, "
            "तो कर्ज़दाता गिरवी शेयर ले या बेच सकता है।",
            f"પ્રોસ્પેક્ટસમાં {part_gu} કોઈ ધિરાણકર્તા પાસે ગીરવે નોંધાયેલા છે (p. {pledge['page']}). જો તે લોન ન ચૂકવાય, "
            "તો ધિરાણકર્તા ગીરવે મૂકેલા શેર લઈ કે વેચી શકે છે.")
    elif pledge:
        add("pledge", "info", f"The prospectus says promoters have not pledged their shares for loans (p. {pledge['page']}).",
            f"प्रॉस्पेक्टस कहता है कि प्रमोटरों ने कर्ज़ के लिए अपने शेयर गिरवी नहीं रखे (p. {pledge['page']})।",
            f"પ્રોસ્પેક્ટસ કહે છે કે પ્રમોટરોએ લોન માટે પોતાના શેર ગીરવે મૂક્યા નથી (p. {pledge['page']}).")

    # 8. What the promoters paid, against the issue price (bonus shares lower the average)
    cost, price = rhp.get("promoter_cost"), ipo.get("price_max")
    if cost and cost.get("average", 0) > 0 and isinstance(price, (int, float)) and price > 0:
        add("promoter_cost", "info", f"Promoters paid ₹{cost['average']:,.2f} a share on average (bonus "
            f"shares included, p. {cost['page']}); the issue price is ₹{price:,.0f}, "
            f"{price / cost['average']:,.1f} times that.",
            f"प्रमोटरों ने औसतन ₹{cost['average']:,.2f} प्रति शेयर चुकाया (बोनस शेयर मिलाकर, p. {cost['page']}); "
            f"इश्यू प्राइस ₹{price:,.0f} है, यानी उसका {price / cost['average']:,.1f} गुना।",
            f"પ્રમોટરોએ સરેરાશ ₹{cost['average']:,.2f} પ્રતિ શેર ચૂકવ્યા (બોનસ શેર સાથે, p. {cost['page']}); "
            f"ઇશ્યૂ ભાવ ₹{price:,.0f} છે, એટલે તેના {price / cost['average']:,.1f} ગણા.")

    # 9. What the fresh money is for (amounts the RHP states; parts still blank are left out)
    use = rhp.get("money_use")
    stated = (use or {}).get("stated_cr")
    if use and use.get("shares") and not (stated and fresh and stated > 1.02 * fresh):  # more than the issue: misread
        names = {"factory": "factory, machines or buildings", "working_capital": "day-to-day running (working capital)",
                 "loans": "repaying loans", "acquisition": "buying or funding other companies",
                 "lending": "more capital to lend from", "marketing": "brand and marketing",
                 "technology": "research and technology", "general": "general purposes", "other": "other stated uses"}
        names_hi = {"factory": "फैक्ट्री, मशीनें या इमारतें", "working_capital": "रोज़ का कामकाज (कार्यशील पूंजी)",
                    "loans": "कर्ज़ चुकाना", "acquisition": "दूसरी कंपनियां खरीदना या उन्हें पैसा देना",
                    "lending": "उधार देने के लिए और पूंजी", "marketing": "ब्रांड और मार्केटिंग",
                    "technology": "रिसर्च और टेक्नोलॉजी", "general": "सामान्य काम", "other": "अन्य बताए गए उपयोग"}
        names_gu = {"factory": "ફેક્ટરી, મશીનો કે ઇમારતો", "working_capital": "રોજનું કામકાજ (કાર્યકારી મૂડી)",
                    "loans": "લોન ચૂકવવી", "acquisition": "બીજી કંપનીઓ ખરીદવી કે તેમને પૈસા આપવા",
                    "lending": "ધિરાણ આપવા વધુ મૂડી", "marketing": "બ્રાન્ડ અને માર્કેટિંગ",
                    "technology": "રિસર્ચ અને ટેક્નોલોજી", "general": "સામાન્ય કામ", "other": "અન્ય જણાવેલા ઉપયોગ"}
        parts = sorted(use["shares"].items(), key=lambda kv: -kv[1])
        text = ", ".join(f"{v}% {names.get(k, k)}" for k, v in parts)
        text_hi = ", ".join(f"{v}% {names_hi.get(k, k)}" for k, v in parts)
        text_gu = ", ".join(f"{v}% {names_gu.get(k, k)}" for k, v in parts)
        tone = "watch" if use["shares"].get("loans", 0) >= 50 else "info"
        head = (f"₹{stated:,.0f} Cr of the ₹{fresh:,.0f} Cr fresh money has a stated use (p. {use['page']})" if stated and fresh
                else f"Fresh money (stated amounts, p. {use['page']})")
        head_hi = (f"₹{fresh:,.0f} Cr के नए पैसे में से ₹{stated:,.0f} Cr का उपयोग बताया गया है (p. {use['page']})"
                   if stated and fresh else f"नया पैसा (बताई गई रकम, p. {use['page']})")
        head_gu = (f"₹{fresh:,.0f} Cr ના નવા પૈસામાંથી ₹{stated:,.0f} Cr નો ઉપયોગ જણાવેલો છે (p. {use['page']})"
                   if stated and fresh else f"નવા પૈસા (જણાવેલી રકમ, p. {use['page']})")
        add("money_use", tone, f"{head}: {text}."
            + (" Repaying loans cuts interest but does not add new capacity." if tone == "watch" else ""),
            f"{head_hi}: {text_hi}।" + (" कर्ज़ चुकाने से ब्याज घटता है, पर नई क्षमता नहीं बढ़ती।" if tone == "watch" else ""),
            f"{head_gu}: {text_gu}." + (" લોન ચૂકવવાથી વ્યાજ ઘટે છે, પણ નવી ક્ષમતા વધતી નથી." if tone == "watch" else ""))

    # 10. Anchor investors: who put money in the day before, judged by type and not by fame
    anchor = profile.get("anchor") or {}
    names = [n for n in anchor.get("names") or [] if isinstance(n, str)]
    if anchor.get("published") and names and anchor.get("amount_cr"):
        houses, insurers = anchor_mix(names)
        took = f"{len(names)} anchor investor{'' if len(names) == 1 else 's'} took ₹{anchor['amount_cr']:,.0f} Cr a day before opening"
        kinds = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in ((houses, "Indian mutual fund house"), (insurers, "insurer")) if n]
        took_hi = f"{len(names)} एंकर निवेशकों ने खुलने से एक दिन पहले ₹{anchor['amount_cr']:,.0f} Cr लगाए"
        took_gu = f"{len(names)} એન્કર રોકાણકારોએ ખૂલવાના એક દિવસ પહેલાં ₹{anchor['amount_cr']:,.0f} Cr રોક્યા"
        kinds_hi = [w for w in (f"{houses} भारतीय म्यूचुअल फंड हाउस" if houses else "",
                                f"{insurers} बीमा {'कंपनी' if insurers == 1 else 'कंपनियां'}" if insurers else "") if w]
        kinds_gu = [w for w in (f"{houses} ભારતીય મ્યુચ્યુઅલ ફંડ હાઉસ" if houses else "",
                                f"{insurers} વીમા {'કંપની' if insurers == 1 else 'કંપનીઓ'}" if insurers else "") if w]
        add("anchor", "strong" if houses >= 5 else "info",
            f"{took}, among them {' and '.join(kinds)}." if kinds
            else f"{took}. No Indian mutual fund or insurer is named among them.",
            f"{took_hi}, इनमें {' और '.join(kinds_hi)} शामिल हैं।" if kinds_hi
            else f"{took_hi}। इनमें कोई भारतीय म्यूचुअल फंड या बीमा कंपनी नहीं है।",
            f"{took_gu}, તેમાં {' અને '.join(kinds_gu)} છે." if kinds_gu
            else f"{took_gu}. તેમાં કોઈ ભારતીય મ્યુચ્યુઅલ ફંડ કે વીમા કંપની નથી.")

    # 11. SME
    if str(ipo.get("category", "")).lower() == "sme":
        price, lot = ipo.get("price_max"), ipo.get("lot_size")
        # At least two lots, and above ₹2 lakh (SEBI, March 2025). Same rule as minLots in the app.
        least = price * lot * max(2, math.ceil(200001 / (price * lot))) if price and lot else 0
        min_inv = f" Minimum bid is ₹{least / 1e5:.2f} lakh." if least else ""
        min_hi = f" न्यूनतम बिड ₹{least / 1e5:.2f} लाख है।" if least else ""
        min_gu = f" ઓછામાં ઓછી બિડ ₹{least / 1e5:.2f} લાખ છે." if least else ""
        add("sme", "watch", "SME issue: smaller company, exchange-approved (lighter checks than mainboard), "
            "and trading can be thin after listing (few buyers on some days)." + min_inv,
            "SME इश्यू: छोटी कंपनी, एक्सचेंज से मंज़ूर (मेनबोर्ड से हल्की जांच), और लिस्टिंग के बाद "
            "ट्रेडिंग कम हो सकती है (कुछ दिनों में खरीदार कम)।" + min_hi,
            "SME ઇશ્યૂ: નાની કંપની, એક્સચેન્જ દ્વારા મંજૂર (મેઇનબોર્ડ કરતાં હળવી ચકાસણી), અને લિસ્ટિંગ પછી "
            "ટ્રેડિંગ ઓછું હોઈ શકે (કેટલાક દિવસે ઓછા ખરીદાર)." + min_gu)
    return checks
