"""Units, thin answers and the one retry (no network)."""

import unittest

from collectors.ai_writer import ai_facts, clean_study, violations, write_ai_summaries, wrong_units


def answer(risks, text="Fine."):
    block = {"bottom_line": text, "summary": text, "business": text, "strengths": [text], "risks": risks,
             "beginner_note": text, "hidden_points": [], "moat": [], "long_term_positives": [],
             "long_term_concerns": ["One plant."]}
    return {"en": block, "hi": block, "gu": block}


def ipo(**kw):
    return {"id": "e", "name": "E", "status": "open", "issue_size_cr": 2830.79, "data_origin": "live",
            "profile": {"about": "Makes creams.", **kw}}


class AiPointsTest(unittest.TestCase):
    def test_million_written_as_crore_is_caught(self):
        facts = {"issue_size_cr": 2830.79, "prospectus_excerpt": "[page 17] tax cases of 1,136 million; loan of 500 crore"}
        self.assertEqual(wrong_units(answer([], "Tax cases of ₹1,136 Cr."), facts)[:1], ["1,136"])
        self.assertTrue(wrong_units(answer([], "₹1,136 करोड़ के मामले"), facts))
        self.assertEqual(wrong_units(answer([], "₹1,136 million; ₹2,831 Cr issue; ₹500 crore loan."), facts), [])

    def test_retry_is_told_what_was_wrong(self):
        seen = []
        replies = [answer(["a"], "Tax cases of ₹9,999 Cr."), answer(["a", "b", "c"])]
        ipos = [ipo()]
        warnings = write_ai_summaries(ipos, {}, "t", caller=lambda f: (seen.append(f), replies[len(seen) - 1])[1])
        self.assertEqual((len(seen), warnings), (2, []))
        self.assertIn("fix_these_problems_from_your_last_answer", seen[1])
        self.assertEqual(ipos[0]["ai"]["en"]["risks"], ["a", "b", "c"])

    def test_thin_but_correct_answer_survives_a_bad_retry(self):
        replies = iter([answer(["a"]), answer(["a", "b", "c"], "You should buy.")])
        ipos = [ipo()]
        self.assertEqual(write_ai_summaries(ipos, {}, "t", caller=lambda f: next(replies)), [])
        self.assertEqual(ipos[0]["ai"]["en"]["risks"], ["a"])

    def test_still_wrong_after_retry_is_never_published(self):
        ipos = [ipo()]
        warnings = write_ai_summaries(ipos, {}, "t", caller=lambda f: answer(["a"], "You should buy."))
        self.assertIn("dropped", warnings[0])
        self.assertNotIn("ai", ipos[0])

    def test_study_keeps_only_what_the_cited_page_says(self):
        facts = {"promoter_holding_pre": 80.6, "prospectus_excerpt":
                 "[page 4]\nWe held 7.5% of the market in Fiscal 2026.\n\n[page 9]\nIndustry grows 8.0%."}
        def study(**kw):
            block = {"study": kw}
            return clean_study({"en": block, "hi": dict(block), "gu": dict(block)}, facts)
        good = "The company says it held 7.5% in FY26 (p. 4)."
        self.assertEqual(study(market_share=good)["gu"]["study"], {"market_share": good})
        for wrong in ("It held 9.5% (p. 4).", "It held 7.5% (p. 9).", "It held 7.5%.", "It leads (p. 77).", ""):
            self.assertEqual(study(market_share=wrong)["en"]["study"], {}, wrong)
        self.assertTrue(study(promoters="Promoters hold 80.6%.")["en"]["study"])  # from our own facts
        self.assertEqual(clean_study({"en": {"study": "text"}}, facts)["en"]["study"], {})

    def test_one_point_with_advice_wording_is_removed_not_the_whole_answer(self):
        import copy
        one = {"bottom_line": "Fine.", "strengths": ["a", "Holders sell shares.", "c"], "risks": ["r"], "beginner_note": "OFS: holders sell.",
               "study": {"product": "They sell oil.", "promoters": "Two brothers."}}
        hi = {**copy.deepcopy(one), "strengths": ["क", "ख", "ग"]}
        out = clean_study({"en": one, "hi": hi, "gu": copy.deepcopy(one)}, {})
        self.assertEqual((out["en"]["strengths"], out["hi"]["strengths"]), (["a", "c"], ["क", "ग"]))
        self.assertEqual((out["en"]["study"], out["hi"]["beginner_note"]), ({"promoters": "Two brothers."}, ""))
        self.assertEqual(violations(out), [])
        self.assertTrue(violations(clean_study({"en": {"bottom_line": "You should buy."}}, {})))  # main text: still rejected

    def test_study_translation_cannot_add_what_english_lost(self):
        facts = {"prospectus_excerpt": "[page 4]\nShare 7.5%."}
        out = clean_study({"en": {"study": {"market_share": "9% (p. 4)"}}, "hi": {"study": {"market_share": "7.5% (p. 4)"}}}, facts)
        self.assertEqual(out["hi"]["study"], {})

    def test_unknown_promoter_holding_is_not_zero(self):
        facts = ai_facts(ipo(promoter_holding_pre=84.3, promoter_holding_post=0.0))
        self.assertEqual((facts["promoter_holding_pre"], "promoter_holding_post" in facts), (84.3, False))

    def test_one_debt_number_only(self):
        kpis = ai_facts(ipo(kpis={"Debt / Equity": 0.66, "EBITDA Margin": 9.0}))["kpis"]
        self.assertEqual(kpis, {"EBITDA Margin": 9.0})

    def test_missing_bottom_line_triggers_retry_and_drops_when_unresolved(self):
        from collectors.ai_guardrails import problems

        omitted = {
            "en": {"bottom_line": "", "summary": "s", "hidden_points": []},
            "hi": {"bottom_line": "ok", "summary": "s"},
            "gu": {"summary": "s"},
        }
        msg = " ".join(problems(omitted, {}))
        self.assertIn("en", msg)
        self.assertIn("gu", msg)
        self.assertNotIn("hi", msg)

        all_omitted = {"en": {"summary": "s"}, "hi": {"summary": "s"}, "gu": {"summary": "s"}}
        calls = 0

        def always_omits(_facts):
            nonlocal calls
            calls += 1
            return all_omitted

        ipos = [ipo()]
        warnings = write_ai_summaries(ipos, {}, "t", caller=always_omits)
        self.assertEqual(calls, 2)
        self.assertNotIn("ai", ipos[0])
        self.assertTrue(any("bottom_line" in w for w in warnings))


if __name__ == "__main__":
    unittest.main()
