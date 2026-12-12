"""Shared mechanics used by API-backed open-access sources."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import unquote, urlparse

from ..utils.retry import APIRetryConfig, PermanentError, retry_with_classification

BASIC_FAST_FAIL_SKIP_PDF_HOSTS = (
    "sciencedirect.com",
    "onlinelibrary.wiley.com",
    "tandfonline.com",
    "academic.oup.com",
    "scispace.com",
)
FAST_FAIL_SKIP_PDF_HOSTS = BASIC_FAST_FAIL_SKIP_PDF_HOSTS + ("downloads.hindawi.com",)


def fetch_cached_metadata(
    cache: dict[str, Any],
    key: str,
    fetch: Callable[[], Any],
    retry_config: APIRetryConfig,
    context: str,
    *,
    logger: Any = None,
    skip_fetch: Callable[[], bool] | None = None,
) -> Any:
    """Retry an API lookup and cache successes and permanent misses only."""
    if key in cache:
        if logger:
            logger.debug("[%s] Using cached metadata for %s", context, key)
        return cache[key]
    if skip_fetch is not None and skip_fetch():
        return None
    try:
        result = retry_with_classification(fetch, retry_config, context)
    except PermanentError:
        cache[key] = None
        return None
    except Exception:
        return None
    cache[key] = result
    return result


def should_skip_fast_fail_pdf(
    pdf_url: str,
    fast_fail: bool,
    host_markers: tuple[str, ...] = FAST_FAIL_SKIP_PDF_HOSTS,
    *,
    pdfft_marker: str = "pdfft",
) -> bool:
    """Recognize challenge-heavy publisher PDF endpoints in fast-fail mode."""
    if not fast_fail or not pdf_url:
        return False
    parsed = urlparse(pdf_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    if not any(marker in parsed.netloc.lower() for marker in host_markers):
        return False
    path, query = (parsed.path or "").lower(), (parsed.query or "").lower()
    return path.endswith(".pdf") or ".pdf" in query or "/pdf" in path or pdfft_marker in path


def normalize_doi(value: Any) -> str:
    """Normalize DOI values returned as bare identifiers or doi.org URLs."""
    text = unquote(str(value or "")).strip()
    lowered = text.lower()
    for prefix in (
        "https://doi.org/",
        "http://doi.org/",
        "https://dx.doi.org/",
        "http://dx.doi.org/",
        "doi:",
    ):
        if lowered.startswith(prefix):
            text = text[len(prefix) :]
            break
    return text.strip().lower()


def http_url_host(value: Any) -> str | None:
    """Return a normalized host for an absolute HTTP(S) URL, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return None
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
        return None
    return parsed.hostname.casefold().removeprefix("www.")


_DEFAULT_LANDING_MARKERS = ("/doi.org/", "/abstract", "/article/", "/stable/", "researchgate")
_DEFAULT_PDF_MARKERS = (
    "/pdf",
    "download",
    "content/pdf",
    "/article-pdf/",
    "/pdfviewer/",
    "viewer/pdf",
)


def looks_like_repository_pdf_url(
    url: str,
    *,
    landing_markers: tuple[str, ...] = (),
    path_markers: tuple[str, ...] = (),
    query_markers: tuple[str, ...] = (),
) -> bool:
    """Apply the shared repository URL heuristics with provider-specific markers."""
    if not http_url_host(url):
        return False
    lowered = url.strip().lower()
    if lowered.endswith(".pdf"):
        return True
    parsed = urlparse(lowered)
    if any(marker in parsed.path for marker in path_markers):
        return True
    if any(marker in lowered for marker in (*_DEFAULT_LANDING_MARKERS, *landing_markers)):
        return False
    if any(marker in lowered for marker in _DEFAULT_PDF_MARKERS):
        return True
    return any(marker in parsed.query for marker in query_markers)
