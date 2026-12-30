"""Grounded IPO explainers written by an LLM in the pipeline (never on the phone).

Delegates prompt generation, SEBI/grounding guardrails, and HTTP provider retries
to single-responsibility submodules while preserving public & test-patch exports.
"""

from __future__ import annotations

import copy
import re
import time
from datetime import datetime
from typing import Any, Callable

from .ai_guardrails import (
    BANNED,
    clean_study,
    drop_old_price,
    drop_unproven,
    excerpt_pages,
    invented_numbers,
    millions_to_crore,
    problems,
    thin,
    violations,
    wrong_units,
)
from .ai_prompts import (
    AI_BUDGET_S,
    GROQ_EXCERPT_CHARS,
    LANGS,
    MAX_CALLS_PER_RUN,
    MODEL,
    SCHEMA,
    STUDY,
    SYSTEM,
    Caller,
    ai_facts,
    facts_hash,
)
from .ai_providers import (
    _post_json,
    claude_caller,
    free_caller as _impl_free_caller,
    gemini_caller as _impl_gemini_caller,
    groq_caller as _impl_groq_caller,
    pick_gemini_model,
    pick_groq_model,
)

__all__ = [
    "MODEL",
    "MAX_CALLS_PER_RUN",
    "GROQ_EXCERPT_CHARS",
    "AI_BUDGET_S",
    "LANGS",
    "BANNED",
    "STUDY",
    "SCHEMA",
    "SYSTEM",
    "Caller",
    "ai_facts",
    "facts_hash",
    "violations",
    "invented_numbers",
    "clean_study",
    "wrong_units",
    "problems",
    "thin",
    "pick_gemini_model",
    "pick_groq_model",
    "gemini_caller",
    "groq_caller",
    "free_caller",
    "claude_caller",
    "can_analyse",
    "write_ai_summaries",
    "prove_published",
]


def gemini_caller(blocked: dict[str, str] | None = None) -> Caller | None:
    return _impl_gemini_caller(post_json_fn=_post_json, blocked=blocked)


def groq_caller(sleep_fn: Callable[[float], None] = time.sleep) -> Caller | None:
    return _impl_groq_caller(post_json_fn=_post_json, sleep_fn=sleep_fn)


def free_caller(blocked: dict[str, str] | None = None) -> Caller | None:
    return _impl_free_caller(
        gemini_factory=lambda: gemini_caller(blocked),
        groq_factory=groq_caller,
        claude_factory=claude_caller,
    )


DRAFT_RETRY_H = 5  # hours before a draft is tried again
DRAFT_RETRY_SOON_H = 2  # when Gemini was only busy
DRAFT_TRIES = 6  # then once a day: an IPO's text is written days before it opens, when nobody can apply yet
_MAIN_MODEL = re.compile(r"gemini-[\d.]+-flash|claude-.*")


def can_analyse(ipo: dict[str, Any]) -> bool:
    """There is something to write from: the company's description, or its offer document, already read once."""
    return bool((ipo.get("profile") or {}).get("about")) or "facts" in (ipo.get("prospectus") or {})


def _is_draft(model: str, has_document: bool, read_document: bool) -> bool:
    """Written by a backup model, or without the offer document that exists: publish it, but try for better."""
    return not _MAIN_MODEL.fullmatch(model) or (has_document and not read_document)


def _retry_draft(ai: dict[str, Any], ts: str, main_blocked: bool) -> bool:
    if not ai.get("draft") or main_blocked:  # no quota: another try would only give another draft
        return False
    if ai.get("why") == "daily_limit":  # the quota is back
        return True
    try:
        hours = (datetime.fromisoformat(ts) - datetime.fromisoformat(ai.get("tried_at") or ai["generated_at"])).total_seconds() / 3600
    except (KeyError, ValueError):
        return False
    if ai.get("tries", 1) >= DRAFT_TRIES:
        return hours >= 24
    return hours >= (DRAFT_RETRY_SOON_H if ai.get("why") in ("busy", "minute_limit", "slow") else DRAFT_RETRY_H)


def main_model_blocked(blocked: dict[str, str] | None, ts: str) -> bool:
    """The best model is out of daily quota on every key."""
    return any(until > ts and _MAIN_MODEL.fullmatch(m) for m, until in (blocked or {}).items())


def drafts_to_rewrite(ipos: list[dict[str, Any]], ts: str, blocked: dict[str, str] | None) -> int:
    """First versions the best model could improve right now, of IPOs people can still apply for."""
    return sum(i.get("status") in ("open", "upcoming") and _retry_draft(i.get("ai") or {}, ts, main_model_blocked(blocked, ts))
               for i in ipos)


def write_ai_summaries(
    ipos: list[dict[str, Any]],
    previous_by_id: dict[str, dict[str, Any]],
    ts: str,
    caller: Caller | None = None,
    max_calls: int = MAX_CALLS_PER_RUN,
    excerpt_loader: Callable[[dict[str, Any]], str] | None = None,
    budget_s: float = AI_BUDGET_S,
    blocked: dict[str, str] | None = None,
) -> list[str]:
    """Attaches ipo["ai"]; reuses the previous summary while facts are unchanged. Returns warnings.

    `blocked`: Gemini models out of daily quota, and until when (shared with the caller, which adds to it).
    """
    warnings: list[str] = []
    calls = 0
    started = time.monotonic()

    def main_blocked() -> bool:
        return main_model_blocked(blocked, ts)

    # IPOs people can still apply for come first: those without an analysis, then open ones (soonest close
    # first), then upcoming. The rest get what is left.
    order = {"open": 0, "upcoming": 1, "allotment_pending": 2}

    def turn(i: dict[str, Any]) -> tuple[Any, ...]:
        rank = order.get(i.get("status", ""), 3)
        missing = rank < 2 and not (previous_by_id.get(i["id"]) or {}).get("ai")
        return (not missing, rank, (i.get("dates") or {}).get("close") or "9999")

    for ipo in sorted(ipos, key=turn):
        if ipo.get("data_origin") == "sample":
            continue
        facts = ai_facts(ipo)
        digest = facts_hash(facts)
        prev = (previous_by_id.get(ipo["id"]) or {}).get("ai")
        same_facts = bool(prev) and prev.get("facts_hash") == digest
        can_apply = ipo.get("status") in ("open", "upcoming")
        if same_facts and (caller is None or not can_apply or not _retry_draft(prev, ts, main_blocked())):
            ipo["ai"] = prev
            continue
        out_of_time = time.monotonic() - started > budget_s
        if caller is None or calls >= max_calls or out_of_time or ipo.get("status") == "listed" or not can_analyse(ipo):
            if prev:
                ipo["ai"] = prev
            continue
        call_facts = facts
        if excerpt_loader and facts.get("prospectus_pdf"):
            try:
                if excerpt := excerpt_loader(ipo):
                    # Opening the document may also have filled its tables: use them now, not in a second rewrite.
                    facts = ai_facts(ipo)
                    digest = facts_hash(facts)
                    same_facts = bool(prev) and prev.get("facts_hash") == digest
                    call_facts = {**facts, "prospectus_excerpt": excerpt}
            except Exception as exc:
                warnings.append(f"AI {ipo['id']}: prospectus not read: {type(exc).__name__}: {exc}"[:200])
        if "about" not in facts and "prospectus_excerpt" not in call_facts:  # nothing to write from this time
            if prev:
                ipo["ai"] = prev
            continue
        if same_facts and not prev.get("draft"):
            ipo["ai"] = prev
            continue
        if same_facts and "prospectus_excerpt" not in call_facts and _MAIN_MODEL.fullmatch(prev.get("model", "")):
            # The best model already wrote from these facts; only the document could make it better.
            ipo["ai"] = {**prev, "tried_at": ts, "why": ""}
            continue
        calls += 1
        try:
            result = caller(call_facts)
        except Exception as exc:
            warnings.append(f"AI {ipo['id']}: {type(exc).__name__}: {exc}"[:400])
            result = None
        why = "daily_limit" if main_blocked() else (result or {}).get("_why", "")
        if same_facts:  # a draft: counted even if this try fails, except when there was no quota to try with
            prev = {**prev, "tries": prev.get("tries", 1) + (why != "daily_limit"), "tried_at": ts, "why": why}
        if result:
            clean_study(result, call_facts)
        if not result:
            if prev:
                ipo["ai"] = prev
            continue
        bad = problems(result, call_facts)
        if (redo := bad + thin(result)) and time.monotonic() - started <= budget_s:
            try:
                second = caller({**call_facts, "fix_these_problems_from_your_last_answer": redo})
            except Exception:
                second = None
            if second:
                clean_study(second, call_facts)
                second_bad = problems(second, call_facts)
                if bad or not second_bad:
                    result, bad = second, second_bad
        model = result.get("_model", MODEL)
        if bad:
            warnings.append(f"AI {ipo['id']}: dropped ({model}), {'; '.join(bad)}")
            if prev:
                ipo["ai"] = prev
            continue
        read_document = "prospectus_excerpt" in call_facts
        draft = _is_draft(model, bool(facts.get("prospectus_pdf")), read_document)
        knows_less = prev and prev.get("read_document") and not read_document
        weaker = prev and "gemini" in prev.get("model", "") and "gemini" not in model
        if same_facts and draft and (knows_less or weaker):
            ipo["ai"] = prev
            continue
        proof = drop_unproven(result, excerpt_pages(call_facts["prospectus_excerpt"]), facts) if read_document else None
        ipo["ai"] = {
            **{lang: millions_to_crore(result[lang]) for lang in LANGS},
            "model": model,
            "generated_at": ts,
            "facts_hash": digest,
            "read_document": read_document,
            **({"proof": proof} if proof else {}),
            **({"draft": True, "why": why, "tries": prev["tries"] if same_facts else 1} if draft else {}),
        }
        ipo.setdefault("sources", {})["ai"] = {
            "name": f"AI summary ({model}) of the sources above",
            "official": False,
            "at": ts,
        }
    for ipo in ipos:
        if ipo.get("ai"):
            drop_old_price(ipo["ai"], ipo.get("profile") or {})
    return warnings


def prove_published(
    ipos: list[dict[str, Any]], load_pages: Callable[[dict[str, Any]], list[str]], deadline: float, per_run: int = 3
) -> list[str]:
    """Checks analyses written before drop_unproven existed, once each, against the whole offer document."""
    order = ("open", "upcoming", "allotment_pending", "allotment_out")
    todo = [i for i in ipos if i.get("status") in order and (i.get("prospectus") or {}).get("pdf")
            and (i.get("ai") or {}).get("read_document") and "proof" not in i["ai"]]
    warnings: list[str] = []
    for ipo in sorted(todo, key=lambda i: order.index(i["status"]))[:per_run]:
        if time.monotonic() > deadline:
            break
        try:
            if pages := load_pages(ipo):
                ai = copy.deepcopy(ipo["ai"])
                ai["proof"] = drop_unproven(ai, dict(enumerate(pages, 1)), ai_facts(ipo))
                ipo["ai"] = ai
        except Exception as exc:  # one bad PDF must not stop the run
            warnings.append(f"AI proof {ipo['id']}: {type(exc).__name__}: {exc}"[:200])
    return warnings
