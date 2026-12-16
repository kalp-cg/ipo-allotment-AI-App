"""Mirrors company logos next to the published JSON.

The app loads logos from our own published data (never from the aggregator's CDN), so a
change on their side cannot break the app, and each logo is downloaded once, not by every
phone. Only real images within a size cap are kept: a bigger one is shrunk to fit (Pillow).
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Callable

from .base import DomainRateLimiter, RobotsChecker, polite_fetch_bytes

LOGO_DIR = "logos"
MAX_DOWNLOADS_PER_RUN = 15
MAX_LOGO_BYTES = 300_000  # what we publish (the app refuses over 400 KB)
MAX_SOURCE_BYTES = 3_000_000  # what we download: some sites' logos are over 1 MB
MAX_SIDE = 256  # px; the app shows logos in a 40-48 px tile, about 150 px on a sharp screen
_MAGIC = {b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpg", b"RIFF": "webp", b"GIF8": "gif"}

Fetcher = Callable[[str], tuple[bytes | None, str | None, str | None]]


def image_ext(body: bytes) -> str | None:
    for magic, ext in _MAGIC.items():
        if body.startswith(magic) and (ext != "webp" or body[8:12] == b"WEBP"):
            return ext
    return None


def shrink(body: bytes) -> bytes | None:
    """A big logo as a PNG at most MAX_SIDE px a side, or None if Pillow is missing, it is no image or
    it still does not fit."""
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(io.BytesIO(body)) as img:
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            out = io.BytesIO()
            img.convert("RGBA").save(out, "PNG", optimize=True)
    except Exception:
        return None
    small = out.getvalue()
    return small if len(small) <= MAX_LOGO_BYTES else None


def fit(path: Path) -> bool:
    """Shrinks a published logo over MAX_SIDE px in place: same name and format, so a phone's saved copy
    still matches its address. True when the file changed."""
    try:
        from PIL import Image
    except ImportError:
        return False
    try:
        with Image.open(path) as img:
            if max(img.size) <= MAX_SIDE or img.format not in ("PNG", "JPEG", "WEBP"):
                return False
            fmt = img.format
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            out = io.BytesIO()
            if fmt == "JPEG":
                img.convert("RGB").save(out, "JPEG", quality=90, optimize=True)
            else:
                img.save(out, fmt, optimize=True)
    except Exception:
        return False
    small = out.getvalue()
    if not small or len(small) >= path.stat().st_size:
        return False
    path.write_bytes(small)
    return True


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
        fetch = lambda url: polite_fetch_bytes(url, robots=r, limiter=lim, max_bytes=MAX_SOURCE_BYTES)  # noqa: E731
    warnings: list[str] = []
    budget = MAX_DOWNLOADS_PER_RUN
    keep: set[str] = set()
    for ipo in ipos:
        existing = next(iter(sorted(logo_dir.glob(f"{ipo['id']}.*"))), None)
        url = (ipo.get("profile") or {}).get("logo_url")
        if existing is None and url and budget > 0:
            budget -= 1
            body, _, err = fetch(url)
            if body and len(body) > MAX_LOGO_BYTES:
                size, body = len(body), shrink(body)
                err = None if body else f"too large ({size} bytes) and could not be shrunk"
            ext =image_ext(body) if body else None
            if ext:
                existing = logo_dir / f"{ipo['id']}.{ext}"
                existing.write_bytes(body)  # type: ignore[arg-type]
            else:
                warnings.append(f"Logo {ipo['id']}: {err or 'not an image'}")
        if existing is not None:
            fit(existing)
            ipo["logo"] = f"{LOGO_DIR}/{existing.name}"
            keep.add(existing.name)
    for stale in logo_dir.iterdir():
        if stale.name not in keep:
            stale.unlink()
    return warnings
