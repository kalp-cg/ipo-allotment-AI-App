import io
import json
import tempfile
import unittest
from pathlib import Path

from collectors.logo_mirror import MAX_SIDE, fit
from run_pipeline import write_app_files


def _ipo(id_, ai):
    return {"id": id_, "name": id_.title(), "status": "open", "category": "mainboard", "data_origin": "live",
            "dates": {}, "price_min": 95, "price_max": 100, "lot_size": 150,
            "sources": {"ipo": {"name": "x", "official": False, "at": "2026-12-16T00:00:00Z"}}, "ai": ai}


class AppFilesTest(unittest.TestCase):
    def test_hindi_and_gujarati_move_to_their_own_files(self):
        payload = {"schema_version": 1, "generated_at": "2026-12-16T00:00:00Z", "data_mode": "live", "ipos": [
            _ipo("a", {"en": {"summary": "E"}, "hi": {"summary": "ह"}, "gu": {"summary": "ગ"}, "model": "m"}),
            _ipo("b", {"en": {"summary": "E2"}, "model": "m"}),  # no translation yet
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(write_app_files(Path(tmp), payload), [])
            app = json.loads((Path(tmp) / "ipos_app.json").read_text())
            gu = json.loads((Path(tmp) / "ai_gu.json").read_text())
            hi = json.loads((Path(tmp) / "ai_hi.json").read_text())
        self.assertEqual(app["ipos"][0]["ai"], {"en": {"summary": "E"}, "model": "m"})
        self.assertEqual(gu["items"], {"a": {"summary": "ગ"}})
        self.assertEqual(hi["items"], {"a": {"summary": "ह"}})
        self.assertNotIn("generated_at", gu)  # unchanged text, unchanged file: phones get "not modified"
        self.assertIn("gu", payload["ipos"][0]["ai"])  # ipos.json, for older app versions, keeps everything


class LogoFitTest(unittest.TestCase):
    def _image(self, path, size, fmt):
        from PIL import Image
        Image.new("RGB", size, (200, 30, 30)).save(path, fmt)

    def test_a_big_logo_is_shrunk_in_place_keeping_name_and_format(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        with tempfile.TemporaryDirectory() as tmp:
            big, small = Path(tmp) / "a.jpg", Path(tmp) / "b.png"
            self._image(big, (3000, 500), "JPEG")
            self._image(small, (120, 60), "PNG")
            before = small.read_bytes()
            self.assertTrue(fit(big))
            self.assertFalse(fit(small))
            with Image.open(big) as img:
                self.assertEqual(img.format, "JPEG")
                self.assertEqual(max(img.size), MAX_SIDE)
            self.assertEqual(small.read_bytes(), before)
            self.assertFalse(fit(big))  # already fits: left alone from now on


if __name__ == "__main__":
    unittest.main()
