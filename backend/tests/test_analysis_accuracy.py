"""What made InCred's analysis thin and wrong in December 2026, so it cannot come back (no network)."""

import gzip
import unittest
from unittest import mock

from collectors import prospectus_reader
from collectors.ai_guardrails import millions_to_crore, problems
from collectors.ai_writer import write_ai_summaries
from collectors.ipo_checks import analyst_checks
from collectors.prospectus_reader import MAX_READ_FAILS, excerpt_from_pages, read_rhp_tables


def answer(text="Fine.", model="gemini-3.8-flash"):
    block = {"bottom_line": text, "summary": text, "business": text, "strengths": ["a", "b", "c"],
             "risks": ["a", "b", "c"], "beginner_note": "", "study": {}}
    return {"en": dict(block), "hi": dict(block), "gu": dict(block), "_model": model}


def ipo(**kw):
    return {"id": "x", "name": "X", "status": "open", "data_origin": "live", "issue_size_cr": 1494.05,
            "profile": {"about": "Gives loans."}, "prospectus": {"pdf": "https://x.test/a.pdf", "facts": {}}, **kw}


class OldPriceTest(unittest.TestCase):
    def test_a_price_on_a_few_good_months_is_removed_until_the_text_is_rewritten(self):
        old = {k: v for k, v in answer().items() if k != "_model"}
        old["en"] = {**old["en"], "bottom_line": "Strong returns and a P/E of 26.04x, below rivals (p. 9). The worry is debt of ₹26.04 Cr.",
                     "strengths": ["The P/E of 26.04x is a discount to rivals.", "Income grew 26.04%.",
                                   "P/E is 79.62x on FY26 profit and 26.04x on the latest months."]}
        x = ipo(profile={"about": "Makes cables.", "pe_post": 79.62, "pe_annualised": 26.04})
        write_ai_summaries([x], {"x": {"ai": {**old, "model": "m", "facts_hash": "old"}}}, "2026-12-25T06:00:00Z")
        self.assertEqual(x["ai"]["en"]["bottom_line"], "The worry is debt of ₹26.04 Cr.")
        self.assertEqual(x["ai"]["en"]["strengths"],
                         ["Income grew 26.04%.", "P/E is 79.62x on FY26 profit and 26.04x on the latest months."])


class ReaderTest(unittest.TestCase):
    def test_business_chapter_is_the_titled_one_not_a_risk_page_that_names_it(self):
        pages = ["Cover", "23\nSECTION II - RISK FACTORS\nRisks", "63\nsee Our Business on page 267. Adverse events", "filler",
                 "267\nOUR BUSINESS\nPersonal, student and business loans"]
        ex = excerpt_from_pages(pages, "rhp")
        self.assertIn("[page 5]\nOUR BUSINESS\nPersonal, student", ex.replace("267\n", ""))

    def test_every_numbered_risk_is_seen_however_long_the_chapter(self):
        late = "42. We depend on our top 10 channel partners, who brought 38.25% of our loans.\nLosing them may hurt us."
        pages = ["Cover", "SECTION II - RISK FACTORS\nRisks"] + ["1. " + "long text " * 400] * 12 + [late + "\n\nBody text. " * 50,
                 "SECTION III - INTRODUCTION\n1. This numbered line is not a risk at all, it is the next section"]
        ex = excerpt_from_pages(pages, "rhp")
        self.assertIn("[page 15]\n42. We depend on our top 10 channel partners, who brought 38.25%", ex)
        self.assertNotIn("[page 16]", ex)

    def test_compressed_document_is_opened(self):
        prospectus_reader._PAGES.clear()
        with mock.patch.object(prospectus_reader, "pdf_pages", side_effect=lambda d: [d.decode()]):
            pages = prospectus_reader.load_pages("https://x.test/z.pdf", lambda u: gzip.compress(b"%PDF-1.7"))
        self.assertEqual(pages, ["%PDF-1.7"])

    def test_failed_download_is_tried_again_but_not_for_ever(self):
        one, asked = ipo(), []
        one["prospectus"] = {"pdf": "https://x.test/never.pdf"}
        for _ in range(MAX_READ_FAILS + 2):
            prospectus_reader._PAGES.clear()
            read_rhp_tables([one], lambda u: asked.append(u), deadline=float("inf"))
        self.assertEqual(len(asked), MAX_READ_FAILS)
        self.assertNotIn("facts", one["prospectus"])


class WordingTest(unittest.TestCase):
    def checks(self, **profile):
        return {c["id"]: c for c in analyst_checks({"profile": profile})}

    def test_lender_debt_is_not_a_warning_but_a_factory_is(self):
        kpis = {"Debt / Equity": 2.48}
        self.assertEqual(self.checks(about="Its lending operations focus on students", kpis=kpis)["debt"]["tone"], "info")
        self.assertEqual(self.checks(about="Makes pipes and repaid excellent loans", kpis=kpis)["debt"]["tone"], "watch")

    def test_small_promoter_fall_is_normal_and_a_large_cut_is_not(self):
        small = self.checks(promoter_holding_pre=20.88, promoter_holding_post=19.38)["promoter"]
        self.assertEqual(small["tone"], "info")
        self.assertIn("normal", small["text"])
        self.assertEqual(self.checks(promoter_holding_pre=70.0, promoter_holding_post=40.0)["promoter"]["tone"], "watch")

    def test_crore_called_million_is_refused_and_real_millions_become_crore(self):
        facts = {"issue_size_cr": 1494.05, "prospectus_excerpt": "[page 154]\nup to ₹ 7,500.00 million"}
        self.assertIn("million", " ".join(problems(answer("Issue of ₹1,494 million."), facts)))
        self.assertEqual(problems(answer("Fresh issue of ₹7,500 million."), facts), [])
        self.assertEqual(millions_to_crore({"a": ["₹7,500.00 million (p. 154)", "₹25 million", "12 million users", "₹7,500 मिलियन", "₹(2,483.60) million"]}),
                         {"a": ["₹750 Cr (p. 154)", "₹2.5 Cr", "12 million users", "₹750 Cr", "-₹248 Cr"]})

    def test_chinese_inside_gujarati_is_refused(self):
        out = answer()
        out["gu"]["strengths"] = ["₹750 的新发行"]
        self.assertIn("another language", " ".join(problems(out, {"x": 750})))


class DraftTest(unittest.TestCase):
    def run_once(self, prev, ts, model, excerpt="[page 1]\ntext"):
        one, calls = ipo(), []
        write_ai_summaries([one], {"x": {"ai": prev}} if prev else {}, ts,
                           caller=lambda f: (calls.append(f), answer(model=model))[1], excerpt_loader=lambda i: excerpt)
        return one["ai"], len(calls)

    def test_backup_model_is_a_draft_rewritten_later_by_the_main_one(self):
        first, _ = self.run_once(None, "2026-12-11T08:00:00Z", "openai/gpt-oss-120b")
        self.assertTrue(first["draft"])
        self.assertEqual(self.run_once(first, "2026-12-11T10:00:00Z", "gemini-3.8-flash")[1], 0)  # too soon
        final, calls = self.run_once(first, "2026-12-11T14:00:00Z", "gemini-3.8-flash")
        self.assertEqual((calls, final["model"], "draft" in final), (1, "gemini-3.8-flash", False))
        self.assertEqual(self.run_once(final, "2026-12-12T14:00:00Z", "gemini-3.8-flash")[1], 0)  # settled

    def test_answer_without_the_document_never_replaces_one_with_it_and_is_asked_once_a_day(self):
        ai, _ = self.run_once(None, "2026-12-01T00:00:00Z", "openai/gpt-oss-120b")
        total = 0
        for day in range(2, 12):
            ai, calls = self.run_once(ai, f"2026-12-{day:02d}T00:00:00Z", "gemini-3.5-flash-lite", excerpt="")
            total += calls
            self.assertTrue(ai["read_document"])
        self.assertEqual(total, 10)  # one a day, also after DRAFT_TRIES


if __name__ == "__main__":
    unittest.main()
