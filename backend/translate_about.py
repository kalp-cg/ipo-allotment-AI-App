"""Translates each company's 'about' text into Hindi and Gujarati with IndicTrans2 (free, open, MIT).

Runs as its own GitHub job (.github/workflows/translate.yml), not in the 15-minute pipeline: the model
needs PyTorch and a 1 GB download. Writes data/about_translations.json, keyed by a hash of the English;
the pipeline attaches it to ipos.json (collectors/about_translator.attach).

  python3 translate_about.py --count    how many texts wait (no heavy imports; the job skips setup at 0)
  python3 translate_about.py            translate them (needs HF_TOKEN: the model asks for a free login)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from collectors.about_translator import (
    LANGS,
    about_hash,
    ascii_digits,
    missing,
    problems,
    protect,
    prune,
    restore,
    split_points,
)

MODEL = "ai4bharat/indictrans2-en-indic-dist-200M"
REVISION = "2cfd0a20057756d756bf3e53528f492afc52f91a"  # pinned: a new upload is tried on purpose, not by accident
BEAMS = 5
CANDIDATES = 3  # the best answer that passes every check is kept
MAX_CHARS = 600  # longer points go in parts, so nothing is cut at the model's 256-token limit
BUDGET_S = 35 * 60  # the job stops at 45 minutes; what is done by then is saved, the rest waits an hour


def _load(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _parts(point: str) -> list[str]:
    """A point short enough for the model, else its clauses."""
    if len(point) <= MAX_CHARS:
        return [point]
    out, cur = [], ""
    for piece in re.split(r"(?<=[;,])\s+", point):
        if cur and len(cur) + len(piece) + 1 > MAX_CHARS:
            out.append(cur)
            cur = piece
        else:
            cur = f"{cur} {piece}".strip()
    return out + ([cur] if cur else [])


class Translator:
    def __init__(self) -> None:
        import torch
        from IndicTransToolkit.processor import IndicProcessor
        from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

        self.torch = torch
        self.ip = IndicProcessor(inference=True)
        self.tok = AutoTokenizer.from_pretrained(MODEL, revision=REVISION, trust_remote_code=True)
        self.model = AutoModelForSeq2SeqLM.from_pretrained(MODEL, revision=REVISION, trust_remote_code=True).eval()

    def candidates(self, texts: list[str], lang: str) -> list[list[str]]:
        """CANDIDATES translations for each text, best first."""
        code = LANGS[lang]
        batch = self.ip.preprocess_batch(texts, src_lang="eng_Latn", tgt_lang=code)
        enc = self.tok(batch, padding="longest", truncation=True, max_length=256, return_tensors="pt")
        with self.torch.inference_mode():
            # No cache: the model's own code expects the old tuple cache and crashes on the new one. Same
            # output, only slower.
            out = self.model.generate(
                **enc, num_beams=BEAMS, num_return_sequences=CANDIDATES, max_length=256, use_cache=False
            )
        decoded = self.tok.batch_decode(out, skip_special_tokens=True, clean_up_tokenization_spaces=True)
        done = self.ip.postprocess_batch(decoded, lang=code, num_return_sequences=CANDIDATES)
        return [done[i:i + CANDIDATES] for i in range(0, len(done), CANDIDATES)]


def translate_text(english: str, translator: Translator) -> dict[str, Any]:
    """{'hi': [points], 'gu': [points], 'kept_english': {lang: n}}: a point no candidate gets right stays English."""
    points = split_points(english)
    units = [(i, part) for i, p in enumerate(points) for part in _parts(p)]
    protected = [protect(part) for _, part in units]
    entry: dict[str, Any] = {"kept_english": {}}
    for lang in LANGS:
        options = translator.candidates([text for text, _ in protected], lang)
        out = [""] * len(points)
        kept = 0
        for (i, part), (_, found), cands in zip(units, protected, options):
            good = None
            for cand in cands:
                text = restore(ascii_digits(cand).strip(), found)
                if text and not problems(part, text, lang):
                    good = text
                    break
            if good is None:
                kept += 1
                good = part
            out[i] = f"{out[i]} {good}".strip()
        entry[lang] = out
        entry["kept_english"][lang] = kept
    return entry


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", action="store_true", help="print how many texts wait, and stop")
    parser.add_argument("--data", default="data")
    args = parser.parse_args()
    data = Path(args.data)
    table_path = data / "about_translations.json"
    ipos = (_load(data / "ipos.json", {}) or {}).get("ipos") or []
    table = (_load(table_path, {}) or {}).get("items") or {}
    todo = missing(ipos, table)
    if args.count:
        print(len(todo))
        return 0
    now = datetime.now(timezone.utc)
    table = prune(table, ipos, now)
    if todo:
        started = time.monotonic()
        translator = Translator()
        for n, (digest, english) in enumerate(todo.items(), 1):
            if time.monotonic() - started > BUDGET_S:
                print(f"time is up: {len(todo) - n + 1} left for the next run")
                break
            entry = translate_text(english, translator)
            table[digest] = {**entry, "model": MODEL.split("/")[-1], "at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
            points = len(entry["hi"])
            print(f"{n}/{len(todo)} {digest}: {points} points, kept in English: {entry['kept_english']}")
    payload = {"schema_version": 1, "model": MODEL, "revision": REVISION, "items": dict(sorted(table.items()))}
    table_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
