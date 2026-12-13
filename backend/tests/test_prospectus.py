import unittest

from collectors.ai_writer import write_ai_summaries
from collectors import prospectus_reader
from collectors.prospectus_reader import (
    MAX_READ_FAILS,
    SEBI_RHP_LIST,
    attach_prospectus_links,
    excerpt_from_pages,
    pdf_from_sebi_page,
    read_rhp_tables,
    rhp_link,
    sebi_rhp_pages,
)

IPO_PAGE = r'..."prospectus_drhp\":\"https://x.test/drhp.pdf\",\"prospectus_rhp\":\"https://www.sebi.gov.in/filings/public-issues/nov-2026/enc-rhp_1.html\",...'
SEBI_PAGE = (
    '<a href="../../../web/?file=https://www.sebi.gov.in/sebi_data/attachdocs/nov-2026/179.pdf">'
    '<a href="https://www.sebi.gov.in/sebi_data/commondocs/nov-2026/Encube%20Ethicals%20Limited-Abridged%20Prospec_p.pdf">'
)


class TestLinks(unittest.TestCase):
    def test_rhp_link_and_sebi_pdf(self):
        self.assertEqual(rhp_link(IPO_PAGE), "https://www.sebi.gov.in/filings/public-issues/nov-2026/enc-rhp_1.html")
        pdf, kind = pdf_from_sebi_page(SEBI_PAGE)
        self.assertEqual((pdf, kind), ("https://www.sebi.gov.in/sebi_data/attachdocs/nov-2026/179.pdf", "rhp"))
        pdf, kind = pdf_from_sebi_page(SEBI_PAGE.split('179.pdf">')[1])  # no full RHP there
        self.assertEqual(kind, "abridged")
        self.assertIn("Abridged", pdf)

    def test_attach_once_a_day_and_keep(self):
        pages = {"https://ig.test/enc": IPO_PAGE, "https://www.sebi.gov.in/filings/public-issues/nov-2026/enc-rhp_1.html": SEBI_PAGE}
        seen = []
        fetch = lambda u: (seen.append(u), pages.get(u))[1]  # noqa: E731
        ipo = {"id": "enc", "status": "open", "profile": {"source_url": "https://ig.test/enc"}}
        attach_prospectus_links([ipo], {}, fetch, "2026-12-06")
        self.assertEqual(ipo["prospectus"]["kind"], "rhp")
        again = {"id": "enc", "status": "open", "profile": {"source_url": "https://ig.test/enc"}}
        attach_prospectus_links([again], {"enc": ipo}, fetch, "2026-12-07")
        self.assertEqual(len(seen), 3)  # SEBI's list, the IPO page, the filing; then reused
        self.assertEqual(again["prospectus"], ipo["prospectus"])

    def test_missing_link_retried_next_day_only(self):
        seen = []
        fetch = lambda u: (seen.append(u), "no link here")[1]  # noqa: E731
        ipo = {"id": "a", "status": "upcoming", "profile": {"source_url": "https://ig.test/a"}}
        attach_prospectus_links([ipo], {}, fetch, "2026-12-06")
        attach_prospectus_links([dict(ipo, prospectus=None)], {"a": ipo}, fetch, "2026-12-06")
        attach_prospectus_links([dict(ipo, prospectus=None)], {"a": ipo}, fetch, "2026-12-07")
        self.assertEqual(seen.count("https://ig.test/a"), 2)

    def test_document_we_cannot_download_is_taken_from_sebi(self):
        # OYO, Dec 2026: the lead manager's site refuses bots, so the AI never read the RHP.
        page = "https://www.sebi.gov.in/filings/public-issues/dec-2026/oravel-stays-limited-rhp_106105.html"
        listing = (f"<a href='{page}'></a><a href='https://www.sebi.gov.in/filings/public-issues/dec-2026/"
                   "swara-baby-products-limited-corrigendum-to-rhp_87659.html'></a>")
        fetch = lambda u: {SEBI_RHP_LIST: listing, page: SEBI_PAGE}.get(u)  # noqa: E731
        old = {"pdf": "https://bank.test/rhp.pdf", "kind": "rhp", "read_fails": 5}
        oyo = {"id": "oyo", "name": "OYO", "aliases": ["Oravel Stays (OYO IPO)"], "status": "open",
               "profile": {"source_url": "https://ig.test/o"}}
        sme = {"id": "s", "name": "Some SME", "status": "open", "profile": {"source_url": "https://ig.test/s"}}
        attach_prospectus_links([oyo, sme], {"oyo": {"prospectus": old}, "s": {"prospectus": old}}, fetch, "2026-12-13")
        self.assertEqual(oyo["prospectus"]["pdf"], "https://www.sebi.gov.in/sebi_data/attachdocs/nov-2026/179.pdf")
        self.assertEqual(sme["prospectus"], {**old, "sebi_checked_on": "2026-12-13"})  # link people can open stays
        self.assertEqual(list(sebi_rhp_pages(listing)), ["oravelstays"])

    def test_new_reader_version_tries_failed_documents_again(self):
        ipo = {"id": "a", "status": "open", "prospectus": {"pdf": "https://x.test/again.pdf", "read_fails": MAX_READ_FAILS}}
        asked = []
        for _ in range(MAX_READ_FAILS + 2):
            read_rhp_tables([ipo], lambda u: asked.append(u), float("inf"))
            prospectus_reader._PAGES.clear()
        self.assertEqual(len(asked), MAX_READ_FAILS)


class TestExcerpt(unittest.TestCase):
    def test_full_rhp_sections_with_page_numbers(self):
        pages = ["Cover", "TABLE OF CONTENTS RISK FACTORS .... 21 OUTSTANDING LITIGATION .... 300"]
        pages += ["Definitions"] * 3
        pages += ["21 SECTION II: RISK FACTORS Top 10 customers 61%"]
        pages += ["filler"] * 5
        pages += ["300 OUTSTANDING LITIGATION AND MATERIAL DEVELOPMENTS 3 tax cases ₹14 Cr"]
        ex = excerpt_from_pages(pages, "rhp")
        self.assertIn("[page 6]\n21 SECTION II: RISK FACTORS Top 10 customers 61%", ex)
        self.assertIn("[page 12]\n300 OUTSTANDING LITIGATION", ex)
        self.assertNotIn("[page 2]", ex)  # table of contents skipped

    def test_promoters_chapter_market_share_and_printed_page_numbers(self):
        pages = ["Cover", "Glossary: see Our Promoters and Promoter Group on page 287", "filler",
                 "Competition may cause loss of market share in India",
                 "140\nWe have a market share of 12% in our segment\n140",
                 "287\nOUR PROMOTERS AND PROMOTER GROUP\nRavi Shah, 25 years of experience"]
        ex = excerpt_from_pages(pages, "rhp")
        self.assertEqual(ex.split("[page ")[1:], ["5]\nWe have a market share of 12% in our segment\n\n",
                                                  "6]\nOUR PROMOTERS AND PROMOTER GROUP\nRavi Shah, 25 years of experience\n"])

    def test_abridged_keeps_keyword_pages(self):
        pages = ["cover text"] * 3 + ["8. Risk Factors: top 10 customers 60%. Weighted average cost of acquisition 0.08"]
        ex = excerpt_from_pages(pages, "abridged")
        self.assertIn("[page 4]", ex)
        self.assertNotIn("[page 1]", ex)

    def test_full_rhp_reads_extended_business_and_mda_chapters(self):
        pages = ["Cover", "OUR BUSINESS\nProducts"] + [f"Business detail page {i}" for i in range(2, 8)]
        pages.append("MANAGEMENT'S DISCUSSION AND ANALYSIS\nEBITDA margin expanded from 11.2% to 15.8% in FY26.")
        pages.append("KEY PERFORMANCE INDICATORS\nReturn on Capital Employed was 24.5% in FY26.")
        ex = excerpt_from_pages(pages, "rhp")
        self.assertIn("[page 7]\nBusiness detail page 6", ex)
        self.assertIn("[page 8]\nBusiness detail page 7", ex)
        self.assertIn("[page 9]\nMANAGEMENT'S DISCUSSION AND ANALYSIS", ex)
        self.assertIn("[page 10]\nKEY PERFORMANCE INDICATORS", ex)


class TestWriterUsesExcerpt(unittest.TestCase):
    def test_excerpt_sent_only_when_calling_and_numbers_checked(self):
        ipo = {"id": "enc", "name": "Enc", "status": "open", "data_origin": "live",
               "profile": {"about": "Makes medicines."}, "prospectus": {"pdf": "https://x.test/a.pdf", "kind": "abridged"}}
        got = {}

        def caller(facts):
            got.update(facts)
            block = {"bottom_line": "bl", "summary": "s", "business": "b", "strengths": [], "risks": [], "beginner_note": "n",
                     "hidden_points": ["Top 10 customers give 60.35% of revenue (p. 16)."]}
            return {"en": block, "hi": block, "gu": block}

        warnings = write_ai_summaries([ipo], {}, "t", caller=caller,
                                      excerpt_loader=lambda i: "[page 16]\ntop 10 customers contributed to 60.35%")
        self.assertEqual(warnings, [])
        self.assertIn("prospectus_excerpt", got)
        self.assertEqual(ipo["ai"]["en"]["hidden_points"], ["Top 10 customers give 60.35% of revenue (p. 16)."])
        self.assertNotIn("prospectus_excerpt", ipo["ai"])


if __name__ == "__main__":
    unittest.main()
