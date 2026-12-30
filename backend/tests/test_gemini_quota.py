"""What happens when Gemini's free quota runs out (no network)."""

import io
import unittest
import urllib.error
from datetime import datetime, timezone
from unittest import mock

from collectors import ai_providers
from collectors.ai_providers import GeminiDown, free_caller, gemini_caller, next_gemini_reset
from collectors.ai_writer import DRAFT_TRIES, drafts_to_rewrite, write_ai_summaries
from tests.test_analysis_accuracy import answer, ipo

MAIN, LITE = "gemini-3.8-flash", "gemini-3.5-flash-lite"
NOON = datetime(2026, 12, 12, 6, 30, tzinfo=timezone.utc)  # 12:00 in India
RESET = "2026-12-12T08:00:00Z"  # 1:30 PM in India
DAILY = '"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"'
MINUTE = '"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier" "retryDelay": "12s"'


def google(*replies):
    """A fake Google: each reply is (code, text), an exception, or None for a good answer."""
    asked, left = [], list(replies)

    def post(url, body, headers, timeout=90):
        if "models?" in url:
            return {"models": [{"name": f"models/{m}", "supportedGenerationMethods": ["generateContent"]} for m in (MAIN, LITE)]}
        asked.append(url.split("models/")[1].split(":")[0])
        reply = left.pop(0) if left else None
        if isinstance(reply, tuple):
            raise urllib.error.HTTPError(url, reply[0], reply[1], None, io.BytesIO(b""))
        if reply:
            raise reply
        return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"en": {}, "hi": {}, "gu": {}}'}]}}]}

    return post, asked


class GeminiTest(unittest.TestCase):
    def call(self, *replies, blocked=None, now=NOON):
        post, asked = google(*replies)
        waits = []
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "k"}):
            caller = gemini_caller(post, waits.append, blocked, lambda: now)
        try:
            return caller({}), asked, waits
        except GeminiDown as exc:
            return exc, asked, waits

    def test_daily_limit_is_remembered_until_the_reset(self):
        blocked = {}
        out, asked, waits = self.call((429, DAILY), blocked=blocked)
        self.assertEqual((out["_model"], out["_why"], asked, waits), (LITE, "daily_limit", [MAIN, LITE], []))
        self.assertEqual(blocked[MAIN], RESET)
        self.assertEqual(self.call(blocked=blocked)[1], [LITE])  # not asked again before the reset
        after = datetime(2026, 12, 12, 8, 1, tzinfo=timezone.utc)
        self.assertEqual(self.call(blocked=blocked, now=after)[1], [MAIN])

    def test_minute_limit_and_busy_wait_for_the_best_model(self):
        out, asked, waits = self.call((429, MINUTE))
        self.assertEqual((out["_model"], "_why" in out, asked, waits), (MAIN, False, [MAIN, MAIN], [13]))
        self.assertEqual(self.call((503, "overloaded"))[1:], ([MAIN, MAIN], [10]))
        out, asked, _ = self.call((503, "x"), (503, "x"))
        self.assertEqual((out["_model"], out["_why"], asked), (LITE, "busy", [MAIN, MAIN, LITE]))

    def test_slow_answer_goes_to_the_smaller_model(self):
        out, asked, _ = self.call(TimeoutError("timed out"))
        self.assertEqual((out["_why"], asked), ("slow", [MAIN, LITE]))

    def test_reason_is_passed_on_when_another_company_answers(self):
        down, _, _ = self.call((429, DAILY), (429, DAILY))
        self.assertEqual(down.why, "daily_limit")
        caller = free_caller(gemini_factory=lambda: mock.Mock(side_effect=down),
                             groq_factory=lambda: lambda f: answer(model="openai/gpt-oss-120b"), claude_factory=lambda: None)
        self.assertEqual(caller({})["_why"], "daily_limit")

    def test_limit_name_survives_a_long_error_text(self):
        body = ("x" * 2000 + DAILY).encode()
        err = urllib.error.HTTPError("u", 429, "Too Many", None, io.BytesIO(body))
        with mock.patch("urllib.request.urlopen", side_effect=err), self.assertRaises(urllib.error.HTTPError) as got:
            ai_providers._post_json("https://x.test", {}, {})
        self.assertEqual(ai_providers.failure_reason(got.exception), "daily_limit")

    def test_reset_follows_summer_time(self):
        self.assertEqual(next_gemini_reset(NOON), RESET)
        self.assertEqual(next_gemini_reset(datetime(2026, 7, 1, 12, tzinfo=timezone.utc)), "2026-07-02T07:00:00Z")


class SeveralKeysTest(unittest.TestCase):
    def call(self, replies, blocked=None, keys=("a", "b", "c", "d"), times=1):
        """`replies`: key -> what Google answers it (or "key/lite" for the smaller model); missing = a good answer."""
        asked, waits = [], []

        def post(url, body, headers, timeout=90):
            key = headers["x-goog-api-key"]
            if "models?" in url:
                if replies.get(key) == "refused":
                    raise urllib.error.HTTPError(url, 400, "API_KEY_INVALID", None, io.BytesIO(b""))
                return {"models": [{"name": f"models/{m}", "supportedGenerationMethods": ["generateContent"]} for m in (MAIN, LITE)]}
            model = url.split("models/")[1].split(":")[0]
            asked.append(key if model == MAIN else f"{key}/lite")
            reply = replies.get(asked[-1])
            if reply == "refused":
                raise urllib.error.HTTPError(url, 400, "API_KEY_INVALID", None, io.BytesIO(b""))
            if reply:
                raise urllib.error.HTTPError(url, 429, reply, None, io.BytesIO(b""))
            return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"en": {}, "hi": {}, "gu": {}}'}]}}]}

        names = ai_providers.GEMINI_KEY_NAMES
        with mock.patch.dict("os.environ", dict(zip(names, keys)), clear=True):
            caller = gemini_caller(post, waits.append, blocked, lambda: NOON)
        return [caller({}) for _ in range(times)][-1], asked, waits

    def test_best_model_on_every_key_before_the_smaller_one(self):
        blocked = {}
        out, asked, waits = self.call({"a": DAILY, "b": DAILY}, blocked, times=2)
        self.assertEqual((out["_model"], "_why" in out, asked, waits), (MAIN, False, ["a", "b", "c", "c"], []))
        self.assertNotIn(MAIN, blocked)  # two keys left: drafts may still be rewritten
        self.assertNotIn("'a'", str(blocked))  # published in status.json: numbers, never keys
        out, asked, _ = self.call({k: DAILY for k in "abcd"}, blocked)
        self.assertEqual((out["_model"], out["_why"], asked), (LITE, "daily_limit", ["c", "d", "a/lite"]))
        self.assertEqual(blocked[MAIN], RESET)

    def test_minute_limit_moves_on_and_waits_only_when_every_key_has_it(self):
        self.assertEqual(self.call({"a": MINUTE})[1:], (["a", "b"], []))
        out, asked, waits = self.call({"a": MINUTE, "b": DAILY, "c": MINUTE, "d": DAILY})
        self.assertEqual((asked[:6], waits), (["a", "b", "c", "d", "a", "c"], [30]))

    def test_a_refused_key_does_not_stop_the_others(self):
        self.assertEqual(self.call({"a": "refused"})[1], ["b"])  # already at the list of models
        self.assertEqual(self.call({"b": "refused", "a": DAILY}, times=2)[1], ["a", "b", "c", "c"])

    def test_a_new_key_is_used_the_same_day(self):
        self.assertEqual(self.call({}, {MAIN: RESET}, keys=("a", "b"))[0]["_model"], MAIN)
        self.assertEqual(self.call({}, {MAIN: RESET}, keys=("a", "a"))[1], ["a/lite"])  # the same key twice is one key


class WriterTest(unittest.TestCase):
    def write(self, ipos, prev, ts, model, why="", blocked=None, hits=None):
        calls = []

        def caller(facts):
            calls.append(facts["name"])
            if hits:
                blocked.update(hits)
            return {**answer(model=model), **({"_why": why} if why else {})}

        write_ai_summaries(ipos, {k: {"ai": v} for k, v in prev.items()}, ts, caller=caller,
                           excerpt_loader=lambda i: "[page 1]\ntext", blocked={} if blocked is None else blocked)
        return calls

    def test_draft_waits_for_the_quota_then_is_rewritten_without_using_up_its_tries(self):
        one, blocked = ipo(), {}
        self.write([one], {}, "2026-12-12T06:30:00Z", LITE, "daily_limit", blocked, {MAIN: RESET})
        draft = one["ai"]
        self.assertEqual((draft["draft"], draft["why"], draft["tries"]), (True, "daily_limit", 1))
        again = ipo()
        self.assertEqual(self.write([again], {"x": draft}, "2026-12-12T07:45:00Z", MAIN, blocked=blocked), [])
        self.assertEqual(again["ai"], draft)
        final = ipo()
        self.assertEqual(self.write([final], {"x": draft}, "2026-12-12T08:10:00Z", MAIN), ["X"])
        self.assertNotIn("draft", final["ai"])
        for day in range(13, 13 + DRAFT_TRIES + 2):  # the limit is hit first every day: still never gives up
            one = ipo()
            self.assertEqual(len(self.write([one], {"x": draft}, f"2026-12-{day}T08:10:00Z", LITE, "daily_limit", {},
                                            {MAIN: f"2026-12-{day + 1}T08:00:00Z"})), 1)
            draft = one["ai"]
        self.assertEqual(draft["tries"], 1)

    def test_rewrites_are_counted_only_while_there_is_quota(self):
        draft = {"draft": True, "why": "daily_limit", "generated_at": "2026-12-12T06:30:00Z"}
        ipos = [ipo(ai=draft), ipo(ai=draft, status="allotment_out"), ipo(ai={"model": MAIN})]
        ts = "2026-12-12T07:00:00Z"
        self.assertEqual(drafts_to_rewrite(ipos, ts, {f"{MAIN}#1": RESET}), 1)  # another key is free
        self.assertEqual(drafts_to_rewrite(ipos, ts, {MAIN: RESET}), 0)

    def test_a_draft_out_of_tries_is_tried_once_a_day(self):
        """Oswal Cables: the sixth try was three days before it opened, so it stayed a draft to the end."""
        one = ipo(ai={"draft": True, "why": "slow", "tries": DRAFT_TRIES, "tried_at": "2026-12-25T21:48:50Z"})
        self.assertEqual(drafts_to_rewrite([one], "2026-12-26T09:00:00Z", {}), 0)
        self.assertEqual(drafts_to_rewrite([one], "2026-12-28T04:00:00Z", {}), 1)

    def test_main_model_is_not_asked_twice_about_the_same_facts(self):
        calls, pages = [], {"text": ""}

        def run(prev, ts):
            one = ipo()
            write_ai_summaries([one], {"x": {"ai": prev}} if prev else {}, ts, blocked={},
                               caller=lambda f: calls.append(ts) or answer(model=MAIN), excerpt_loader=lambda i: pages["text"])
            return one["ai"]

        first = run(None, "2026-12-12T06:00:00Z")
        self.assertTrue(first["draft"])  # the offer document could not be downloaded
        kept = run(first, "2026-12-12T12:00:00Z")
        self.assertEqual((len(calls), kept["en"], kept["tries"]), (1, first["en"], 1))
        pages["text"] = "[page 1]\ntext"  # now it can
        self.assertNotIn("draft", run(kept, "2026-12-12T18:00:00Z"))
        self.assertEqual(len(calls), 2)

    def test_tables_found_while_reading_do_not_cause_a_second_rewrite(self):
        calls = []

        def load(i):
            i["prospectus"]["facts"] = {"promoter_cost": {"average": 5.0, "page": 9}}
            return "[page 1]\ntext"

        def run(one, prev, ts):
            write_ai_summaries([one], {"x": {"ai": prev}} if prev else {}, ts, blocked={}, excerpt_loader=load,
                               caller=lambda f: calls.append(f) or answer(model=MAIN))
            return one["ai"]

        one = ipo()
        first = run(one, None, "2026-12-12T06:00:00Z")
        self.assertEqual(calls[0]["rhp_tables"]["promoter_cost"]["average"], 5.0)
        again = {k: v for k, v in one.items() if k != "ai"}
        self.assertEqual((run(again, first, "2026-12-12T07:00:00Z"), len(calls)), (first, 1))

    def test_people_who_can_still_apply_come_first(self):
        a = ipo(id="closed", name="closed", status="allotment_pending")
        b = ipo(id="later", name="later", dates={"close": "2026-12-20"})
        c = ipo(id="soon", name="soon", dates={"close": "2026-12-14"})
        d = ipo(id="none_yet", name="none_yet", status="upcoming")
        old = {"facts_hash": "old", "model": MAIN}
        order = self.write([a, b, c, d], {"closed": old, "later": old, "soon": old}, "2026-12-12T09:00:00Z", MAIN)
        self.assertEqual(order, ["none_yet", "soon", "later", "closed"])

    def test_closed_ipo_is_not_polished_and_a_weaker_model_never_replaces_gemini(self):
        one = ipo()
        self.write([one], {}, "2026-12-12T01:00:00Z", LITE, "busy")
        closed = ipo(status="allotment_pending")
        self.assertEqual(self.write([closed], {"x": one["ai"]}, "2026-12-12T09:00:00Z", MAIN), [])
        again = ipo()
        self.assertEqual(self.write([again], {"x": one["ai"]}, "2026-12-12T03:30:00Z", "openai/gpt-oss-120b", "busy"), ["X"])
        self.assertEqual((again["ai"]["model"], again["ai"]["tries"]), (LITE, 2))

    def test_without_company_text_the_document_is_enough_but_nothing_is_not(self):
        read = ipo(profile={})
        self.assertEqual(self.write([read], {}, "t", MAIN), ["X"])
        self.assertTrue(read["ai"]["read_document"])
        self.assertEqual(self.write([ipo(profile={}, prospectus={})], {}, "t", MAIN), [])
        calls = []
        write_ai_summaries([ipo(profile={})], {}, "t", caller=calls.append, excerpt_loader=lambda i: "")
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
