"""Common session, retry, cache, and candidate helpers for metadata APIs."""

from __future__ import annotations

import time
from abc import abstractmethod
from typing import Any

import requests
from requests.adapters import HTTPAdapter

from ..core.pdf_link_extractor import derive_publisher_pdf_candidates, should_try_html_landing
from ..utils.logging import get_logger
from ..utils.retry import APIRetryConfig, PermanentError, RetryableError
from .base import PaperSource
from .source_helpers import (
    BASIC_FAST_FAIL_SKIP_PDF_HOSTS,
    fetch_cached_metadata,
    http_url_host,
    should_skip_fast_fail_pdf,
)

logger = get_logger(__name__)


class MetadataAPISource(PaperSource):
    """Shared mechanics for DOI metadata APIs with classified retries."""

    _RATE_LIMIT_COOLDOWN_SECONDS = 120
    _FAST_FAIL_SKIP_PDF_HOSTS = BASIC_FAST_FAIL_SKIP_PDF_HOSTS
    _PDFFT_MARKER = "pdfft"
    _REQUIRE_OA_FLAG = False

    def _configure_api_client(
        self,
        timeout: int,
        fast_fail: bool,
        user_agent: str,
        *,
        pool_size: int = 32,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.fast_fail = fast_fail
        self._metadata_logger = get_logger(type(self).__module__)
        self.timeout = min(timeout, 5) if fast_fail else timeout
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({"User-Agent": user_agent, **(headers or {})})
        adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

        self._metadata_cache: dict[str, dict[str, Any] | None] = {}
        self._rate_limited_until: float | None = None
        self.retry_config = APIRetryConfig()
        if fast_fail:
            self.retry_config.max_attempts = 2
            self.retry_config.base_delay = 0.0
            self.retry_config.max_delay = 0.0

    def can_handle(self, doi: str) -> bool:
        return doi.startswith("10.")

    def get_metadata(self, doi: str) -> dict[str, Any] | None:
        return self._fetch_metadata(doi)

    def get_cached_metadata(self, doi: str) -> dict[str, Any] | None:
        return self._metadata_cache.get(doi)

    def get_pdf_url(self, doi: str) -> str | None:
        metadata = self._fetch_metadata(doi)
        if not metadata or (self._REQUIRE_OA_FLAG and not metadata.get("is_oa")):
            return None
        url = metadata.get("pdf_url")
        if not url or self._should_skip_pdf_url(url):
            self._metadata_logger.debug("[%s] No eligible PDF for %s", self.name, doi)
            return None
        self._metadata_logger.info("[%s] Found OA paper: %s", self.name, doi)
        self._metadata_logger.debug("[%s] PDF URL: %s", self.name, url)
        return url

    def _fetch_metadata(self, doi: str) -> dict[str, Any] | None:
        return fetch_cached_metadata(
            self._metadata_cache,
            doi,
            lambda: self._fetch_from_api(doi),
            self.retry_config,
            f"{self.name} API for {doi}",
            logger=self._metadata_logger,
            skip_fetch=self._skip_rate_limited_fetch,
        )

    @abstractmethod
    def _fetch_from_api(self, doi: str) -> dict[str, Any] | None: ...

    def _request_json(
        self,
        url: str,
        doi: str,
        params: dict[str, Any],
        *,
        cooldown_on_fast_fail: bool = False,
        denied_statuses: tuple[int, ...] = (401, 403),
    ) -> Any:
        """Perform one JSON API request and classify status/transport failures."""
        service = self.name
        try:
            response = self.session.get(url, params=params, timeout=self.timeout)
        except requests.Timeout as error:
            self._metadata_logger.warning("[%s] Request timeout for %s", service, doi)
            raise RetryableError("Request timeout") from error
        except requests.RequestException as error:
            self._metadata_logger.warning("[%s] Request error for %s: %s", service, doi, error)
            raise RetryableError(f"Request error: {error}") from error

        status = response.status_code
        if status == 200:
            try:
                return response.json()
            except (ValueError, TypeError) as error:
                self._metadata_logger.warning(
                    "[%s] Error parsing response for %s: %s", service, doi, error
                )
                raise PermanentError(f"Parse error: {error}") from error
        if status == 404:
            self._metadata_logger.debug("[%s] DOI not found: %s", service, doi)
            raise PermanentError("DOI not found")
        if status == 429:
            self._metadata_logger.warning("[%s] Rate limited for %s", service, doi)
            if cooldown_on_fast_fail and self.fast_fail:
                self._mark_rate_limited()
                raise PermanentError("Rate limited")
            raise RetryableError("Rate limited")
        if status in denied_statuses:
            self._metadata_logger.warning("[%s] Access denied (%s) for %s", service, status, doi)
            raise PermanentError(f"Access denied ({status})")
        if status >= 500:
            self._metadata_logger.warning("[%s] Server error %s for %s", service, status, doi)
            raise RetryableError(f"Server error {status}")
        self._metadata_logger.warning("[%s] API returned %s for %s", service, status, doi)
        raise PermanentError(f"Unexpected status {status}")

    def _skip_rate_limited_fetch(self) -> bool:
        until = self._rate_limited_until
        if until is None or time.monotonic() >= until:
            return False
        logger.info(
            "[%s] Skipping API due to recent rate limit (cooldown %.0fs)",
            self.name,
            until - time.monotonic(),
        )
        return True

    def _mark_rate_limited(self) -> None:
        self._rate_limited_until = time.monotonic() + self._RATE_LIMIT_COOLDOWN_SECONDS

    def _prepare_pdf_metadata(
        self, metadata: dict[str, Any], candidates: list[str]
    ) -> dict[str, Any]:
        """Keep the first eligible copy and up to two other OA hosts."""
        if not metadata.get("is_oa"):
            return metadata
        primary = metadata.get("pdf_url")
        if primary and self._should_skip_pdf_url(primary):
            metadata["pdf_url"] = None
        seen = {http_url_host(primary)}
        alternates = []
        for candidate in candidates:
            host = http_url_host(candidate)
            if not host or host in seen or self._should_skip_pdf_url(candidate):
                continue
            seen.add(host)
            if not metadata.get("pdf_url"):
                metadata["pdf_url"] = candidate.strip()
            else:
                alternates.append(candidate.strip())
                if len(alternates) == 2:
                    break
        if alternates:
            metadata["alternate_pdf_urls"] = alternates
        return metadata

    def _should_skip_pdf_url(self, url: str) -> bool:
        return should_skip_fast_fail_pdf(
            url,
            self.fast_fail,
            self._FAST_FAIL_SKIP_PDF_HOSTS,
            pdfft_marker=self._PDFFT_MARKER,
        )

    def _landing_fallback(self, urls: list[str]) -> str | None:
        """Prefer a derived publisher PDF, then an eligible article page."""
        pages = dict.fromkeys(url.strip() for url in urls if isinstance(url, str) and url.strip())
        for page in pages:
            candidates = derive_publisher_pdf_candidates(page)
            if candidates:
                if not self._should_skip_pdf_url(candidates[0]):
                    return candidates[0]
                break
        return next((page for page in pages if self._allow_landing(page)), None)

    @staticmethod
    def _allow_landing(url: str) -> bool:
        return should_try_html_landing(url)
