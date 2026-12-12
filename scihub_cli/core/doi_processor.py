"""
DOI and URL normalization utilities.
"""

import html
import os
import re
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlparse, urlunparse

from ..utils.logging import get_logger

logger = get_logger(__name__)


class DOIProcessor:
    """Handles DOI normalization and URL formatting."""

    DOI_PATTERN = r'\b10\.\d{4,}(?:\.\d+)*\/(?:(?!["&\'<>])\S)+\b'
    _STRICT_DOI_PATTERN = re.compile(r"^10\.\d{4,9}(?:\.\d+)*/[-._;()/:A-Za-z0-9]+$")
    _SIMPLE_DOI_SUFFIX_PATTERN = re.compile(r"[a-z0-9._-]*[a-z0-9]")
    _ARXIV_ID_PATTERN = re.compile(r"^\d{4}\.\d{4,5}(?:v\d+)?$", re.IGNORECASE)
    _ARXIV_DOI_PREFIX = "10.48550/arxiv."
    _ARXIV_LEGACY_ID_PATTERN = re.compile(
        r"^[A-Za-z][A-Za-z0-9-]*(?:\.[A-Za-z0-9-]+)?/\d{7}(?:v\d+)?$",
        re.IGNORECASE,
    )
    _URL_TOKEN_PATTERN = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
    _TRAILING_NOISE = re.compile(r"(?i)(?:[%\s]*(?:%7d|%5d|[}\]),;])+)$")
    _DOI_HOSTS = ("doi.org", "dx.doi.org")
    # A PMCID is an article identifier, not an arbitrary token that can be
    # pulled out of every URL.  Keep the URL allowlist deliberately narrow:
    # these are the public article/rendering hosts used by PMC and Europe PMC.
    # In particular, do not treat a look-alike host or a generic repository
    # path containing ``PMC123`` as evidence that the URL identifies that
    # article.
    _TRUSTED_PMC_HOSTS = frozenset(
        {
            "pmc.ncbi.nlm.nih.gov",
            "ncbi.nlm.nih.gov",
            "www.ncbi.nlm.nih.gov",
            "europepmc.org",
            "www.europepmc.org",
        }
    )
    _PMC_ARTICLE_PATH_RE = re.compile(
        r"^/(?:articles?|pmc/articles)/(PMC\d+)(?:/.*)?$", re.IGNORECASE
    )
    _EUROPE_PMC_RENDER_PATH = "/backend/ptpmcrender.fcgi"
    # A DOI-looking value in an arbitrary PDF URL's query string is not
    # sufficient evidence that the URL serves that DOI.  Keep a small
    # allowlist for publisher endpoints whose documented PDF URL carries the
    # DOI in a query parameter (notably PLOS ``article/file?id=...`` URLs).
    _TRUSTED_DOI_QUERY_HOSTS = (
        "journals.plos.org",
        "plos.org",
        "plosone.org",
    )
    _TRUSTED_DOI_QUERY_KEYS = frozenset({"doi", "id"})
    _MARKDOWN_SPLIT_MARKERS = ("](", ")](", ">](", "})(", "](http", "](https")
    _TRACKING_QUERY_KEYS = {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "gclid",
        "fbclid",
        "mc_cid",
        "mc_eid",
    }

    @classmethod
    def normalize_identifier(cls, identifier: str) -> str:
        """Create a stable identity key while preserving URL variants."""
        if cls._is_simple_doi(identifier):
            return cls._doi_identity(identifier)

        value = html.unescape((identifier or "").strip())
        if not value:
            return ""

        parsed = urlparse(value)
        is_http_url = parsed.scheme in {"http", "https"} and bool(parsed.netloc)
        normalized = None
        if is_http_url or value.lower().startswith(("10.", "doi:")):
            normalized = cls.normalize_doi(value)
            if cls._is_valid_doi(normalized):
                return cls._doi_identity(normalized)

        arxiv_id = cls.extract_arxiv_id(value)
        if arxiv_id:
            return f"arxiv:{arxiv_id.lower()}"

        pmc_id = cls.extract_pmc_id(value)
        if pmc_id:
            return f"pmc:{pmc_id}"

        normalized = normalized if normalized is not None else cls.normalize_doi(value)
        if cls._is_valid_doi(normalized):
            return cls._doi_identity(normalized)
        return normalized

    @classmethod
    def _doi_identity(cls, doi: str) -> str:
        arxiv_id = (
            cls.extract_arxiv_id(doi) if doi.lower().startswith(cls._ARXIV_DOI_PREFIX) else None
        )
        return f"arxiv:{arxiv_id.lower()}" if arxiv_id else doi.lower()

    # Explicit aliases make the intent discoverable to callers that do not
    # know this class historically used ``normalize_doi`` for all identifiers.
    dedupe_key = normalize_identifier
    canonicalize_identifier = normalize_identifier

    @classmethod
    def extract_arxiv_id(cls, identifier: str) -> str | None:
        """Extract a canonical arXiv ID from an ID or common arXiv URL."""
        value = html.unescape((identifier or "").strip())
        if not value:
            return None
        value = re.sub(r"^(?:arxiv|doi):\s*", "", value, flags=re.IGNORECASE)
        value = re.sub(r"\s+", "", value)
        parsed = urlparse(value)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            host, path = (parsed.hostname or "").lower(), unquote(parsed.path or "").strip("/")
            if cls._is_doi_host(host):
                if not path.lower().startswith(cls._ARXIV_DOI_PREFIX):
                    return None
                value = path
            elif host == "arxiv.org" or host.endswith(".arxiv.org"):
                match = re.fullmatch(r"(?:abs|pdf|e-print|html)/(.+)", path, re.I)
                if not match:
                    return None
                value = match.group(1)
            else:
                return None

        if value.lower().startswith(cls._ARXIV_DOI_PREFIX):
            value = value[len(cls._ARXIV_DOI_PREFIX) :]
        else:
            value = value.strip("/[]()<>\"'")
            value = value[:-4] if value.lower().endswith(".pdf") else value
        if cls._ARXIV_ID_PATTERN.fullmatch(value):
            return value.lower()
        if cls._ARXIV_LEGACY_ID_PATTERN.fullmatch(value):
            return value.lower()
        return None

    @classmethod
    def is_arxiv_pdf_url(cls, identifier: str) -> bool:
        """Recognize arXiv PDF endpoints with or without the .pdf suffix."""
        parsed = urlparse(identifier)
        return (
            parsed.scheme in {"http", "https"}
            and parsed.path.lower().startswith("/pdf/")
            and cls.extract_arxiv_id(identifier) is not None
        )

    @classmethod
    def extract_pmc_id(cls, identifier: str) -> str | None:
        """Extract a PMCID from a bare ID or allowlisted PMC article URL."""
        value = html.unescape((identifier or "").strip())
        if not value:
            return None
        bare_match = re.fullmatch(r"PMC\d+", value, re.I)
        if bare_match:
            return bare_match.group(0).upper()
        try:
            parsed = urlparse(value)
        except ValueError:
            return None
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return None
        host = (parsed.hostname or "").lower().rstrip(".")
        if host not in cls._TRUSTED_PMC_HOSTS:
            return None
        path = unquote(parsed.path or "")
        path_match = cls._PMC_ARTICLE_PATH_RE.fullmatch(path)
        if path_match:
            return path_match.group(1).upper()
        if (
            host in {"europepmc.org", "www.europepmc.org"}
            and path.lower() == cls._EUROPE_PMC_RENDER_PATH
        ):
            for key, query_value in parse_qsl(parsed.query, keep_blank_values=True):
                if key.lower() != "accid":
                    continue
                render_match = re.fullmatch(r"PMC\d+", unquote(query_value).strip(), re.I)
                if render_match:
                    return render_match.group(0).upper()
        return None

    @classmethod
    def _extract_doi_from_url(cls, value: str) -> str | None:
        """Extract a DOI from a URL path or trusted publisher query."""
        parsed = urlparse(value or "")
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return None

        decoded_path = unquote(parsed.path or "")
        match = re.search(cls.DOI_PATTERN, cls._strip_trailing_noise(decoded_path))
        if match is None and cls._is_trusted_doi_query_host(parsed.hostname or ""):
            for key, query_value in parse_qsl(parsed.query, keep_blank_values=True):
                if key.lower() not in cls._TRUSTED_DOI_QUERY_KEYS:
                    continue
                match = re.search(
                    cls.DOI_PATTERN,
                    cls._strip_trailing_noise(unquote(query_value)),
                )
                if match is not None:
                    break
        if match is None:
            return None

        candidate = cls._clean_doi_candidate(match.group(0))
        # A direct publisher PDF URL may put a file extension immediately
        # after the DOI.  The extension belongs to the URL representation, not
        # to the DOI identity.
        if candidate.lower().endswith(".pdf"):
            candidate = candidate[:-4]
        return candidate if cls._is_valid_doi(candidate) else None

    @classmethod
    def _is_trusted_doi_query_host(cls, host: str) -> bool:
        lowered = (host or "").lower().rstrip(".")
        if lowered.startswith("www."):
            lowered = lowered[4:]
        return any(
            lowered == marker or lowered.endswith(f".{marker}")
            for marker in cls._TRUSTED_DOI_QUERY_HOSTS
        )

    @classmethod
    def normalize_doi(cls, identifier: str) -> str:
        """Convert URL or DOI to a normalized DOI format."""
        if cls._is_simple_doi(identifier):
            return identifier

        identifier = html.unescape(identifier.strip())
        identifier = re.sub(r"^doi[:\s]+", "", identifier, flags=re.IGNORECASE)
        identifier = cls._select_primary_url_token(identifier)
        identifier = re.sub(r"\s+", "", identifier)
        identifier = cls._strip_trailing_noise(identifier)
        identifier = cls._strip_markdown_tail(identifier)
        # If it's already a DOI
        cleaned_identifier = cls._clean_doi_candidate(identifier)
        if cls._is_valid_doi(cleaned_identifier):
            return cleaned_identifier

        # If it's a URL, try to extract DOI
        parsed = urlparse(identifier)
        if parsed.netloc:
            path = parsed.path
            if cls._is_crossref_api_host(parsed.netloc):
                doi_candidate = cls._extract_doi_from_crossref_api_path(path)
                if cls._is_valid_doi(doi_candidate):
                    return doi_candidate
            # Extract DOI from common URL patterns
            if cls._is_doi_host(parsed.netloc):
                doi_candidate = cls._extract_doi_from_doi_url(path)
                if cls._is_valid_doi(doi_candidate):
                    return doi_candidate
                return cls._canonicalize_url_identifier(identifier)

            # Publisher URLs often percent-encode the DOI slash.  Try the
            # decoded URL before treating it as a generic landing page.  This
            # also strips a trailing ``.pdf`` that belongs to a direct URL.
            decoded_doi = cls._extract_doi_from_url(identifier)
            if decoded_doi:
                return decoded_doi

            return cls._canonicalize_url_identifier(identifier)

        # Return as is if we can't normalize
        return identifier

    @classmethod
    def format_doi_for_url(cls, doi: str) -> str:
        """Format a DOI for use in a Sci-Hub article URL.

        Sci-Hub exposes a DOI as /<doi>, e.g. 10.1038/nature09492.  The legacy
        "@" form, 10.1038@nature09492, is no longer understood by the mirrors
        that still answer: sci-hub.ren replies HTTP 504 with an empty body and
        sci-hub.ee replies 200 but exposes no PDF link, so a lookup built from
        it can never succeed.  Keep the slash by default; setting
        SCIHUB_DOI_URL_STYLE=at restores the old behaviour.
        """
        if os.getenv("SCIHUB_DOI_URL_STYLE", "").strip().lower() == "at":
            return quote(doi.replace("/", "@"), safe="@")
        return quote(doi, safe="/")

    @classmethod
    def _strip_trailing_noise(cls, value: str) -> str:
        return cls._TRAILING_NOISE.sub("", value) if value else value

    @classmethod
    def _is_valid_doi(cls, candidate: str) -> bool:
        return bool(candidate and cls._STRICT_DOI_PATTERN.fullmatch(candidate))

    @classmethod
    def _is_simple_doi(cls, value: str) -> bool:
        """Recognize canonical bare DOI text that needs no cleanup or routing."""
        if not value or not value.startswith("10.") or not cls._STRICT_DOI_PATTERN.fullmatch(value):
            return False
        suffix = value.split("/", 1)[1]
        return bool(cls._SIMPLE_DOI_SUFFIX_PATTERN.fullmatch(suffix)) and not suffix.endswith(
            ".pdf"
        )

    @classmethod
    def _is_doi_host(cls, host: str) -> bool:
        lowered = (host or "").lower()
        if lowered.startswith("www."):
            lowered = lowered[4:]
        return lowered in cls._DOI_HOSTS

    @classmethod
    def _is_crossref_api_host(cls, host: str) -> bool:
        lowered = (host or "").lower()
        if lowered.startswith("www."):
            lowered = lowered[4:]
        return lowered == "api.crossref.org"

    @classmethod
    def _select_primary_url_token(cls, raw: str) -> str:
        if not raw:
            return raw
        tokens = cls._URL_TOKEN_PATTERN.findall(raw)
        if len(tokens) < 2:
            return raw
        # Markdown snippets often append the real target URL last: ...](https://target)
        if any(marker in raw for marker in cls._MARKDOWN_SPLIT_MARKERS):
            return tokens[-1]
        return tokens[0]

    @classmethod
    def _strip_markdown_tail(cls, value: str) -> str:
        cleaned = value
        for marker in cls._MARKDOWN_SPLIT_MARKERS:
            if marker in cleaned:
                cleaned = cleaned.split(marker, 1)[0]
        return cleaned

    @classmethod
    def _extract_doi_from_doi_url(cls, path: str) -> str:
        decoded_path = unquote(path or "")
        candidate = cls._clean_doi_candidate(decoded_path.strip("/"))
        if cls._is_valid_doi(candidate):
            return candidate
        match = re.search(cls.DOI_PATTERN, decoded_path)
        if not match:
            return candidate
        extracted = cls._clean_doi_candidate(match.group(0))
        return extracted

    @classmethod
    def _extract_doi_from_crossref_api_path(cls, path: str) -> str:
        decoded = unquote(path or "").strip("/")
        candidate = decoded.split("/", 1)[1] if decoded.lower().startswith("works/") else decoded
        return cls._clean_doi_candidate(candidate)

    @classmethod
    def _canonicalize_url_identifier(cls, value: str) -> str:
        parsed = urlparse((value or "").strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return value

        host = parsed.netloc.lower().removeprefix("www.")
        path = cls._clean_trailing_url_path(parsed.path or "")
        path = path[:-1] if path != "/" and path.endswith("/") else path
        path = path or "/"
        query = urlencode(
            [
                (key, value)
                for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                if not key.lower().startswith("utm_")
                and key.lower() not in cls._TRACKING_QUERY_KEYS
            ],
            doseq=True,
        )
        return urlunparse((parsed.scheme.lower(), host, path, "", query, ""))

    @classmethod
    def _clean_trailing_url_path(cls, path: str) -> str:
        return cls._strip_trailing_noise(path)

    @classmethod
    def _clean_doi_candidate(cls, value: str) -> str:
        candidate = cls._strip_markdown_tail(value or "")
        candidate = cls._strip_trailing_noise(candidate)
        candidate = candidate.split("?", 1)[0]
        if "http://" in candidate[1:] or "https://" in candidate[1:]:
            split_http = re.split(r"https?://", candidate, maxsplit=1)
            if split_http:
                candidate = split_http[0]
        candidate = candidate.rstrip(")}],;")
        # Fix common markdown/CSV corruption where "/" becomes "_".
        if "/" not in candidate and "_" in candidate and candidate.startswith("10."):
            prefix, suffix = candidate.split("_", 1)
            if prefix.startswith("10.") and suffix:
                candidate = f"{prefix}/{suffix}"
        # Trim obvious concatenated prose tails like "...420Digital".
        prose_tail = re.match(
            r"^(10\.\d{4,9}(?:\.\d+)*/[-._;()/:A-Za-z0-9]*\d)([A-Z][a-z]{3,})$",
            candidate,
        )
        if prose_tail:
            trimmed = prose_tail.group(1)
            if cls._is_valid_doi(trimmed):
                candidate = trimmed
        return cls._strip_trailing_noise(candidate)
