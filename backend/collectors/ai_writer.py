"""Grounded IPO explainers written by an LLM in the pipeline (never on the phone).

* Free tiers: Gemini first, Groq if Gemini fails (GEMINI_API_KEY / GROQ_API_KEY; Claude if
  ANTHROPIC_API_KEY is set instead). One call per IPO, stored in ipos.json, read by every phone.
* The model explains our rule-based analyst checklist (collectors/ipo_checks.py); every number it
  writes must already be in the facts, or the answer is dropped.

* Input is only facts we already publish (exchange data + the company profile); the model is
  told to use nothing else. Live numbers (GMP, subscription) are left out on purpose: they
  change every run and the app shows them separately with their own Unofficial/Official tags.
* A summary is regenerated only when those stable facts change (sha256 of the facts), so a
  normal run makes no API calls at all.
* Output is structured JSON in English, Hindi and Gujarati, then checked against the same
  no-advice word list the app uses. Anything that fails is dropped, never published.
* Runs only when ANTHROPIC_API_KEY is set and the `anthropic` package is installed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from collectors.ipo_checks import analyst_checks

MODEL = "claude-haiku-5-5"
MAX_CALLS_PER_RUN = 4
GROQ_EXCERPT_CHARS = 9_000
AI_BUDGET_S = 200  # no new AI call starts after this (leaves time for listed IPOs); the rest wait
LANGS = ("en", "hi", "gu")

# Mirrors AiGuardrailsPipeline.bannedPhraseRegex in the app.
BANNED = re.compile(
    r"(\b(buy|sell|apply|avoid|guaranteed|sure\s*shot|must\s*apply|hold\s*long\s*term|subscribe\s+to\s+this|book\s*profits?|exit\s*now)\b|"
    r"खरीदें|बेचें|अप्लाई\s*करें|बचें|गारंटीड|(?:गारंटी|पक्का|पक्की)\s*(?:रिटर्न|मुनाफा|मुनाफ़ा|लाभ|कमाई)|ज़रूर\s*लगाएं|"
    r"ખરીદો|વેચો|અરજી\s*કરો|ટાળો|ગેરંટીડ|(?:ગેરંટી|ચોક્કસ|પાક્કો|પાક્કું)\s*(?:રિટર્ન|નફો|વળતર|લાભ|કમાણી)|જરૂર\s*લગાવો)",
    re.IGNORECASE,
)

# What experienced investors look at in the business itself (the numbers they also check, such as anchor
# investors, QIB bids and past growth, come from data, not from the AI).
STUDY = ("product", "demand", "market_share", "future_growth", "promoters")
_STUDY_CITED = ("demand", "market_share", "future_growth")  # easy to make up: a page number or nothing

_LANG_SCHEMA = {
    "type": "object",
    "properties": {
        "bottom_line": {"type": "string"},
        "summary": {"type": "string"},
        "business": {"type": "string"},
        "strengths": {"type": "array", "items": {"type": "string"}},
        "risks": {"type": "array", "items": {"type": "string"}},
        "beginner_note": {"type": "string"},
        "hidden_points": {"type": "array", "items": {"type": "string"}},
        "moat": {"type": "array", "items": {"type": "string"}},
        "long_term_positives": {"type": "array", "items": {"type": "string"}},
        "long_term_concerns": {"type": "array", "items": {"type": "string"}},
        "study": {
            "type": "object",
            "properties": {k: {"type": "string"} for k in STUDY},
            "required": list(STUDY),
            "additionalProperties": False,
        },
    },
    "required": ["bottom_line", "summary", "business", "strengths", "risks", "beginner_note", "hidden_points", "moat",
                 "long_term_positives", "long_term_concerns", "study"],
    "additionalProperties": False,
}
SCHEMA = {
    "type": "object",
    "properties": {lang: _LANG_SCHEMA for lang in LANGS},
    "required": list(LANGS),
    "additionalProperties": False,
}

SYSTEM = (
    "You write neutral, factual explainers of Indian IPOs for retail investors in a tracking app, the way a "
    "SEBI-registered research analyst reads an RHP: where the money goes (fresh issue vs offer for sale), "
    "growth and its consistency, a profit jump just before the IPO, borrowing, return on equity, margins, the "
    "P/E being paid, promoter holding, and SME liquidity. The facts include 'analyst_checks' already computed "
    "from the numbers: base strengths on checks tagged strong and risks on checks tagged watch, in plain words. "
    "Use only the facts in the user's JSON; if something is not in the facts, do not mention it. "
    "Never recommend an action: no buy, sell, apply, avoid, subscribe, hold, and no guarantees or "
    "predictions of listing gains. Describe trade-offs instead. Keep numbers exactly as given, with "
    "units (₹ Cr, %, x); offer documents often use ₹ million, so write million there, never Cr. Never write a number that is not in the facts; do not calculate new ones. "
    "Write plain, short sentences a first-time investor understands. Reply with JSON only.\n"
    "For each language (en = English, hi = Hindi in Devanagari, gu = Gujarati in Gujarati script):\n"
    "- bottom_line: the first thing the reader sees. 2 short sentences that weigh this IPO: 'The main attraction "
    "is ...' with its strongest number, then 'The main worry is ...' with the number behind it. Specific to "
    "this company; someone who reads nothing else must learn what matters most. No verdict.\n"
    "- summary: 2 sentences on what the issue is (size, fresh issue vs offer for sale if given, price band).\n"
    "- business: 2-3 sentences on what the company does.\n"
    "- strengths and risks are shown as 'Points in favour' and 'Points against', side by side. Order each by "
    "how much it should matter to someone deciding today, most important first. Each point: the fact with its "
    "number, then in a few words why it matters (e.g. 'so one bad season there hits most of the income'). "
    "One idea per point, at least 3 in each when the facts allow. Never call a number high or low unless its "
    "check says so: a check tagged info is neither a strength nor a risk.\n"
    "- strengths: up to 4 points from the facts or the excerpt.\n"
    "- risks: up to 4 points, the most serious anywhere in the facts or the excerpt, even if also listed under "
    "hidden_points or long_term_concerns. Most of the income from one plant, customer or country, and large court "
    "or tax cases, come before price or offer-for-sale points. (E.g. offer-for-sale only, high P/E, "
    "one customer, plant or country bringing most of the income, large court or tax cases, "
    "falling profit, high borrowing, SME liquidity, promoter holding dropping); never invent risks.\n"
    "- beginner_note: 1-2 sentences explaining one term from these facts (e.g. P/E, OFS, lot size).\n"
    "- hidden_points: only if 'prospectus_excerpt' is given (text from the offer document, marked [page N]); "
    "else an empty list. Up to 6 facts a first-time investor would miss, each one short sentence ending with "
    "its page as (p. N): dependence on a few customers, suppliers, products or one country; what promoters "
    "paid per share (weighted average cost of acquisition) against the issue price; counts and amounts of "
    "outstanding court, tax or regulatory cases; auditor remarks; related-party dealings; contingent "
    "liabilities; fresh money used mainly to repay loans or for general purposes. Use the excerpt's own "
    "numbers only and no adjectives such as huge or alarming.\n"
    "Many investors only chase the listing gain and judge by profit alone; a business can have weak recent "
    "numbers yet be hard to copy (own chips or software, patents, defence approvals), or strong numbers yet "
    "be easy to replace. Show both sides so the reader can judge for themselves:\n"
    "- moat: up to 4 points, from the excerpt only, on what is hard for others to copy: technology or products "
    "the company designs or makes in-house, patents, certifications or government/defence approvals, market "
    "share or 'only/first' claims (write 'the company says'), long contracts, order book, entry barriers. "
    "Not a moat: dependence on one plant, customer or country (that is a risk), headcount, number of brands or outlets, an 'integrated' or 'diversified' model, experienced "
    "management, good relationships, quality focus or any claim every company makes. "
    "Each ends (p. N). Empty if the excerpt shows nothing.\n"
    "- long_term_positives: up to 4 facts that matter beyond listing day: industry growth, order book, "
    "capacity or product pipeline, fresh money used for growth, valuation against listed peers if given.\n"
    "- long_term_concerns: up to 4 facts that could hurt over years: falling revenue or profit, dependence on "
    "few customers or one market, competition, cash burn, valuation above peers, promoters selling.\n"
    "- study: what an experienced investor asks about the business. Each is 1-2 short sentences, or an empty "
    "string when the facts and excerpt do not say: an empty string is right far more often than a guess. "
    "Text from the excerpt ends with its page as (p. N), where N is always the number in the [page N] marker "
    "above that text.\n"
    "  product: the main products or services, who pays for them, and each one's share of income if given.\n"
    "  demand: evidence that customers want this company's products: order book, sales volumes, capacity use, "
    "repeat customers, or how fast its own industry sells. Not clinical studies. Must cite (p. N).\n"
    "  market_share: the company's own share or rank in its market, in which market and year, and who says so "
    "(the report named in the document, or 'the company says'). The size of the market is not market share. "
    "Must cite (p. N); empty unless the excerpt states it.\n"
    "  future_growth: the company's stated plans first (new capacity, products, markets), then the growth "
    "forecast of its own industry. Never GDP, population or the world economy. Worded as plans or forecasts, never as certain. Must cite (p. N).\n"
    "  promoters: who they are, years of experience, holding before and after the issue, and any court, "
    "regulatory or tax case against them. Facts only; never call their reputation good or bad.\n"
    "Positives and concerns use the facts or the excerpt (cite (p. N) for the excerpt). Never say whether to "
    "hold, keep, exit or book profit. Never use the words buy or sell, not even for facts: write 'offer for "
    "sale', 'selling shareholders' or 'purchased' instead."
)

Caller = Callable[[dict[str, Any]], dict[str, Any] | None]


def ai_facts(ipo: dict[str, Any]) -> dict[str, Any]:
    """Stable, grounded facts only (no GMP/subscription: those change every run)."""
    profile = ipo.get("profile") or {}
    facts = {
        "name": ipo.get("name"),
        "category": ipo.get("category"),
        "price_band_inr": [ipo.get("price_min"), ipo.get("price_max")] if ipo.get("price_max") else None,
        "lot_size": ipo.get("lot_size") or None,
        "issue_size_cr": ipo.get("issue_size_cr"),
        "fresh_issue_pct": ipo.get("fresh_issue_pct"),
        "offer_for_sale_cr": ipo.get("ofs_cr") or profile.get("ofs_cr"),
        "fresh_issue_cr": profile.get("fresh_issue_cr"),
        "listing_exchanges": ipo.get("listing_exchanges") or profile.get("listing_at"),
        # The excerpt itself is added only when calling the model; its link makes a new
        # offer document trigger one rewrite.
        "prospectus_pdf": (ipo.get("prospectus") or {}).get("pdf"),
        "rhp_tables": (ipo.get("prospectus") or {}).get("facts") or None,
        "analysis_version": 6,  # bump to rewrite every analysis after a prompt change
    }
    for key in (
        "sector", "incorporated", "about", "strengths", "financials", "kpis", "pe_pre", "pe_post",
        "promoter_holding_pre", "promoter_holding_post", "market_cap_cr", "lead_managers",
    ):
        if profile.get(key) not in (None, "", [], {}):
            facts[key] = profile[key]
    if not facts.get("promoter_holding_post"):  # the source writes 0 when it does not know
        facts.pop("promoter_holding_post", None)
    if facts.get("kpis"):  # can be for a quarter; the checks have the full-year ratios, so one number each
        facts["kpis"] = {k: v for k, v in facts["kpis"].items() if not re.search(r"debt|roe|return on", k, re.I)}
    facts["analyst_checks"] = [f"[{c['tone']}] {c['text']}" for c in analyst_checks(ipo)]
    return {k: v for k, v in facts.items() if v not in (None, "", [], {})}


def facts_hash(facts: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(facts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def violations(result: dict[str, Any]) -> list[str]:
    found = []
    for lang in LANGS:
        block = result.get(lang) or {}
        texts = [block.get("bottom_line", ""), block.get("summary", ""), block.get("business", ""), block.get("beginner_note", "")]
        texts += [t for k in ("strengths", "risks", "hidden_points", "moat", "long_term_positives",
                              "long_term_concerns") for t in block.get(k, [])]
        texts += (block.get("study") or {}).values()
        for text in texts:
            if m := BANNED.search(str(text)):
                found.append(f"{lang}: '{m.group(0)}'")
    return found


_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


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
        texts = [block.get("bottom_line", ""), block.get("summary", ""), block.get("business", ""), block.get("beginner_note", "")]
        texts += [t for k in ("strengths", "risks", "hidden_points", "moat", "long_term_positives",
                              "long_term_concerns") for t in block.get(k, [])]
        bad += [n for t in texts for n in _numbers(str(t)) if not ok(n)]
    return bad


_CITED = re.compile(r"\((?:p+|pages?|पृ|पेज|પૃ|પેજ)\.?\s*([\d,\s\-–&and]+)\)", re.I)


_POINTS = ("strengths", "risks", "hidden_points", "moat", "long_term_positives", "long_term_concerns")


def _drop_advice(result: dict[str, Any]) -> None:
    """Removes a single point with advice wording, in every language, instead of losing the whole answer.

    Often it is only a fact ("shareholders sell their shares"). The main texts are not touched: advice
    there still rejects the answer.
    """
    blocks = [b for lang in LANGS if isinstance(b := result.get(lang), dict)]
    for key in _POINTS:
        lists = [b[key] for b in blocks if isinstance(b.get(key), list)]
        if len({len(x) for x in lists}) == 1:  # translations line up
            bad = {i for x in lists for i, t in enumerate(x) if BANNED.search(str(t))}
            for x in lists:
                x[:] = [t for i, t in enumerate(x) if i not in bad]
    if any(BANNED.search(str(b.get("beginner_note", ""))) for b in blocks):
        for b in blocks:
            b["beginner_note"] = ""


def clean_study(result: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    """Keeps a study answer only if every number in it is on the page it cites (or in our own facts).

    Dropping one answer leaves the rest of the analysis intact; the app then says it was not found.
    """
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
    for lang in LANGS:  # English first: an answer dropped there is dropped in every language
        block = result.get(lang)
        if not isinstance(block, dict):
            continue
        study = block.get("study") if isinstance(block.get("study"), dict) else {}
        kept = {k: t for k in STUDY if isinstance(t := study.get(k), str) and (t := t.strip())
                and not BANNED.search(t) and supported(k, t)}
        block["study"] = kept if english is None else {k: t for k, t in kept.items() if k in english}
        english = kept if english is None else english
    return result


_CRORE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:Cr\b|crore|करोड़|करोड|કરોડ)", re.I)


def wrong_units(result: dict[str, Any], facts: dict[str, Any]) -> list[str]:
    """Amounts written in Cr that the sources do not give in Cr (a document's ₹ million is 10 times less)."""
    base = {k: v for k, v in facts.items() if k != "prospectus_excerpt"}
    known = _numbers(json.dumps(base, ensure_ascii=False))
    known |= {n for m in _CRORE.findall(facts.get("prospectus_excerpt", "")) for n in _numbers(m)}
    said = _CRORE.findall(json.dumps({lang: result.get(lang) for lang in LANGS}, ensure_ascii=False))
    return [m for m in said for n in _numbers(m) if not any(abs(n - k) <= max(0.51, 0.01 * k) for k in known)]


def problems(result: dict[str, Any], facts: dict[str, Any]) -> list[str]:
    """Reasons an answer must not be published."""
    out = []
    if bad := violations(result):
        out.append(f"advice wording {bad[:3]}")
    if made_up := invented_numbers(result, facts):
        out.append(f"numbers not in the facts {made_up[:3]}")
    if units := wrong_units(result, facts):
        out.append(f"amounts not given in Cr {units[:3]}")
    return out


def thin(result: dict[str, Any]) -> list[str]:
    """Publishable, but worth asking for once more."""
    en = result.get("en") or {}
    if len(en.get("risks") or []) < 3 and en.get("long_term_concerns"):
        return ["fewer than 3 risks although long_term_concerns lists more: move the most serious into risks"]
    return []


def _post_json(url: str, body: dict[str, Any] | None, headers: dict[str, str], timeout: float = 90) -> Any:
    data = None if body is None else json.dumps(body).encode()
    # Groq's edge refuses Python's default User-Agent with 403.
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json", "User-Agent": "allotly-pipeline/1.0", **headers}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:  # keep the provider's reason (e.g. Groq json_validate_failed)
        detail = exc.read().decode(errors="replace")[:300]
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


def gemini_caller() -> Caller | None:
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        return None
    base = "https://generativelanguage.googleapis.com/v1beta"
    headers = {"x-goog-api-key": key}
    listed = _post_json(f"{base}/models?pageSize=200", None, headers, timeout=30)
    names = [
        m["name"].removeprefix("models/")
        for m in listed.get("models", [])
        if "generateContent" in m.get("supportedGenerationMethods", [])
    ]
    model = pick_gemini_model(names)
    if not model:
        return None
    # Same family, lighter model: often free when the main one is overloaded (503).
    lite = [n for n in names if re.fullmatch(r"gemini-\d+(\.\d+)?-flash-lite", n)]
    models = [model] + ([max(lite, key=_version)] if lite else [])

    def call(facts: dict[str, Any]) -> dict[str, Any] | None:
        last: Exception | None = None
        for attempt, m in enumerate([models[0], *models[1:]]):
            if attempt:
                time.sleep(5)
            try:
                return call_model(m, facts)
            except urllib.error.HTTPError as exc:
                if exc.code not in (429, 500, 503):
                    raise
                last = exc
        raise last  # type: ignore[misc]

    def call_model(model: str, facts: dict[str, Any]) -> dict[str, Any] | None:
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(facts, ensure_ascii=False)}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": SCHEMA,
                                 "temperature": 0.2},
        }
        try:
            out = _post_json(f"{base}/models/{model}:generateContent", body, headers)
        except urllib.error.HTTPError as exc:
            if exc.code != 400:
                raise
            # Older API without JSON-Schema output: ask for JSON in the instructions instead.
            body["generationConfig"].pop("responseJsonSchema")
            body["systemInstruction"]["parts"][0]["text"] += f"\nReturn JSON matching: {json.dumps(SCHEMA)}"
            out = _post_json(f"{base}/models/{model}:generateContent", body, headers)
        cand = (out.get("candidates") or [{}])[0]
        if cand.get("finishReason") not in (None, "STOP"):
            return None
        text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []))
        return {**json.loads(text), "_model": model}

    return call


def groq_caller() -> Caller | None:
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        return None
    base = "https://api.groq.com/openai/v1"
    headers = {"Authorization": f"Bearer {key}"}
    model = pick_groq_model([m["id"] for m in _post_json(f"{base}/models", None, headers, timeout=30).get("data", [])])
    if not model:
        return None
    shape = json.dumps(SCHEMA)

    def call(facts: dict[str, Any]) -> dict[str, Any] | None:
        if len(facts.get("prospectus_excerpt", "")) > GROQ_EXCERPT_CHARS:
            # Free tier caps tokens per request: keep the first part (pages stay marked).
            facts = {**facts, "prospectus_excerpt": facts["prospectus_excerpt"][:GROQ_EXCERPT_CHARS]}
        body = {
            "model": model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            **({"reasoning_effort": "low"} if "gpt-oss" in model else {}),
            "messages": [
                {"role": "system", "content": f"{SYSTEM}\nReturn a JSON object matching this JSON Schema: {shape}"},
                {"role": "user", "content": json.dumps(facts, ensure_ascii=False)},
            ],
        }
        try:
            out = _post_json(f"{base}/chat/completions", body, headers)
        except urllib.error.HTTPError as exc:
            if exc.code != 400 or "json_validate_failed" not in str(exc.msg):
                raise
            # Strict JSON mode rejects the whole answer over one slip; ask again and parse it here.
            body.pop("response_format")
            out = _post_json(f"{base}/chat/completions", body, headers)
        choice = out["choices"][0]
        if choice.get("finish_reason") != "stop":
            return None
        text = choice["message"]["content"] or ""
        return {**json.loads(text[text.find("{"): text.rfind("}") + 1]), "_model": model}

    return call


def free_caller() -> Caller | None:
    """Gemini, falling back to Groq per IPO; None when neither key works."""
    callers = []
    setup_errors = []
    for make in (gemini_caller, groq_caller, claude_caller):
        try:
            if c := make():
                callers.append((make.__name__.removesuffix("_caller"), c))
        except Exception as exc:  # bad key / provider down: try the next one
            setup_errors.append(f"{make.__name__.removesuffix('_caller')} setup: {exc}")
    if not callers:
        return None

    def call(facts: dict[str, Any]) -> dict[str, Any] | None:
        errors = list(setup_errors)
        for name, c in callers:
            try:
                if (result := c(facts)) and all(isinstance(result.get(l), dict) for l in LANGS):
                    return result
                errors.append(f"{name}: incomplete answer")
            except Exception as exc:
                errors.append(f"{name}: {exc}")
        raise RuntimeError("; ".join(errors))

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
        if response.stop_reason != "end_turn":  # refusal / max_tokens: publish nothing
            return None
        text = next((b.text for b in response.content if b.type == "text"), "")
        return {**json.loads(text), "_model": MODEL}

    return call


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
        out_of_time = time.monotonic() - started > budget_s  # the job has a time limit
        if caller is None or calls >= max_calls or out_of_time or ipo.get("status") == "listed":
            if prev:
                ipo["ai"] = prev  # slightly stale beats none; facts_hash shows it
            continue
        calls += 1
        call_facts = facts
        if excerpt_loader and facts.get("prospectus_pdf"):
            try:
                if excerpt := excerpt_loader(ipo):
                    call_facts = {**facts, "prospectus_excerpt": excerpt}
            except Exception as exc:  # unreadable PDF: write the analysis without it
                warnings.append(f"AI {ipo['id']}: prospectus not read: {type(exc).__name__}: {exc}"[:200])
        try:
            result = caller(call_facts)
        except Exception as exc:  # network / API / JSON errors: keep going, report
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
            try:  # one more try, told what was wrong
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
