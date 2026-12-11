"""Grounded IPO explainers written by an LLM in the pipeline (never on the phone).

Delegates prompt generation, SEBI/grounding guardrails, and HTTP provider retries
to single-responsibility submodules while preserving public & test-patch exports.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from .ai_guardrails import (
    BANNED,
    clean_study,
    invented_numbers,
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
    "write_ai_summaries",
]


def gemini_caller() -> Caller | None:
    return _impl_gemini_caller(post_json_fn=_post_json)


def groq_caller(sleep_fn: Callable[[float], None] = time.sleep) -> Caller | None:
    return _impl_groq_caller(post_json_fn=_post_json, sleep_fn=sleep_fn)


def free_caller() -> Caller | None:
    return _impl_free_caller(
        gemini_factory=gemini_caller,
        groq_factory=groq_caller,
        claude_factory=claude_caller,
    )


def write_ai_summaries(
    ipos: list[dict[str, Any]],
    previous_by_id: dict[str, dict[str, Any]],
    ts: str,
    caller: Caller | None = None,
    max_calls: int = MAX_CALLS_PER_RUN,
    excerpt_loader: Callable[[dict[str, Any]], str] | None = None,
    budget_s: float = AI_BUDGET_S,
) -> list[str]:
    """Attaches ipo["ai"]; reuses the previous summary while facts are unchanged. Returns warnings."""
    warnings: list[str] = []
    calls = 0
    started = time.monotonic()
    # Open IPOs first (people are deciding now, soonest close first), then upcoming, then the rest.
    order = {"open": 0, "upcoming": 1, "allotment_pending": 2}
    for ipo in sorted(ipos, key=lambda i: (order.get(i.get("status", ""), 3), (i.get("dates") or {}).get("close") or "")):
        if ipo.get("data_origin") == "sample" or not (ipo.get("profile") or {}).get("about"):
            continue
        facts = ai_facts(ipo)
        digest = facts_hash(facts)
        prev = (previous_by_id.get(ipo["id"]) or {}).get("ai")
        if prev and prev.get("facts_hash") == digest:
            ipo["ai"] = prev
            continue
        out_of_time = time.monotonic() - started > budget_s
        if caller is None or calls >= max_calls or out_of_time or ipo.get("status") == "listed":
            if prev:
                ipo["ai"] = prev
            continue
        calls += 1
        call_facts = facts
        if excerpt_loader and facts.get("prospectus_pdf"):
            try:
                if excerpt := excerpt_loader(ipo):
                    call_facts = {**facts, "prospectus_excerpt": excerpt}
            except Exception as exc:
                warnings.append(f"AI {ipo['id']}: prospectus not read: {type(exc).__name__}: {exc}"[:200])
        try:
            result = caller(call_facts)
        except Exception as exc:
            warnings.append(f"AI {ipo['id']}: {type(exc).__name__}: {exc}"[:200])
            result = None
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
        ipo["ai"] = {
            **{lang: result[lang] for lang in LANGS},
            "model": model,
            "generated_at": ts,
            "facts_hash": digest,
        }
        ipo.setdefault("sources", {})["ai"] = {
            "name": f"AI summary ({model}) of the sources above",
            "official": False,
            "at": ts,
        }
    return warnings
