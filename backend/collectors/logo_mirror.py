"""Mirrors company logos next to the published JSON.

The app loads logos from our own published data (never from the aggregator's CDN), so a
change on their side cannot break the app, and each logo is downloaded once, not by every
phone. Only real images within a size cap are kept.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from .base import DomainRateLimiter, RobotsChecker, polite_fetch_bytes

LOGO_DIR = "logos"
MAX_DOWNLOADS_PER_RUN = 15
_MAGIC = {b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpg", b"RIFF": "webp", b"GIF8": "gif"}

Fetcher = Callable[[str], tuple[bytes | None, str | None, str | None]]


def image_ext(body: bytes) -> str | None:
    for magic, ext in _MAGIC.items():
        if body.startswith(magic) and (ext != "webp" or body[8:12] == b"WEBP"):
            return ext
    return None


def mirror_logos(
    ipos: list[dict[str, Any]],
    output_dir: Path,
    fetch: Fetcher | None = None,
    robots: RobotsChecker | None = None,
    limiter: DomainRateLimiter | None = None,
) -> list[str]:
    """Sets ipo["logo"] to a path relative to the data dir. Returns warnings."""
    logo_dir = output_dir / LOGO_DIR
    logo_dir.mkdir(parents=True, exist_ok=True)
    if fetch is None:
        r, lim = robots or RobotsChecker(), limiter or DomainRateLimiter(1.5)
        fetch = lambda url: polite_fetch_bytes(url, robots=r, limiter=lim)  # noqa: E731
    warnings: list[str] = []
    budget = MAX_DOWNLOADS_PER_RUN
    keep: set[str] = set()
    for ipo in ipos:
        existing = next(iter(sorted(logo_dir.glob(f"{ipo['id']}.*"))), None)
        url = (ipo.get("profile") or {}).get("logo_url")
        if existing is None and url and budget > 0:
            budget -= 1
            body, _, err = fetch(url)
            ext = image_ext(body) if body else None
            if ext:
                existing = logo_dir / f"{ipo['id']}.{ext}"
                existing.write_bytes(body)  # type: ignore[arg-type]
            else:
                warnings.append(f"Logo {ipo['id']}: {err or 'not an image'}")
        if existing is not None:
            ipo["logo"] = f"{LOGO_DIR}/{existing.name}"
            keep.add(existing.name)
    for stale in logo_dir.iterdir():
        if stale.name not in keep:
            stale.unlink()
    return warnings
