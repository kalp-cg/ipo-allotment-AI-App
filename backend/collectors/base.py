"""Base utilities for polite, fail-safe static JSON collection.

Enforces:
- robots.txt compliance per domain
- per-domain rate limiting
- fail-safe validation (preserve previous valid data on error/garbage)
- zero-PAN assertion before writing any output
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

PAN_PATTERN = re.compile(r"\b[A-Z]{3}[ABCFGHLJPT][A-Z][0-9]{4}[A-Z]\b")
DEFAULT_USER_AGENT = "AllotlyBot/1.0 (+https://github.com/kalp-cg/ipo-allotment-AI-App)"


def utc_now_iso(now_utc: datetime | None = None) -> str:
    dt = now_utc or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def make_source(name: str, official: bool, fetched_at: str | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "official": official,
        "at": fetched_at or utc_now_iso(),
    }


class DomainRateLimiter:
    """Simple per-domain rate limiter."""

    def __init__(self, min_interval_sec: float = 1.5) -> None:
        self.min_interval_sec = min_interval_sec
        self._last_request: dict[str, float] = {}

    def wait(self, url: str) -> None:
        host = urllib.parse.urlparse(url).netloc.lower()
        now = time.monotonic()
        last = self._last_request.get(host)
        if last is not None:
            elapsed = now - last
            if elapsed < self.min_interval_sec:
                time.sleep(self.min_interval_sec - elapsed)
        self._last_request[host] = time.monotonic()


RESUME_TRIES = 4


class RobotsChecker:
    """Caches and checks robots.txt per origin."""

    def __init__(self, user_agent: str = DEFAULT_USER_AGENT, timeout: float = 5.0) -> None:
        self.user_agent = user_agent
        self.timeout = timeout
        self._parsers: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def can_fetch(self, url: str) -> bool:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return False
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in self._parsers:
            rp = urllib.robotparser.RobotFileParser()
            robots_url = f"{origin}/robots.txt"
            try:
                req = urllib.request.Request(robots_url, headers={"User-Agent": self.user_agent})
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = resp.read().decode("utf-8", errors="replace")
                rp.parse(body.splitlines())
                self._parsers[origin] = rp
            except urllib.error.HTTPError as exc:
                # No robots.txt at all means no rules (RFC 9309). Any other refusal counts as "keep out".
                rp.parse([])
                self._parsers[origin] = rp if exc.code in (404, 410) else None
            except Exception:
                # If robots.txt is unreachable, fail closed for scraping safety
                self._parsers[origin] = None
        rp = self._parsers[origin]
        if rp is None:
            return False
        return rp.can_fetch(self.user_agent, url)


@dataclass
class FetchResult:
    ok: bool
    text: str = ""
    error: str = ""
    status_code: int = 0


def polite_fetch(
    url: str,
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    timeout: float = 10.0,
    user_agent: str = DEFAULT_USER_AGENT,
) -> FetchResult:
    if not robots.can_fetch(url):
        return FetchResult(ok=False, error=f"Disallowed or unreachable robots.txt for {url}")
    limiter.wait(url)
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return FetchResult(
                ok=True,
                text=resp.read().decode("utf-8", errors="replace"),
                status_code=getattr(resp, "status", 200),
            )
    except urllib.error.HTTPError as exc:
        return FetchResult(ok=False, error=f"HTTP {exc.code}", status_code=exc.code)
    except Exception as exc:
        return FetchResult(ok=False, error=str(exc))


def polite_fetch_bytes(
    url: str,
    robots: RobotsChecker,
    limiter: DomainRateLimiter,
    max_bytes: int = 300_000,
    timeout: float = 10.0,
    user_agent: str = DEFAULT_USER_AGENT,
) -> tuple[bytes | None, str | None, str | None]:
    """Binary fetch (images, PDFs). Returns (body, content_type, error).

    Slow sites (SEBI) can drop a big PDF halfway: it is continued from where it stopped, and a file that
    stays short is an error, never half a document.
    """
    if not robots.can_fetch(url):
        return None, None, f"Disallowed or unreachable robots.txt for {url}"
    body, total, ctype = b"", 0, ""
    try:
        for _ in range(RESUME_TRIES):
            limiter.wait(url)
            headers = {"User-Agent": user_agent, **({"Range": f"bytes={len(body)}-"} if body else {})}
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
                if body and getattr(resp, "status", 200) != 206:
                    body = b""  # starts over instead of continuing
                if not body:
                    ctype = resp.headers.get("Content-Type", "")
                    total = int(resp.headers.get("Content-Length") or 0)
                body += resp.read(max_bytes + 1 - len(body))
            if len(body) > max_bytes:
                return None, None, f"too large (> {max_bytes} bytes)"
            if len(body) >= total:
                return body, ctype, None
        return None, None, f"cut off at {len(body)} of {total} bytes"
    except urllib.error.HTTPError as exc:
        return None, None, f"HTTP {exc.code}"
    except Exception as exc:
        return None, None, str(exc)


def contains_pan(payload: Any) -> bool:
    """Recursively checks serialized JSON for any PAN-like string."""
    serialized = json.dumps(payload, ensure_ascii=False)
    return bool(PAN_PATTERN.search(serialized))


def write_json_failsafe(
    path: Path,
    new_data: Any,
    validator: Callable[[Any], list[str]],
) -> tuple[bool, list[str]]:
    """Validates new_data; writes atomically if valid, otherwise keeps existing file."""
    errors = validator(new_data)
    if contains_pan(new_data):
        errors.append("Security violation: PAN-like string detected in pipeline output")

    if errors:
        return False, errors

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(new_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp_path.replace(path)
    return True, []


def load_previous_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default
