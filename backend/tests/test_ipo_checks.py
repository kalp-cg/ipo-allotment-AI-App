import unittest

from collectors.ai_writer import ai_facts, invented_numbers, pick_gemini_model, pick_groq_model
from collectors.ipo_checks import analyst_checks, full_year_pe


def _ipo(**over):
    ipo = {
        "id": "x", "name": "X Ltd", "category": "mainboard", "issue_size_cr": 1000, "price_max": 100, "lot_size": 150,
        "profile": {
            "ofs_cr": 900, "fresh_issue_cr": 100, "pe_pre": 40, "pe_post": 62,
            "promoter_holding_pre": 70, "promoter_holding_post": 45,
            "kpis": {"ROE": 1.2, "PAT Margin": 0.5},  # quarter numbers: must be ignored
            "financials": {"periods": ["30 Jun 2026", "31 Mar 2026", "31 Mar 2025", "31 Mar 2024"], "rows": [
                {"label": "Total Income", "values": [300, 1200, 1000, 800]},
                {"label": "Profit After Tax", "values": [30, 120, 30, -5]},
                {"label": "NET Worth", "values": [610, 600, 480, 450]},
                {"label": "Total Borrowing", "values": [700, 720, 500, 400]},
            ]},
        },
    }
    ipo.update(over)
    return ipo


class TestChecks(unittest.TestCase):
    def test_analyst_flags(self):
        c = {x["id"]: x for x in analyst_checks(_ipo())}
        self.assertEqual(c["ofs"]["tone"], "watch")  # 90% goes to sellers
        self.assertIn("22% a year", c["revenue"]["text"])  # 800 -> 1200 over two years
        self.assertEqual(c["loss"]["text"], "Loss-making in FY24.")
        self.assertIn("4.0 times", c["profit_jump"]["text"])
        self.assertEqual(c["debt"]["tone"], "watch")  # 720 / 600
        self.assertIn("20.0% in FY26", c["roe"]["text"])  # annual, not the quarter KPI
        self.assertEqual(c["pe"]["tone"], "watch")
        self.assertEqual(c["promoter"]["tone"], "watch")
        self.assertNotIn("margin", c)

    def test_price_is_on_a_full_year_not_on_a_strong_half(self):
        ipo = _ipo()
        p = ipo["profile"]
        p.update(market_cap_cr=2303.4, pe_post=26.04)
        p["financials"]["periods"][0] = "30 Sep 2026"
        p["financials"]["rows"][1]["values"] = [44.23, 28.93, 29.77, 26.74]
        ipo["prospectus"] = {"facts": {"peer_pe": {"high": 63.8, "low": 19.37, "average": 36.15, "page": 147}}}
        full_year_pe(p)
        full_year_pe(p)  # every run: the same result
        self.assertEqual((p["pe_post"], p["pe_annualised"]), (79.62, 26.04))
        c = {x["id"]: x for x in analyst_checks(ipo)}
        self.assertEqual(c["pe"]["tone"], "watch")
        self.assertIn("79.6 times", c["pe"]["text"])
        self.assertIn("26.0 if the latest", c["pe"]["text"])
        self.assertIn("6 months to 30 Sep 2026 made ₹44.2 Cr profit, against ₹28.9 Cr in all of FY26", c["latest"]["text"])
        ipo["prospectus"]["facts"]["peer_pe"].update(high=494.8, low=16.4, average=235.9)
        text = {x["id"]: x for x in analyst_checks(ipo)}["pe"]["text"]
        self.assertIn("16.4 to 494.8", text)
        self.assertNotIn("235.9", text)

    def test_dependence_on_few_customers(self):
        def tone(**share):
            ipo = _ipo(prospectus={"facts": {"customers": {"page": 35, **share}}})
            return next(c for c in analyst_checks(ipo) if c["id"] == "customers")
        self.assertEqual(tone(top10=57.8, top1=14.5)["text"],
                         "The 10 biggest customers brought 58% of income in FY26, the biggest one alone 14% (p. 35).")
        self.assertEqual([tone(top10=57.8)["tone"], tone(top10=71)["tone"], tone(top10=60, top1=32)["tone"]], ["info", "watch", "watch"])

    def test_cash_flow_says_how_often_and_spares_lenders(self):
        flow = {"year": "FY26", "ocf_cr": -52.5, "series": {"FY26": -52.5, "FY25": 49.2, "FY24": -16.8}, "page": 82}
        ipo = _ipo(prospectus={"facts": {"cash_flow": flow}})
        text = {c["id"]: c for c in analyst_checks(ipo)}["cash_flow"]["text"]
        self.assertIn("negative in 2 of the last 3 years", text)
        ipo["profile"]["about"] = "An NBFC that lends to small shops."
        self.assertNotIn("cash_flow", {c["id"] for c in analyst_checks(ipo)})

    def test_full_year_price_without_numbers_or_profit(self):
        p = {"pe_post": 12.0}
        full_year_pe(p)
        self.assertEqual(p, {"pe_post": 12.0})  # nothing to work it out from: the source's stays
        p = {"pe_post": 12.0, "market_cap_cr": 100, "financials": {"periods": ["30 Jun 2026", "31 Mar 2026"], "rows": [
            {"label": "Profit After Tax", "values": [2, -5]}]}}
        full_year_pe(p)
        self.assertEqual((p["pe_post"], p["pe_annualised"]), (None, 12.5))

    def test_sme_and_bad_promoter_number(self):
        ipo = _ipo(category="sme")
        ipo["profile"]["promoter_holding_post"] = 0.0
        c = {x["id"]: x for x in analyst_checks(ipo)}
        self.assertIn("₹2.10 lakh", c["sme"]["text"])
        self.assertNotIn("promoter", c)

    def test_value_of_a_loss_maker_and_of_a_lender(self):
        ipo = _ipo()
        ipo["profile"].update(market_cap_cr=6000, pe_post=None)
        ipo["profile"]["financials"]["rows"][1]["values"] = [-5, -20, -10, -5]
        c = {x["id"]: x for x in analyst_checks(ipo)}
        self.assertIn("5.0 times its FY26 income", c["value"]["text"])
        ipo["profile"].update(about="An NBFC that lends to small shops.", market_cap_cr=1400)
        self.assertIn("2.0 times the owners' money (FY26 net worth plus the fresh issue)",
                      {x["id"]: x for x in analyst_checks(ipo)}["value"]["text"])
        self.assertNotIn("value", {x["id"] for x in analyst_checks(_ipo())})

    def test_anchor_houses_are_counted_once(self):
        anchor = {"published": True, "amount_cr": 10, "names": [
            "HDFC INNOVATION FUND", "HDFC HOUSING OPPORTUNITIES FUND", "SBI SMALL CAP FUND", "SBI LIFE INSURANCE CO.LTD.",
            "AXIS MAX LIFE INSURANCE LTD.-UEGFH", "AXIS MAX LIFE INSURANCE LTD.-UAIGF", "NOVA GLOBAL OPPORTUNITIES FUND PCC"]}
        ipo = _ipo()
        ipo["profile"]["anchor"] = anchor
        text = {x["id"]: x for x in analyst_checks(ipo)}["anchor"]["text"]
        self.assertIn("2 Indian mutual fund houses and 2 insurers", text)
        anchor["names"] = ["NOVA GLOBAL OPPORTUNITIES FUND PCC"]
        self.assertIn("No Indian mutual fund or insurer", {x["id"]: x for x in analyst_checks(ipo)}["anchor"]["text"])
        self.assertNotIn("anchor", str(ai_facts(ipo)["analyst_checks"]))  # would spend AI quota on a rewrite

    def test_no_advice_words(self):
        from collectors.ai_writer import BANNED
        for x in analyst_checks(_ipo(category="sme")):
            self.assertIsNone(BANNED.search(x["text"]), x["text"])

    def test_operating_cash_flow_check(self):
        ipo = _ipo()
        ipo["profile"]["financials"]["rows"].append({"label": "Operating Cash Flow", "values": [-10, -25, 10, 5]})
        c = {x["id"]: x for x in analyst_checks(ipo)}
        self.assertEqual(c["cash_flow"]["tone"], "watch")
        self.assertIn("operating cash flow was negative", c["cash_flow"]["text"])


class TestAiGuards(unittest.TestCase):
    def test_numbers_must_come_from_facts(self):
        facts = ai_facts({**_ipo(), "profile": {**_ipo()["profile"], "about": "Makes pumps."}})
        block = {"summary": "Issue of ₹1,000 Cr, 90% offer for sale.", "business": "Makes pumps.",
                 "strengths": ["Income grew 22% a year."], "risks": ["P/E of 62."], "beginner_note": "P/E means 3 things."}
        ok = {"en": block, "hi": block, "gu": block}
        self.assertEqual(invented_numbers(ok, facts), [])
        bad = {**ok, "en": {**block, "risks": ["Listing gain of 35% expected."]}}
        self.assertEqual(invented_numbers(bad, facts), [35.0])

    def test_long_term_sections_are_checked_for_advice(self):
        from collectors.ai_writer import violations
        block = {"summary": "", "business": "", "beginner_note": "", "strengths": [], "risks": [],
                 "moat": ["Designs its own thermal chips (p. 5)."], "long_term_positives": [],
                 "long_term_concerns": ["Investors may book profits after listing."]}
        found = violations({"en": block, "hi": {}, "gu": {}})
        self.assertEqual(len(found), 1)
        self.assertIn("book profits", found[0])

    def test_ordinary_words_pass_advice_phrases_blocked(self):
        from collectors.ai_writer import BANNED
        for ok in ("ચોક્કસ ગ્રાહકો પર નિર્ભરતા", "बैंक गारंटी ₹12 Cr", "બેંક ગેરંટી ₹12 Cr"):
            self.assertIsNone(BANNED.search(ok), ok)
        for bad in ("गारंटी रिटर्न", "पक्का मुनाफा", "ચોક્કસ નફો", "ગેરંટીડ", "guaranteed"):
            self.assertIsNotNone(BANNED.search(bad), bad)

    def test_open_ipos_written_first(self):
        from collectors.ai_writer import write_ai_summaries
        def ipo(i, st, close):
            return {"id": i, "name": i, "status": st, "data_origin": "live", "dates": {"close": close},
                    "profile": {"about": "x"}}
        ipos = [ipo("up", "upcoming", "2026-12-12"), ipo("late", "open", "2026-12-09"), ipo("soon", "open", "2026-12-08")]
        seen = []
        write_ai_summaries(ipos, {}, "t", caller=lambda f: (seen.append(f["name"]), None)[1], max_calls=2)
        self.assertEqual(seen, ["soon", "late"])
        self.assertEqual([i["id"] for i in ipos], ["up", "late", "soon"])  # published order unchanged

    def test_groq_retries_without_json_mode(self):
        import urllib.error
        from unittest import mock
        from collectors import ai_writer
        sent = []
        def fake(url, body, headers, timeout=90):
            if url.endswith("/models"):
                return {"data": [{"id": "openai/gpt-oss-120b"}]}
            sent.append(dict(body))
            if "response_format" in body:
                raise urllib.error.HTTPError(url, 400, "Bad Request: json_validate_failed", None, None)
            return {"choices": [{"finish_reason": "stop", "message": {"content": 'Here: {"en": {}}'}}]}
        with mock.patch.dict("os.environ", {"GROQ_API_KEY": "k"}), mock.patch.object(ai_writer, "_post_json", fake):
            out = ai_writer.groq_caller()({"name": "x"})
        self.assertEqual(out["en"], {})
        self.assertEqual(len(sent), 2)

    def test_model_pickers(self):
        self.assertEqual(pick_gemini_model(
            ["gemini-3.5-flash", "gemini-3.8-flash", "gemini-3.8-flash-lite", "gemini-3.8-flash-image", "gemini-3-pro"]),
            "gemini-3.8-flash")
        self.assertEqual(pick_gemini_model(["gemini-4-flash-preview", "embedding-001"]), "gemini-4-flash-preview")
        self.assertEqual(pick_groq_model(["llama-guard-4", "openai/gpt-oss-120b", "whisper-large"]), "openai/gpt-oss-120b")


if __name__ == "__main__":
    unittest.main()
