import unittest
from datetime import datetime, timezone

from collectors.about_translator import (
    about_hash,
    attach,
    missing,
    problems,
    protect,
    prune,
    restore,
    split_points,
)

EN = "Incorporated on November 07, 2017, Govin makes packaged milk. Its plant handles 1,00,000 litres a day."


def ipo(about=EN, id_="govin"):
    return {"id": id_, "name": "Govin", "profile": {"about": about}}


class SplitTest(unittest.TestCase):
    def test_splits_like_the_app(self):
        # The same cases the app's splitProseToBullets handles: abbreviations, decimals, short tails.
        self.assertEqual(
            split_points("Govin Pvt. Ltd. makes milk. Sales rose 2.5 times in FY26. Ok. The plant is in Madhya Pradesh."),
            ["Govin Pvt. Ltd. makes milk.", "Sales rose 2.5 times in FY26. Ok.", "The plant is in Madhya Pradesh."],
        )
        self.assertEqual(split_points("- One point here, long enough.\n• Second point, also long enough."),
                         ["One point here, long enough.", "Second point, also long enough."])


class PlaceholderTest(unittest.TestCase):
    def test_market_words_go_out_and_come_back_in_english(self):
        text, found = protect("The IPO has an OFS part; the IPO price is in the RHP.")
        self.assertNotIn("IPO", text)
        self.assertEqual(sorted(found.values()), ["IPO", "OFS", "RHP"])
        self.assertEqual(text.count("<ID90>"), 2)  # one word, one placeholder
        gu = text.replace("The", "આ")  # as if translated, placeholders copied
        self.assertIn("IPO", restore(gu, found))
        self.assertEqual(restore("[ID90] અને < ID91 > અને <id92>", found).count("<"), 0)

    def test_capital_codes_stay_in_english_and_plain_words_do_not(self):
        text, found = protect("Anjali makes MPCVD systems for B2B buyers; NDR InvIT owns Tier-1 parks.")
        self.assertEqual(sorted(found.values()), ["B2B", "InvIT", "MPCVD", "NDR"])
        self.assertIn("Tier-1 parks", text)
        self.assertIn("Anjali makes", text)

    def test_a_lost_placeholder_rejects_the_answer(self):
        _, found = protect("The IPO opens.")
        self.assertIsNone(restore("આઈપીઓ ખૂલે છે.", found))
        self.assertIsNone(restore("<ID90> ખૂલે છે <ID7>.", found))  # a stray placeholder of the toolkit's


class ChecksTest(unittest.TestCase):
    def test_a_good_translation_passes(self):
        en = "Its plant handles 1,00,000 litres a day."
        self.assertEqual(problems(en, "તેનો પ્લાન્ટ રોજ 1,00,000 લિટર દૂધ સંભાળે છે.", "gu"), [])
        self.assertEqual(problems("Founded on November 07, 2017.", "7 નવેમ્બર, 2017 એ સ્થપાઈ.", "gu"), [])

    def test_wrong_missing_or_extra_numbers_fail(self):
        en = "Its plant handles 1,00,000 litres a day."
        self.assertTrue(problems(en, "તેનો પ્લાન્ટ રોજ 10,000 લિટર દૂધ સંભાળે છે.", "gu"))
        self.assertTrue(problems(en, "તેનો પ્લાન્ટ રોજ એક લાખ લિટર દૂધ સંભાળે છે.", "gu"))
        self.assertTrue(problems(en, "તેનો પ્લાન્ટ રોજ 1,00,000 લિટર, 5 ટેન્કર દૂધ સંભાળે છે.", "gu"))

    def test_wrong_script_lost_term_bad_length_or_repeats_fail(self):
        self.assertTrue(problems("The plant is big.", "प्लांट बड़ा है।", "gu"))  # Hindi in the Gujarati slot
        self.assertTrue(problems("The IPO opens soon.", "આઈપીઓ જલ્દી ખૂલશે.", "gu"))
        self.assertTrue(problems("The plant is big and modern, in Madhya Pradesh.", "મોટો.", "gu"))
        self.assertTrue(problems("The plant is big.", "પ્લાન્ટ મોટો મોટો મોટો છે.", "gu"))

    def test_local_digits_count_as_the_same_number(self):
        self.assertEqual(problems("Founded in 2017.", "૨૦૧૭ માં સ્થપાઈ.", "gu"), [])


class TableTest(unittest.TestCase):
    def test_attach_only_the_exact_english(self):
        table = {about_hash(EN): {"hi": ["हिंदी 1", "हिंदी 2"], "gu": ["ગુજરાતી 1", "ગુજરાતી 2"]}}
        ipos = [ipo(), ipo("Some other text now.", "other")]
        ipos[1]["profile"]["about_gu"] = ["stale"]  # from an older English text
        self.assertEqual(attach(ipos, table), 1)
        self.assertEqual(ipos[0]["profile"]["about_gu"], ["ગુજરાતી 1", "ગુજરાતી 2"])
        self.assertNotIn("about_gu", ipos[1]["profile"])
        self.assertEqual(missing(ipos, table), {about_hash("Some other text now."): "Some other text now."})

    def test_bad_entries_are_not_attached(self):
        table = {about_hash(EN): {"hi": [], "gu": ["ok", ""]}}
        ipos = [ipo()]
        attach(ipos, table)
        self.assertNotIn("about_hi", ipos[0]["profile"])
        self.assertNotIn("about_gu", ipos[0]["profile"])

    def test_prune_keeps_used_and_recent(self):
        now = datetime(2026, 12, 16, tzinfo=timezone.utc)
        table = {about_hash(EN): {"at": "2026-01-01T00:00:00Z"}, "recent": {"at": "2026-12-01T00:00:00Z"},
                 "old": {"at": "2026-01-01T00:00:00Z"}}
        self.assertEqual(sorted(prune(table, [ipo()], now)), sorted([about_hash(EN), "recent"]))


if __name__ == "__main__":
    unittest.main()
