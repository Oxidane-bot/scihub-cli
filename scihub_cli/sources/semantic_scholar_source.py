"""
Semantic Scholar API source implementation.

Uses the Semantic Scholar Graph API to resolve DOIs to open-access PDF links.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlparse

from ..core.pdf_link_extractor import should_try_html_landing
from ..utils.logging import get_logger
from ..utils.retry import PermanentError
from .api_source_base import MetadataAPISource
from .source_helpers import looks_like_repository_pdf_url

logger = get_logger(__name__)


class SemanticScholarSource(MetadataAPISource):
    """Semantic Scholar open-access source."""

    _PDFFT_MARKER = "/pdfft"

    def __init__(
        self,
        timeout: int = 30,
        *,
        api_key: str | None = None,
        fast_fail: bool = False,
    ):
        self.api_key = (api_key or "").strip() or None
        headers = {"x-api-key": self.api_key} if self.api_key else None
        self._configure_api_client(
            timeout,
            fast_fail,
            "scihub-cli/1.0 (Semantic Scholar OA lookup)",
            headers=headers,
        )
        self.base_url = "https://api.semanticscholar.org/graph/v1/paper"

    @property
    def name(self) -> str:
        return "Semantic Scholar"

    def _fetch_from_api(self, doi: str) -> dict[str, Any] | None:
        paper_id = f"DOI:{doi}"
        url = f"{self.base_url}/{quote(paper_id, safe=':')}"
        params = {"fields": "title,year,venue,url,isOpenAccess,openAccessPdf"}
        try:
            data = self._request_json(url, doi, params, cooldown_on_fast_fail=True) or {}
            if not isinstance(data, dict):
                raise TypeError("Expected an object response")
            is_oa = bool(data.get("isOpenAccess"))
            open_pdf = data.get("openAccessPdf") or {}
            pdf_url = open_pdf.get("url") if isinstance(open_pdf, dict) else None
            landing_candidates: list[str] = []
            if isinstance(pdf_url, str) and not self._looks_like_pdf_url(pdf_url):
                landing_candidates.append(pdf_url)
                pdf_url = None
            elif not isinstance(pdf_url, str):
                pdf_url = None

            if not pdf_url and is_oa:
                pdf_url = self._landing_fallback(landing_candidates)

            return {
                "title": data.get("title") or "",
                "year": data.get("year"),
                "journal": data.get("venue") or "",
                "is_oa": is_oa,
                "pdf_url": pdf_url,
                "source": "Semantic Scholar",
            }
        except (KeyError, ValueError, TypeError) as error:
            logger.warning("[Semantic Scholar] Error parsing response for %s: %s", doi, error)
            raise PermanentError(f"Parse error: {error}") from error

    @staticmethod
    def _allow_landing(url: str) -> bool:
        return "semanticscholar.org" not in urlparse(
            url
        ).netloc.lower() and should_try_html_landing(url)

    @staticmethod
    def _looks_like_pdf_url(url: str) -> bool:
        return looks_like_repository_pdf_url(url, landing_markers=("semanticscholar.org",))
