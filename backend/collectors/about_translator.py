"""The company's 'about' text in Hindi and Gujarati, so the app's 'About the company' card reads whole.

The source publishes it in English only. translate_about.py (its own GitHub job, a free open model,
IndicTrans2) translates each text once, point by point, into data/about_translations.json; the pipeline
attaches what is there. A point whose translation fails a check stays in English: never a wrong number.
This module has no heavy imports, so the pipeline and its tests stay light.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta
from typing import Any

LANGS = {"hi": "hin_Deva", "gu": "guj_Gujr"}
KEEP_DAYS = 60  # a translation no IPO uses any more is dropped after this

# Market words the app keeps in English in every language.
TERMS = ("IPOs", "IPO", "GMP", "PAN", "P/E", "DRHP", "RHP", "SME", "NSE", "BSE", "SEBI", "QIB", "NII", "OFS",
         "EBITDA", "ROCE", "ROE", "CAGR")
# ...and any other code in capitals (MPCVD, B2B, NDR, InvIT), which the model would spell out letter by letter.
_CODE = r"[A-Za-z0-9&]*[A-Z][a-z0-9&]*[A-Z][A-Za-z0-9&]*"
_TERM = re.compile(r"(?<![\w/])(" + "|".join(re.escape(t) for t in TERMS) + "|" + _CODE + r")(?![\w/])")

# --- points, exactly as the app splits them (IndianFormatters.splitProseToBullets) ---
_ABBREV = {"ltd", "pvt", "inc", "co", "corp", "no", "rs", "dr", "mr", "mrs", "ms", "st", "approx", "vs", "etc",
           "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec"}
_BOUNDARY = re.compile(r"([.!?।])\s+(?=[A-Z₹0-9ऀ-ॿ઀-૿])")


def split_points(raw: str) -> list[str]:
    cleaned = re.sub(r"\\+", "\n", raw).strip()
    out: list[str] = []

    def add(segment: str) -> None:
        s = segment.strip()
        if not s:
            return
        if out and len(s) < 24:
            out[-1] = f"{out[-1]} {s}"
        else:
            out.append(s)

    for para in re.split(r"\r?\n+", cleaned):
        p = re.sub(r"^\s*[-•*]\s+", "", para, count=1).strip()
        if not p:
            continue
        start = 0
        for m in _BOUNDARY.finditer(p):
            token = p[start:m.start()]
            word = re.search(r"([A-Za-z.]+)$", token)
            last = (word.group(1) if word else "").lower()
            protected = m.group(1) == "." and (
                last in _ABBREV
                or re.fullmatch(r"[a-z](\.[a-z])*", last, re.I) is not None
                or "." in last
                or re.search(r"(?:^|\s)\d{1,2}$", token) is not None
            )
            if protected:
                continue
            add(p[start:m.start() + 1])
            start = m.end()
        add(p[start:])
    return out


def about_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode()).hexdigest()[:16]


# --- market words kept in English: swapped for <IDn> placeholders, which the model copies as they are ---
TERM_ID_BASE = 90  # the toolkit numbers its own placeholders from 1


def protect(text: str) -> tuple[str, dict[str, str]]:
    found: dict[str, str] = {}

    def swap(m: re.Match[str]) -> str:
        key = next((k for k, v in found.items() if v == m.group(1)), None)
        if key is None:
            key = str(TERM_ID_BASE + len(found))
            found[key] = m.group(1)
        return f"<ID{key}>"

    return _TERM.sub(swap, text), found


def restore(text: str, found: dict[str, str]) -> str | None:
    """Puts the English words back; None when the model lost or mangled a placeholder."""
    for key, word in found.items():
        pattern = re.compile(r"[<\[]\s*(?:ID|id|आईडी|આઈડી)\s*" + key + r"\s*[>\]]")
        if not pattern.search(text):
            return None
        text = pattern.sub(word, text)
    return None if re.search(r"[<\[]\s*(?:ID|id)\s*\d+", text) else text


# --- checks a translated point must pass ---
_SCRIPT = {"hi": re.compile(r"[ऀ-ॿ]"), "gu": re.compile(r"[઀-૿]")}
_DIGITS = str.maketrans("०१२३४५६७८९૦૧૨૩૪૫૬૭૮૯", "01234567890123456789")
_NUM = re.compile(r"\d+(?:[.,]\d+)*")


def ascii_digits(text: str) -> str:
    return text.translate(_DIGITS)


def numbers(text: str) -> list[float]:
    """'07' and '7', '1,00,000' and '100000' are the same number. Sorted, repeats kept."""
    out = []
    for m in _NUM.findall(ascii_digits(text)):
        try:
            out.append(float(m.replace(",", "").rstrip(".")))
        except ValueError:
            pass
    return sorted(out)


def problems(english: str, translated: str, lang: str) -> list[str]:
    """Why a translated point cannot be shown; empty when it can."""
    found = []
    letters = [c for c in translated if c.isalpha()]
    native = sum(1 for c in letters if _SCRIPT[lang].match(c))
    if not letters or native < 0.5 * len(letters):
        found.append("not in its script")
    if numbers(english) != numbers(translated):
        found.append(f"numbers differ: {numbers(english)} vs {numbers(translated)}")
    for word in set(_TERM.findall(english)):
        if translated.count(word) < english.count(word):
            found.append(f"lost '{word}'")
    ratio = len(translated) / max(1, len(english))
    if not 0.5 <= ratio <= 2.5:
        found.append(f"length {ratio:.1f}x the English")
    words = translated.split()
    if any(words[i] == words[i + 1] == words[i + 2] for i in range(len(words) - 2)):
        found.append("repeats itself")
    grams = [tuple(words[i:i + 3]) for i in range(len(words) - 2)]
    if grams and max(grams.count(g) for g in set(grams)) >= 3:
        found.append("repeats itself")
    return found


# --- the shared table, and what the pipeline does with it ---
def missing(ipos: list[dict[str, Any]], table: dict[str, Any]) -> dict[str, str]:
    """English texts (by hash) that have no translation yet."""
    out = {}
    for ipo in ipos:
        english = str(((ipo.get("profile") or {}).get("about")) or "").strip()
        if english and about_hash(english) not in table:
            out[about_hash(english)] = english
    return out


def prune(table: dict[str, Any], ipos: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    used = {about_hash(str(p["about"])) for i in ipos if (p := i.get("profile") or {}).get("about")}
    cutoff = (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {h: e for h, e in table.items() if h in used or str(e.get("at", "")) >= cutoff}


def attach(ipos: list[dict[str, Any]], table: dict[str, Any]) -> int:
    """Sets profile['about_hi'] / ['about_gu'] (lists of points) where the table has this exact English text.

    Returns how many IPOs got one.
    """
    done = 0
    for ipo in ipos:
        profile = ipo.get("profile")
        if not isinstance(profile, dict):
            continue
        for lang in LANGS:
            profile.pop(f"about_{lang}", None)
        english = str(profile.get("about") or "").strip()
        entry = table.get(about_hash(english)) if english else None
        if not entry:
            continue
        for lang in LANGS:
            points = entry.get(lang)
            if isinstance(points, list) and points and all(isinstance(p, str) and p for p in points):
                profile[f"about_{lang}"] = points
        done += 1
    return done
