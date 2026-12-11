"""Automatic review of every published AI analysis (runs each pipeline run, result in status.json).

The guards in ai_writer stop advice words and invented numbers before publishing. This report finds
weaker answers that still got through, so prompt changes can be judged on real output:
points without a page number, "hard to copy" points that every company could claim, and
translations that dropped points.
"""

from __future__ import annotations

import re
from typing import Any

_PAGE = re.compile(r"(?:\(|,\s*)p+\.\s*\d")
GENERIC_MOAT = re.compile(
    r"\b(employ(?:s|ees?)?|headcount|workforce|brand portfolio|portfolio of brands|integrated (business )?model|"
    r"diversified|experienced (management|team|promoters)|relationships?|quality (focus|products)|"
    r"customer[- ]centric|wide range|strong presence)\b",
    re.I,
)
_LISTS = ("hidden_points", "moat", "long_term_positives", "long_term_concerns", "strengths", "risks")


def quality_issues(ai: dict[str, Any]) -> list[str]:
    en = ai.get("en") or {}
    issues: list[str] = []
    if not en.get("summary"):
        issues.append("no English summary")
    if not en.get("bottom_line"):
        issues.append("no English bottom_line")
    for point in en.get("hidden_points") or []:
        if not _PAGE.search(point):
            issues.append(f"hidden point without page: {point[:60]}")
    for point in en.get("moat") or []:
        if not _PAGE.search(point):
            issues.append(f"hard-to-copy point without page: {point[:60]}")
        if GENERIC_MOAT.search(point):
            issues.append(f"hard-to-copy point looks generic: {point[:60]}")
    for lang in ("hi", "gu"):
        other = ai.get(lang) or {}
        if not other.get("summary"):
            issues.append(f"no {lang} summary")
            continue
        if not other.get("bottom_line"):
            issues.append(f"no {lang} bottom_line")
        for key in _LISTS:
            if len(other.get(key) or []) != len(en.get(key) or []):
                issues.append(f"{lang} {key}: {len(other.get(key) or [])} points, English has {len(en.get(key) or [])}")
    return issues


def quality_report(ipos: list[dict[str, Any]], listed_items: dict[str, Any]) -> dict[str, Any]:
    analyses = [(i.get("id"), i["ai"]) for i in ipos if i.get("ai")]
    analyses += [(k, v["ai"]) for k, v in listed_items.items() if v.get("ai")]
    issues = {str(k): found for k, ai in analyses if (found := quality_issues(ai))}
    return {"checked": len(analyses), "clean": len(analyses) - len(issues), "issues": issues}
