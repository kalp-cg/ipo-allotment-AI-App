"""SEBI advisory-phrase and numerical grounding guardrails for generated IPO explainers."""

from __future__ import annotations

import json
import re
from typing import Any

from .ai_prompts import LANGS, STUDY, _STUDY_CITED

# Mirrors AiGuardrailsPipeline.bannedPhraseRegex in the app.
BANNED = re.compile(
    r"(\b(buy|sell|apply|avoid|guaranteed|sure\s*shot|must\s*apply|hold\s*long\s*term|subscribe\s+to\s+this|book\s*profits?|exit\s*now)\b|"
    r"खरीदें|बेचें|अप्लाई\s*करें|बचें|गारंटीड|(?:गारंटी|पक्का|पक्की)\s*(?:रिटर्न|मुनाफा|मुनाफ़ा|लाभ|कमाई)|ज़रूर\s*लगाएं|"
    r"ખરીદો|વેચો|અરજી\s*કરો|ટાળો|ગેરંટીડ|(?:ગેરંટી|ચોક્કસ|પાક્કો|પાક્કું)\s*(?:રિટર્ન|નફો|વળતર|લાભ|કમાણી)|જરૂર\s*લગાવો)",
    re.IGNORECASE,
)

_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_CITED = re.compile(r"\((?:p+|pages?|पृ|पेज|પૃ|પેજ)\.?\s*([\d,\s\-–&and]+)\)", re.I)
_MILLION = re.compile(r"((?:₹|Rs\.?|INR)\s*)(\d[\d,]*(?:\.\d+)?)(\s*)(?:millions?|mn|मिलियन|મિલિયન)(?![A-Za-z])", re.I)
# Scripts that never belong in English, Hindi or Gujarati (a model sometimes slips into Chinese).
_FOREIGN = re.compile(r"[\u0400-\u04ff\u0600-\u06ff\u0e00-\u0e7f\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")
_POINTS = ("strengths", "risks", "hidden_points", "moat", "long_term_positives", "long_term_concerns")
_CRORE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:Cr\b|crore|करोड़|करोड|કરોડ)", re.I)


def violations(result: dict[str, Any]) -> list[str]:
    found = []
    for lang in LANGS:
        block = result.get(lang) or {}
        texts = [
            block.get("bottom_line", ""),
            block.get("summary", ""),
            block.get("business", ""),
            block.get("beginner_note", ""),
        ]
        texts += [t for k in _POINTS for t in block.get(k, [])]
        texts += (block.get("study") or {}).values()
        for text in texts:
            if m := BANNED.search(str(text)):
                found.append(f"{lang}: '{m.group(0)}'")
    return found


def _numbers(text: str) -> set[float]:
    out = set()
    for m in _NUM.findall(text):
        try:
            out.add(float(m.replace(",", "")))
        except ValueError:
            pass
    return out


def invented_numbers(result: dict[str, Any], facts: dict[str, Any]) -> list[float]:
    """Numbers in the answer that are not in the facts (small counts and years are allowed)."""
    known = _numbers(json.dumps(facts, ensure_ascii=False))

    def ok(n: float) -> bool:
        if n <= 12 or 2000 <= n <= 2100 or n == 100:
            return True
        return any(abs(n - k) <= max(0.051, 0.01 * k) for k in known)

    bad = []
    for lang in LANGS:
        block = result.get(lang) or {}
        texts = [
            block.get("bottom_line", ""),
            block.get("summary", ""),
            block.get("business", ""),
            block.get("beginner_note", ""),
        ]
        texts += [t for k in _POINTS for t in block.get(k, [])]
        bad += [n for t in texts for n in _numbers(str(t)) if not ok(n)]
    return bad


def _drop_advice(result: dict[str, Any]) -> None:
    """Removes a single point with advice wording across all languages."""
    blocks = [b for lang in LANGS if isinstance(b := result.get(lang), dict)]
    for key in _POINTS:
        lists = [b[key] for b in blocks if isinstance(b.get(key), list)]
        if len({len(x) for x in lists}) == 1:
            bad = {i for x in lists for i, t in enumerate(x) if BANNED.search(str(t))}
            for x in lists:
                x[:] = [t for i, t in enumerate(x) if i not in bad]
    if any(BANNED.search(str(b.get("beginner_note", ""))) for b in blocks):
        for b in blocks:
            b["beginner_note"] = ""


def clean_study(result: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    """Keeps a study answer only if every number in it is on the page it cites (or in our own facts)."""
    parts = re.split(r"^\[page (\d+)\]$", facts.get("prospectus_excerpt", ""), flags=re.M)
    pages = {int(n): _numbers(text) for n, text in zip(parts[1::2], parts[2::2])}
    base = _numbers(json.dumps({k: v for k, v in facts.items() if k != "prospectus_excerpt"}, ensure_ascii=False))

    def supported(key: str, text: str) -> bool:
        cited = {int(n) for group in _CITED.findall(text) for n in re.findall(r"\d+", group)}
        if not cited <= pages.keys() or (key in _STUDY_CITED and not cited):
            return False
        known = set().union(*(pages[n] for n in cited), () if key in _STUDY_CITED else base)
        said = _numbers(re.sub(r"\bFY\s?\d\d\b", "", _CITED.sub("", text)))
        return all(2000 <= n <= 2100 or any(abs(n - k) <= 0.051 for k in known) for n in said)

    _drop_advice(result)
    english: dict[str, str] | None = None
    for lang in LANGS:
        block = result.get(lang)
        if not isinstance(block, dict):
            continue
        study = block.get("study") if isinstance(block.get("study"), dict) else {}
        kept = {
            k: t
            for k in STUDY
            if isinstance(t := study.get(k), str) and (t := t.strip()) and not BANNED.search(t) and supported(k, t)
        }
        block["study"] = kept if english is None else {k: t for k, t in kept.items() if k in english}
        english = kept if english is None else english
    return result


def page_numbers(text: str) -> set[float]:
    """Numbers printed on a page, also those the PDF text splits: '997. 98', '2 9 ongoing projects'."""
    out = _numbers(text)
    for a, b in re.findall(r"(\d[\d,]*\.) (\d+)", text) + re.findall(r"(?<![\d.,] )(?<![\d.,])(\d) (\d)(?! ?[\d.,])", text):
        out |= _numbers(a + b)
    return out


def excerpt_pages(excerpt: str) -> dict[int, str]:
    parts = re.split(r"^\[page (\d+)\]$", excerpt, flags=re.M)
    return {int(n): text for n, text in zip(parts[1::2], parts[2::2])}


def _proven(text: str, pages: dict[int, set[float]], base: set[float]) -> bool:
    """Every number of a point is on the page it cites (or the one beside it), or in our own facts."""
    cited = {int(n) for group in _CITED.findall(text) for n in re.findall(r"\d+", group)}
    known = base.union(*(pages.get(n + d, set()) for n in cited for d in (-1, 0, 1)))
    in_cr = {n for m in _CRORE.findall(text) for n in _numbers(m)}

    def found(n: float) -> bool:
        if (n == int(n) and n <= 12) or n == 100 or 2000 <= n <= 2100 or any(abs(n - k) <= 0.051 for k in known):
            return True
        # The document says million or lakh, we say Cr (rounded to whole crores from 100 on).
        off = 0.51 if n >= 100 else 0.0051
        return n in in_cr and any(abs(n * unit - k) <= off * unit for unit in (10, 100) for k in known)

    return all(found(n) for n in _numbers(re.sub(r"\b(?:FY|Q\d)\s?\d\d(?:-\d\d)?\b", "", _CITED.sub("", text))))


def drop_unproven(ai: dict[str, Any], pages: dict[int, str], facts: dict[str, Any]) -> dict[str, int]:
    """Removes points whose numbers are not on the page they cite. Returns how many cited points passed
    (`checked`, English) and how many points went (`removed`)."""
    numbers = {n: page_numbers(text) for n, text in pages.items()}
    base = _numbers(json.dumps({k: v for k, v in facts.items() if k != "prospectus_excerpt"}, ensure_ascii=False))
    checked = removed = 0
    blocks = [b for lang in LANGS if isinstance(b := ai.get(lang), dict)]
    for key in _POINTS:
        lists = [b[key] for b in blocks if isinstance(b.get(key), list)]
        aligned = len({len(x) for x in lists}) == 1
        for n, x in enumerate(lists):
            if n == 0 or not aligned:
                bad = {i for i, t in enumerate(x) if not _proven(str(t), numbers, base)}
            if n == 0:
                removed += len(bad)
                checked += sum(i not in bad and bool(_CITED.search(str(t))) for i, t in enumerate(x))
            x[:] = [t for i, t in enumerate(x) if i not in bad]
    return {"checked": checked, "removed": removed}


_TIMES = re.compile(r"(?<![\d.,₹])(\d+(?:\.\d+)?)\s*(?:x\b|times\b|गुना|ગણ)", re.I)
_PE_NUMBER = re.compile(r"(?<![\d.,₹])(\d+\.\d+)(?!\s*%|\d)")
_SENTENCE = re.compile(r"(?<=[.।])(?<!\bp\.)\s+")


def drop_old_price(ai: dict[str, Any], profile: dict[str, Any]) -> None:
    """Removes sentences that still quote the P/E on a few months' profit made up to a year (`pe_annualised`),
    from texts written before the full-year one: "26x, cheaper than its rivals" for a share at 80."""
    old, new = profile.get("pe_annualised"), profile.get("pe_post")
    if not old:
        return

    def quotes(text: str, value: Any) -> bool:
        found = _TIMES.findall(text) + (_PE_NUMBER.findall(text) if "P/E" in text else [])
        return bool(value) and any(abs(float(n) - value) <= 0.07 for n in found)

    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [c for v in value if (c := clean(v)) or not v]
        if not isinstance(value, str) or not quotes(value, old) or quotes(value, new):
            return value
        return " ".join(s for s in _SENTENCE.split(value) if not quotes(s, old))

    for lang in LANGS:
        if lang in ai:
            ai[lang] = clean(ai[lang])


def wrong_units(result: dict[str, Any], facts: dict[str, Any]) -> list[str]:
    """Amounts written in Cr that the sources do not give in Cr (a document's Rs million is 10x less)."""
    base = {k: v for k, v in facts.items() if k != "prospectus_excerpt"}
    known = _numbers(json.dumps(base, ensure_ascii=False))
    known |= {n for m in _CRORE.findall(facts.get("prospectus_excerpt", "")) for n in _numbers(m)}
    said = _CRORE.findall(json.dumps({lang: result.get(lang) for lang in LANGS}, ensure_ascii=False))
    return [m for m in said for n in _numbers(m) if not any(abs(n - k) <= max(0.51, 0.01 * k) for k in known)]


def wrong_millions(result: dict[str, Any], facts: dict[str, Any]) -> list[str]:
    """Amounts the sources give in Cr but the answer calls million (10x too small)."""
    base = {k: v for k, v in facts.items() if k != "prospectus_excerpt"}
    in_cr, in_doc = _numbers(json.dumps(base, ensure_ascii=False)), _numbers(facts.get("prospectus_excerpt", ""))
    near = lambda n, known: any(abs(n - k) <= max(0.51, 0.001 * k) for k in known)  # noqa: E731
    said = [m[1] for m in _MILLION.findall(json.dumps({lang: result.get(lang) for lang in LANGS}, ensure_ascii=False))]
    return [m for m in said for n in _numbers(m) if near(n, in_cr) and not near(n, in_doc)]


def millions_to_crore(value: Any) -> Any:
    """₹7,500 million -> ₹750 Cr everywhere in a checked answer: Indian readers think in crores."""
    if isinstance(value, dict):
        return {k: millions_to_crore(v) for k, v in value.items()}
    if isinstance(value, list):
        return [millions_to_crore(v) for v in value]
    if not isinstance(value, str):
        return value

    def swap(m: re.Match[str]) -> str:
        crore = float(m.group(2).replace(",", "")) / 10
        return f"{m.group(1)}{crore:,.0f} Cr" if crore >= 100 else f"{m.group(1)}{crore:,.2f}".rstrip("0").rstrip(".") + " Cr"

    # Accounts write a loss as ₹(2,483.60) million.
    return _MILLION.sub(swap, re.sub(r"₹\s*\(([\d,.]+)\)(?=\s*(?:million|mn|Cr)\b)", r"-₹\1", value))


def problems(result: dict[str, Any], facts: dict[str, Any]) -> list[str]:
    """Reasons an answer must not be published."""
    out = []
    if bad := violations(result):
        out.append(f"advice wording {bad[:3]}")
    if made_up := invented_numbers(result, facts):
        out.append(f"numbers not in the facts {made_up[:3]}")
    if units := wrong_units(result, facts):
        out.append(f"amounts not given in Cr {units[:3]}")
    if small := wrong_millions(result, facts):
        out.append(f"amounts given in Cr but written as million {small[:3]}")
    if odd := _FOREIGN.findall(json.dumps({lang: result.get(lang) for lang in LANGS}, ensure_ascii=False)):
        out.append(f"letters from another language {''.join(odd[:8])}")
    missing_bl = [
        lang for lang in LANGS
        if not isinstance(result.get(lang), dict) or not str((result.get(lang) or {}).get("bottom_line") or "").strip()
    ]
    if missing_bl:
        out.append(f"missing non-empty bottom_line in {', '.join(missing_bl)}")
    return out


def thin(result: dict[str, Any]) -> list[str]:
    """Publishable, but worth asking for once more."""
    notes: list[str] = []
    en = result.get("en") or {}
    if len(en.get("risks") or []) < 3 and en.get("long_term_concerns"):
        notes.append("fewer than 3 risks although long_term_concerns lists more: move the most serious into risks")
    return notes

