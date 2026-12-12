"""Academic URL classification and identifier selection."""

import re
from urllib.parse import unquote, urlparse

from ..config.domains import (
    ACADEMIC_HOST_HINTS,
    ACADEMIC_HOST_MARKERS,
    ACADEMIC_PATH_HINTS,
    NON_ACADEMIC_HOST_EXTRA_MARKERS,
    NON_ACADEMIC_PATH_HINTS,
)
from .doi_processor import DOIProcessor

_NON_ACADEMIC_ASSETS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".mp4",
    ".mp3",
    ".css",
    ".js",
    ".ico",
)
_FAST_FAIL_HOSTS = frozenset(
    {
        "researchgate.net",
        "www.researchgate.net",
        "academia.edu",
        "www.academia.edu",
        "sk.sagepub.com",
        "www.sk.sagepub.com",
        "susy.mdpi.com",
        "www.susy.mdpi.com",
    }
)
_MDPI_NON_PAPER_PATHS = (
    "/topics",
    "/topic",
    "/journal/",
    "/special_issues",
    "/topical_advisory_panel",
    "/about",
    "/editors",
    "/authors",
    "/user/",
    "/institutional",
    "/news",
    "/events",
    "/search",
    "/susy",
)
_HTTP_STATUS_RE = re.compile(
    r"\b(?:http(?:error)?(?:[._ ]+(?:status(?:[_ ]+code)?|code))?"
    r"|status(?:[_ ]+code)?|response(?:[._ ]+status(?:[_ ]+code)?)?)"
    r"\s*[:#=-]?\s*([1-5]\d{2})\b"
)
_RETRY_ERROR_HINTS = (
    "timeout",
    "timed out",
    "connection error",
    "temporarily unavailable",
    "service unavailable",
    "rate limit",
    "too many requests",
    "deadline exceeded",
    "validation failed",
    "not a valid pdf",
    "missing pdf header",
)
_RETRY_ACCESS_HINTS = (
    "access denied",
    "403",
    "html instead of pdf",
    "html response",
    "challenge",
    "captcha",
    "cloudflare",
    "blocked",
    "skipped challenge-heavy pdf url",
)


def _is_non_academic_asset(path: str) -> bool:
    return path.endswith(_NON_ACADEMIC_ASSETS)


def is_probably_academic_identifier(identifier: str, *, is_obvious_non_academic_host=None) -> bool:
    """Classify likely academic identifiers using host and path hints."""
    token = (identifier or "").strip()
    if not token:
        return False
    lowered = token.lower()
    if lowered.startswith(("10.", "arxiv:")):
        return True

    parsed = urlparse(token)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return True
    host = parsed.netloc.lower()
    if is_obvious_non_academic_host and is_obvious_non_academic_host(host):
        return False
    host = host[4:] if host.startswith("www.") else host
    if any(marker in host for marker in NON_ACADEMIC_HOST_EXTRA_MARKERS):
        return False

    path = (parsed.path or "").lower()
    if _is_non_academic_asset(path):
        return False
    path_query = f"{path}?{(parsed.query or '').lower()}"
    if any(hint in path_query for hint in NON_ACADEMIC_PATH_HINTS):
        return False
    return (
        host.endswith((".edu", ".gov"))
        or ".ac." in host
        or any(marker in host for marker in ACADEMIC_HOST_MARKERS)
        or any(hint in host for hint in ACADEMIC_HOST_HINTS)
        or any(hint in path_query for hint in ACADEMIC_PATH_HINTS)
        or bool(re.search(r"10\.[0-9]{4,9}/[-._;()/:a-z0-9]+", path_query, re.I))
    )


def extract_identifier_from_line(line: str) -> str | None:
    """Extract one DOI, arXiv, PMCID, or URL token from an input line."""
    if not line:
        return None
    if DOIProcessor._is_simple_doi(line):
        return line
    cleaned = line.strip()
    if not cleaned:
        return None
    if "\t" in cleaned:
        parts = [part.strip() for part in cleaned.split("\t") if part.strip()]
        if parts:
            cleaned = parts[-1]
    cleaned = re.sub(r"\s*\[[^\]]+\]\s*$", "", cleaned).strip()
    tokens = cleaned.split()
    if len(tokens) >= 3 and tokens[-2].lower() in {"success", "failed", "skipped"}:
        cleaned = tokens[-1]

    pdf = re.search(r"https?://[^\s\"'<>]+?\.pdf(?:\?[^\s\"'<>]+)?", cleaned)
    if pdf:
        cleaned = pdf.group(0)
    elif urls := DOIProcessor._URL_TOKEN_PATTERN.findall(cleaned):
        cleaned = (
            DOIProcessor._select_primary_url_token(cleaned).strip()
            if len(urls) > 1
            else urls[0].strip()
        )
    elif doi := re.search(DOIProcessor.DOI_PATTERN, cleaned, re.I):
        cleaned = DOIProcessor._clean_doi_candidate(doi.group(0))
    elif arxiv := re.search(r"\b\d{4}\.\d{4,5}(?:v\d+)?\b", cleaned):
        cleaned = arxiv.group(0)

    cleaned = DOIProcessor._strip_trailing_noise(cleaned).strip(")];,").strip("[]()<>\"'")
    if cleaned.lower().startswith("10.") and cleaned.lower().endswith(".pdf"):
        cleaned = cleaned[:-4]
    if cleaned.lower().startswith("10.") and cleaned.endswith("&"):
        cleaned = cleaned[:-1]
    return cleaned.strip() or None


def should_fast_fail_url(identifier: str, normalized_identifier: str) -> bool:
    """Skip known non-paper assets, paths, and hosts in fast-fail mode."""
    parsed = urlparse(normalized_identifier or "")
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    host = parsed.netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    path = (parsed.path or "").lower()
    if _is_non_academic_asset(path):
        return True
    if re.search(DOIProcessor.DOI_PATTERN, normalized_identifier, re.I) or path.endswith(".pdf"):
        return False
    if host.endswith("mdpi.com") and (path == "/topics" or path.startswith(_MDPI_NON_PAPER_PATHS)):
        return True
    return ("sciencedirect.com" in host and "/craft/" in path) or host in _FAST_FAIL_HOSTS


def should_retry_sources_after_download_failure(error_msg: str) -> bool:
    """Return whether another source may recover a failed download."""
    lowered = (error_msg or "").lower()
    if not lowered or "skipped non-academic" in lowered:
        return False
    statuses = [int(m.group(1)) for m in _HTTP_STATUS_RE.finditer(lowered)]
    if statuses:
        return any(s in {408, 425, 429} or 500 <= s < 600 for s in statuses) or all(
            s == 403 for s in statuses
        )
    if any(token in lowered for token in _RETRY_ERROR_HINTS) or re.search(r"\b5\d{2}\b", lowered):
        return True
    return any(token in lowered for token in _RETRY_ACCESS_HINTS)


def is_retryable_identifier(identifier: str) -> bool:
    """Check whether an identifier supports a different-source retry."""
    candidate = (identifier or "").strip()
    return bool(
        candidate
        and (
            candidate.lower().startswith(("10.", "arxiv:"))
            or DOIProcessor.extract_arxiv_id(candidate)
            or DOIProcessor.extract_pmc_id(candidate)
            or re.fullmatch(r"\d{4}\.\d{4,5}(?:v\d+)?", candidate)
        )
    )


def select_retry_identifier(normalized_identifier: str, metadata: dict | None) -> str:
    """Keep strong identifiers; use page DOI metadata for generic URLs only."""
    candidate = (normalized_identifier or "").strip() or normalized_identifier
    if (
        DOIProcessor._is_valid_doi(candidate)
        or DOIProcessor.extract_pmc_id(candidate)
        or DOIProcessor.extract_arxiv_id(candidate)
    ):
        return candidate
    if isinstance(metadata, dict):
        for key in ("doi", "DOI"):
            value = metadata.get(key)
            if isinstance(value, str) and value.startswith("10."):
                return value.strip()
    return candidate


def select_best_identifier_variant(variants: list[str]) -> str:
    """Prefer direct PDF/render URLs, then article URLs, then bare IDs."""

    def rank(value: str) -> tuple[int, int, int]:
        candidate = (value or "").strip()
        parsed = urlparse(candidate)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            priority = 40
        else:
            path, query = (parsed.path or "").lower(), (parsed.query or "").lower()
            host = (parsed.hostname or "").lower()
            direct = (
                path.endswith(".pdf")
                or "/pdf/" in path
                or path.endswith("/pdf")
                or "pdf=render" in query
                or "blobtype=pdf" in query
            )
            if direct:
                priority = 50 if _is_untrusted_query_doi_url(candidate) else 0
            elif (host == "arxiv.org" or host.endswith(".arxiv.org")) and path.startswith(
                ("/abs/", "/html/", "/e-print/")
            ):
                priority = 5
            else:
                priority = 20 if DOIProcessor._is_doi_host(host) else 10
        lowered = (value or "").lower()
        penalty = sum(
            (
                8 * lowered.count("]("),
                8 * lowered.count(")]("),
                4 * lowered.count("{"),
                4 * lowered.count("}"),
                3 * lowered.count("["),
                3 * lowered.count("]"),
                6 * lowered.count("?utm_"),
                lowered.count("http://") + lowered.count("https://"),
            )
        )
        return priority, penalty, len(value or "")

    return min(variants, key=rank) if variants else ""


def _is_untrusted_query_doi_url(value: str) -> bool:
    """Treat DOI query parameters as untrusted except on known publisher hosts."""
    parsed = urlparse((value or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.query:
        return False
    if DOIProcessor._is_trusted_doi_query_host(parsed.hostname or ""):
        return False
    return not DOIProcessor._extract_doi_from_url(value) and bool(
        re.search(DOIProcessor.DOI_PATTERN, unquote(parsed.query), re.I)
    )
