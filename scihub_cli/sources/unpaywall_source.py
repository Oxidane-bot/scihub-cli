"""
Unpaywall source implementation.
"""

from typing import Any

from ..utils.logging import get_logger
from ..utils.retry import PermanentError
from .api_source_base import MetadataAPISource
from .source_helpers import (
    looks_like_repository_pdf_url,
    normalize_doi,
)

logger = get_logger(__name__)


class UnpaywallSource(MetadataAPISource):
    """Unpaywall open access paper source."""

    _REQUIRE_OA_FLAG = True

    def __init__(self, email: str, timeout: int = 30, *, fast_fail: bool = False):
        """
        Initialize Unpaywall source.

        Args:
            email: Email address required by Unpaywall API
            timeout: Request timeout in seconds
        """
        self.email = email
        self._configure_api_client(timeout, fast_fail, f"scihub-cli/1.0 (mailto:{email})")
        self.base_url = "https://api.unpaywall.org/v2"

    @property
    def name(self) -> str:
        return "Unpaywall"

    def _fetch_from_api(self, doi: str) -> dict[str, Any] | None:
        try:
            data = self._request_json(
                f"{self.base_url}/{doi}",
                doi,
                {"email": self.email},
                denied_statuses=(),
            )
            if not isinstance(data, dict):
                raise TypeError("Expected an object response")
            returned_doi = data.get("doi")
            if returned_doi and normalize_doi(returned_doi) != normalize_doi(doi):
                raise PermanentError("DOI mismatch")

            best_oa = data.get("best_oa_location") or {}
            pdf_url = best_oa.get("url_for_pdf")
            landing_url = None
            if isinstance(pdf_url, str) and not self._looks_like_pdf_url(pdf_url):
                landing_url, pdf_url = pdf_url, None
            elif not isinstance(pdf_url, str):
                pdf_url = None
            if not pdf_url:
                fallback = best_oa.get("url")
                if isinstance(fallback, str) and self._looks_like_pdf_url(fallback):
                    logger.debug("[Unpaywall] Using validated fallback URL: %s", fallback)
                    pdf_url = fallback
                else:
                    logger.debug(
                        "[Unpaywall] Only landing page available, no direct PDF: %s", fallback
                    )
                    if isinstance(fallback, str):
                        landing_url = landing_url or fallback

            if not pdf_url and landing_url:
                pdf_url = self._landing_fallback([landing_url])

            year = data.get("year")
            metadata = {
                "title": data.get("title", ""),
                "year": int(year) if year else None,
                "journal": data.get("journal_name", ""),
                "is_oa": data.get("is_oa", False),
                "oa_status": data.get("oa_status", ""),
                "pdf_url": pdf_url,
            }
            alternate_candidates = []
            if metadata["is_oa"]:
                locations = data.get("oa_locations") or []
                if isinstance(locations, list):
                    for location in locations:
                        if not isinstance(location, dict) or location.get("is_oa") is False:
                            continue
                        status = str(
                            location.get("oa_status") or location.get("status") or ""
                        ).lower()
                        if status in {"closed", "closed access", "closed_access"}:
                            continue
                        candidate = location.get("url_for_pdf") or location.get("url")
                        if self._looks_like_pdf_url(candidate):
                            alternate_candidates.append(candidate)
            return self._prepare_pdf_metadata(metadata, alternate_candidates)
        except (KeyError, ValueError, TypeError) as error:
            logger.warning("[Unpaywall] Error parsing response for %s: %s", doi, error)
            raise PermanentError(f"Parse error: {error}") from error

    @staticmethod
    def _looks_like_pdf_url(url: str) -> bool:
        return looks_like_repository_pdf_url(url, landing_markers=("ecuworks", "/pure/"))
