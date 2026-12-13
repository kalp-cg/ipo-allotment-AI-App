import io
import unittest
import urllib.error
from unittest import mock

from collectors.base import DomainRateLimiter, RobotsChecker, polite_fetch_bytes


class TestRobots(unittest.TestCase):
    def allowed(self, answer) -> bool:
        with mock.patch("urllib.request.urlopen", side_effect=answer):
            return RobotsChecker().can_fetch("https://x.test/rhp.pdf")

    def test_missing_file_means_no_rules_but_a_refusal_is_respected(self) -> None:
        for code, ok in ((404, True), (410, True), (401, False), (403, False), (503, False)):
            self.assertEqual(self.allowed(urllib.error.HTTPError("u", code, "", None, io.BytesIO())), ok, code)
        self.assertFalse(self.allowed(TimeoutError()))


class TestCutOffDownload(unittest.TestCase):
    def fetch(self, parts: list[tuple[int, bytes]], total: int = 10):
        asked = []

        def answer(req, timeout=0):
            asked.append(req.get_header("Range"))
            status, body = parts[len(asked) - 1]
            resp = mock.MagicMock(status=status, headers={"Content-Type": "application/pdf", "Content-Length": str(total)})
            resp.read.return_value = body
            resp.__enter__.return_value = resp
            return resp

        with mock.patch("urllib.request.urlopen", side_effect=answer):
            return polite_fetch_bytes("https://x.test/a.pdf", mock.Mock(), mock.Mock(spec=DomainRateLimiter)), asked

    def test_continues_where_it_stopped(self) -> None:
        (body, _, error), asked = self.fetch([(200, b"01234"), (206, b"56789")])
        self.assertEqual((body, error, asked), (b"0123456789", None, [None, "bytes=5-"]))

    def test_half_a_document_is_an_error(self) -> None:
        (body, _, error), _ = self.fetch([(200, b"01234")] + [(206, b"")] * 3)
        self.assertIsNone(body)
        self.assertIn("cut off at 5 of 10", error)


if __name__ == "__main__":
    unittest.main()
