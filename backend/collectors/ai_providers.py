"""LLM provider selection, transient retry with backoff, and per-run circuit breaking."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .ai_prompts import Caller, GROQ_EXCERPT_CHARS, LANGS, MODEL, SCHEMA, SYSTEM

PostJsonFn = Callable[..., Any]
GROQ_FALLBACK_EXCERPT_CHARS = 9_000
GEMINI_TIMEOUT_S = 120  # a whole RHP excerpt in, three languages out


class GeminiDown(RuntimeError):
    """No Gemini model answered. `why`: daily_limit, minute_limit, busy, slow, incomplete or error."""

    def __init__(self, why: str, detail: object):
        super().__init__(f"{why}: {detail}")
        self.why = why


def failure_reason(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 429:
            return "daily_limit" if "PerDay" in str(exc.msg) else "minute_limit"
        return "busy" if exc.code >= 500 else "error"
    if isinstance(exc, TimeoutError) or "timed out" in str(exc):
        return "slow"
    return "incomplete" if isinstance(exc, ValueError) else "error"


def next_gemini_reset(now: datetime) -> str:
    """Google starts a new day's quota at midnight Pacific time (1:30 PM in India, 12:30 PM in summer)."""
    day = now.astimezone(ZoneInfo("America/Los_Angeles")).date() + timedelta(days=1)
    midnight = datetime(day.year, day.month, day.day, tzinfo=ZoneInfo("America/Los_Angeles"))
    return midnight.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

_EXCERPT_SIGNAL = re.compile(
    r"\b(market\s*share|order\s*book|capacity|our\s+business|industry\s+overview|cagr|"
    r"our\s+promoter|cost\s+of\s+acquisition|risk\s+factors|litigation|contingent|customers?)\b",
    re.I,
)


def _trim_word_safe(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 0:
        return ""
    cut = text[:limit]
    if text[limit].isspace():
        return cut.rstrip()
    m = re.match(r"^(.*)\s+\S*$", cut, re.S)
    return m.group(1).rstrip() if m else cut.rstrip()


def sample_excerpt_blocks(excerpt: str, limit: int = GROQ_EXCERPT_CHARS) -> str:
    """Balances [page N] excerpt blocks inside `limit` so Business/Market-Share pages aren't starved."""
    if len(excerpt) <= limit or limit <= 0:
        return excerpt[:max(0, limit)]
    blocks = [b.strip() for b in re.split(r"(?=^\[page \d+\]\s*)", excerpt.strip(), flags=re.M) if b.strip()]
    if not any(b.startswith("[page ") for b in blocks):
        return _trim_word_safe(excerpt.strip(), limit)

    scored: list[tuple[int, int]] = []
    for idx, b in enumerate(blocks):
        lower = b.lower()
        hits = len(_EXCERPT_SIGNAL.findall(b))
        bonus = (3 if "market share" in lower else 0) + (2 if "our business" in lower else 0) + (1 if "order book" in lower else 0)
        scored.append((hits + bonus, idx))

    chosen_indices: list[int] = []
    est_used = 0
    for _, idx in sorted(scored, key=lambda item: (-item[0], item[1])):
        block_cost = max(240, min(len(blocks[idx]), 1400))
        if chosen_indices and est_used + block_cost + 2 > limit:
            continue
        chosen_indices.append(idx)
        est_used += block_cost + (2 if len(chosen_indices) > 1 else 0)
        if est_used >= limit:
            break
    chosen_indices.sort()

    selected_chunks: list[str] = []
    used = 0
    for pos, idx in enumerate(chosen_indices):
        remaining_budget = limit - used - (2 if selected_chunks else 0)
        blocks_left = len(chosen_indices) - pos
        share = max(200, remaining_budget // blocks_left) if remaining_budget > 0 else 0
        block = blocks[idx]
        nl = block.find("\n")
        if nl == -1:
            continue
        header, body = block[: nl + 1], block[nl + 1 :].strip()
        avail_body = share - len(header)
        if avail_body <= 40:
            continue
        trimmed_body = _trim_word_safe(body, avail_body)
        if not trimmed_body:
            continue
        piece = f"{header}{trimmed_body}"
        sep = "\n\n" if selected_chunks else ""
        if used + len(sep) + len(piece) > limit:
            continue
        selected_chunks.append(piece)
        used += len(sep) + len(piece)

    return "\n\n".join(selected_chunks) if selected_chunks else _trim_word_safe(excerpt.strip(), limit)


def _post_json(url: str, body: dict[str, Any] | None, headers: dict[str, str], timeout: float = 90) -> Any:
    data = None if body is None else json.dumps(body).encode()
    # Groq's edge refuses Python's default User-Agent with 403.
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json", "User-Agent": "allotly-pipeline/1.0", **headers}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        full = exc.read().decode(errors="replace")
        # Which limit was hit and how long to wait stand far down in Google's answer.
        limits = " ".join(re.findall(r'"(?:quotaId|retryDelay)":\s*"[^"]+"', full))
        detail = f"{full[:300]} {limits}".strip()
        raise urllib.error.HTTPError(exc.url, exc.code, f"{exc.reason}: {detail}", exc.headers, None) from None


def _version(name: str) -> tuple[float, ...]:
    return tuple(float(x) for x in re.findall(r"\d+(?:\.\d+)?", name)[:1]) or (0.0,)


def pick_gemini_model(names: list[str]) -> str | None:
    """Newest plain 'gemini-X-flash' (stable, not lite/preview/image/tts); any flash otherwise."""
    plain = [n for n in names if re.fullmatch(r"gemini-\d+(\.\d+)?-flash", n)]
    if plain:
        return max(plain, key=_version)
    flash = [n for n in names if "flash" in n and not re.search(r"image|tts|audio|live|embed|thinking", n)]
    return max(flash, key=_version) if flash else None


def pick_groq_model(names: list[str]) -> str | None:
    for want in ("gpt-oss-120b", "llama-4", "70b", "qwen"):
        hits = sorted(n for n in names if want in n and "guard" not in n and "whisper" not in n)
        if hits:
            return hits[-1]
    return None


GEMINI_KEY_NAMES = ("GEMINI_API_KEY", "GEMINI_API_KEY1", "GEMINI_API_KEY2", "GEMINI_API_KEY3")


def gemini_keys() -> list[str]:
    """Every Gemini key that is set, each once. Google counts the free quota per project, not per key."""
    return list(dict.fromkeys(k for name in GEMINI_KEY_NAMES if (k := (os.environ.get(name) or "").strip())))


def gemini_caller(
    post_json_fn: PostJsonFn = _post_json,
    sleep_fn: Callable[[float], None] = time.sleep,
    blocked: dict[str, str] | None = None,
    now_fn: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> Caller | None:
    """The best model on every key first, then the smaller model.

    `blocked` (model -> time its daily quota returns) is read, and added to when a daily limit is hit.
    "model" means every key is used up; "model#2" only the second key. The keys themselves never leave here.
    """
    blocked = {} if blocked is None else blocked
    keys = gemini_keys()
    if not keys:
        return None
    base = "https://generativelanguage.googleapis.com/v1beta"
    now = lambda: now_fn().strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    dead: set[int] = set()  # keys Google refuses (deleted, restricted): not asked again this run
    listed: Any = None
    for k, key in enumerate(keys):
        try:
            listed = post_json_fn(f"{base}/models?pageSize=200", None, {"x-goog-api-key": key}, timeout=30)
            break
        except urllib.error.HTTPError as exc:
            if exc.code not in (400, 401, 403) or k == len(keys) - 1:
                raise
            dead.add(k)
    names = [
        m["name"].removeprefix("models/")
        for m in listed.get("models", [])
        if "generateContent" in m.get("supportedGenerationMethods", [])
    ]
    model = pick_gemini_model(names)
    if not model:
        return None
    lite = [n for n in names if re.fullmatch(r"gemini-\d+(\.\d+)?-flash-lite", n)]
    models = [model] + ([max(lite, key=_version)] if lite else [])

    def free_keys(m: str) -> list[int]:
        return [k for k in range(len(keys)) if k not in dead and blocked.get(f"{m}#{k + 1}", "") <= now()]

    if len(keys) > 1:
        for m in models:  # written when there was one key, or before another was added
            if free_keys(m):
                blocked.pop(m, None)

    def call_model(target: str, facts: dict[str, Any], key: str) -> dict[str, Any]:
        headers = {"x-goog-api-key": key}
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(facts, ensure_ascii=False)}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": SCHEMA,
                "temperature": 0.2,
                "maxOutputTokens": 24576,  # three languages
            },
        }
        try:
            out = post_json_fn(f"{base}/models/{target}:generateContent", body, headers, timeout=GEMINI_TIMEOUT_S)
        except urllib.error.HTTPError as exc:
            if exc.code != 400 or "API_KEY" in str(exc.msg):
                raise
            body["generationConfig"].pop("responseJsonSchema")
            body["systemInstruction"]["parts"][0]["text"] += f"\nReturn JSON matching: {json.dumps(SCHEMA)}"
            out = post_json_fn(f"{base}/models/{target}:generateContent", body, headers, timeout=GEMINI_TIMEOUT_S)
        cand = (out.get("candidates") or [{}])[0]
        if cand.get("finishReason") not in (None, "STOP"):
            raise ValueError(f"stopped early: {cand['finishReason']}")
        text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []))
        return {**json.loads(text), "_model": target}

    def call(facts: dict[str, Any]) -> dict[str, Any] | None:
        why, last = "", None  # why the first (best) model did not answer
        for m in models:
            if blocked.get(m, "") > now():
                why = why or "daily_limit"
                continue
            for attempt in (1, 2):
                reason = ""
                for k in free_keys(m):
                    try:
                        return {**call_model(m, facts, keys[k]), **({"_why": why} if why else {})}
                    except Exception as exc:
                        last, this = exc, failure_reason(exc)
                        if isinstance(exc, urllib.error.HTTPError) and exc.code not in (429, 500, 502, 503, 504):
                            if len(keys) == 1 or exc.code not in (400, 401, 403):
                                raise
                            dead.add(k)  # this key is refused: the others may still work
                            continue
                    if this == "daily_limit":
                        blocked[f"{m}#{k + 1}"] = next_gemini_reset(now_fn())
                        reason = reason or this  # a key that is only out of minutes is still worth a wait
                        continue
                    reason = this
                    if this != "minute_limit":
                        break  # the model itself is busy or slow: another key asks the same one
                if not free_keys(m):
                    if len(dead) < len(keys):
                        reason, blocked[m] = "daily_limit", next_gemini_reset(now_fn())
                    break
                if attempt == 2 or reason not in ("minute_limit", "busy"):
                    break
                # A short wait for the best model beats a weaker model's answer.
                asked = re.search(r'retryDelay":\s*"(\d+)', str(last))
                sleep_fn(min(int(asked.group(1)) + 1 if asked else 30, 45) if reason == "minute_limit" else 10)
            why = why or reason
        raise GeminiDown(why, last or "daily quota used up")

    return call


def groq_caller(
    post_json_fn: PostJsonFn = _post_json,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Caller | None:
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        return None
    base = "https://api.groq.com/openai/v1"
    headers = {"Authorization": f"Bearer {key}"}
    model = pick_groq_model([m["id"] for m in post_json_fn(f"{base}/models", None, headers, timeout=30).get("data", [])])
    if not model:
        return None
    shape = json.dumps(SCHEMA)

    def call_once(facts: dict[str, Any]) -> dict[str, Any] | None:
        raw_excerpt = facts.get("prospectus_excerpt", "")

        def send_with_limit(excerpt_limit: int) -> Any:
            trimmed = (
                {**facts, "prospectus_excerpt": sample_excerpt_blocks(raw_excerpt, excerpt_limit)}
                if len(raw_excerpt) > excerpt_limit
                else facts
            )
            body: dict[str, Any] = {
                "model": model,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
                "max_completion_tokens": 6000,
                **({"reasoning_effort": "low"} if "gpt-oss" in model else {}),
                "messages": [
                    {"role": "system", "content": f"{SYSTEM}\nAt most 5 points in every list.\nReturn a JSON object matching this JSON Schema: {shape}"},
                    {"role": "user", "content": json.dumps(trimmed, ensure_ascii=False)},
                ],
            }
            try:
                return post_json_fn(f"{base}/chat/completions", body, headers)
            except urllib.error.HTTPError as exc:
                if exc.code != 400:
                    raise
                body.pop("response_format", None)
                body.pop("max_completion_tokens", None)
                return post_json_fn(f"{base}/chat/completions", body, headers)

        try:
            out = send_with_limit(GROQ_EXCERPT_CHARS)
        except urllib.error.HTTPError as exc:
            if exc.code != 413 or len(raw_excerpt) <= GROQ_FALLBACK_EXCERPT_CHARS:
                raise
            out = send_with_limit(GROQ_FALLBACK_EXCERPT_CHARS)
        choice = out["choices"][0]
        if choice.get("finish_reason") != "stop":
            return None
        text = choice["message"]["content"] or ""
        return {**json.loads(text[text.find("{") : text.rfind("}") + 1]), "_model": model}

    def call(facts: dict[str, Any]) -> dict[str, Any] | None:
        last: Exception | None = None
        for attempt, delay in enumerate((0.0, 2.0, 5.0)):
            if attempt:
                sleep_fn(delay)
            try:
                return call_once(facts)
            except urllib.error.HTTPError as exc:
                if exc.code not in (429, 500, 503):
                    raise
                last = exc
        if last is not None:
            raise last
        return None

    return call


def claude_caller() -> Caller | None:
    """Real Messages API call via the official SDK; None when not configured."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    try:
        import anthropic
    except ImportError:
        return None
    client = anthropic.Anthropic(timeout=90.0, max_retries=2)

    def call(facts: dict[str, Any]) -> dict[str, Any] | None:
        response = client.messages.create(
            model=MODEL,
            max_tokens=8000,
            system=SYSTEM,
            messages=[{"role": "user", "content": json.dumps(facts, ensure_ascii=False)}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        )
        if response.stop_reason != "end_turn":
            return None
        text = next((b.text for b in response.content if b.type == "text"), "")
        return {**json.loads(text), "_model": MODEL}

    return call


def free_caller(
    *,
    gemini_factory: Callable[[], Caller | None] = gemini_caller,
    groq_factory: Callable[[], Caller | None] = groq_caller,
    claude_factory: Callable[[], Caller | None] = claude_caller,
    trip_threshold: int = 3,
) -> Caller | None:
    """Gemini, falling back to Groq/Claude with per-run circuit breaking on repeated provider errors."""
    callers: list[tuple[str, Caller]] = []
    setup_errors: list[str] = []
    for label, make in (("gemini", gemini_factory), ("groq", groq_factory), ("claude", claude_factory)):
        try:
            if c := make():
                callers.append((label, c))
        except Exception as exc:
            setup_errors.append(f"{label} setup: {exc}")
    if not callers:
        return None

    consecutive_failures: dict[str, int] = {name: 0 for name, _ in callers}
    gemini_why = ""

    def call(facts: dict[str, Any]) -> dict[str, Any] | None:
        nonlocal gemini_why
        errors = list(setup_errors)
        for name, c in callers:
            if consecutive_failures[name] >= trip_threshold:
                errors.append(f"{name}: circuit open after {trip_threshold} consecutive failures")
                continue
            try:
                if (result := c(facts)) and all(isinstance(result.get(l), dict) for l in LANGS):
                    consecutive_failures[name] = 0
                    if name != "gemini" and gemini_why:
                        result.setdefault("_why", gemini_why)
                    return result
                consecutive_failures[name] += 1
                errors.append(f"{name}: incomplete answer")
            except Exception as exc:
                consecutive_failures[name] += 1
                if name == "gemini":
                    gemini_why = getattr(exc, "why", "error")
                errors.append(f"{name}: {exc}")
        raise RuntimeError("; ".join(errors))

    return call

