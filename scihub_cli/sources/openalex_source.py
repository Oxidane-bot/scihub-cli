"""
OpenAlex source implementation.
"""

from __future__ import annotations

from typing import Any

from ..utils.logging import get_logger
from ..utils.retry import PermanentError
from .api_source_base import MetadataAPISource
from .source_helpers import http_url_host, normalize_doi

logger = get_logger(__name__)


class OpenAlexSource(MetadataAPISource):
    """OpenAlex open-access source."""

    _REQUIRE_OA_FLAG = True

    def __init__(
        self,
        timeout: int = 30,
        *,
        email: str | None = None,
        api_key: str | None = None,
        fast_fail: bool = False,
    ):
        self._configure_api_client(timeout, fast_fail, "scihub-cli/1.0 (OpenAlex OA lookup)")
        self.email = (email or "").strip() or None
        self.api_key = (api_key or "").strip() or None
        self.base_url = "https://api.openalex.org/works"

    @property
    def name(self) -> str:
        return "OpenAlex"

    def _fetch_from_api(self, doi: str) -> dict[str, Any] | None:
        try:
            params = {
                "filter": f"doi:{doi}",
                "per-page": 1,
                "select": (
                    "id,doi,title,display_name,publication_year,"
                    "open_access,best_oa_location,primary_location,locations"
                ),
            }
            if self.email:
                params["mailto"] = self.email
            if self.api_key:
                params["api_key"] = self.api_key

            data = self._request_json(self.base_url, doi, params, cooldown_on_fast_fail=True)

            results = data.get("results") or []
            if not isinstance(results, list) or not results:
                raise PermanentError("DOI not found")
            work = results[0] or {}
            returned_doi = work.get("doi")
            if returned_doi and normalize_doi(returned_doi) != normalize_doi(doi):
                raise PermanentError("DOI mismatch")

            open_access = work.get("open_access") or {}
            is_oa = bool(open_access.get("is_oa"))
            oa_status = open_access.get("oa_status") or ""

            best_oa = work.get("best_oa_location") or {}
            locations = work.get("locations") or []
            alternate_candidates: list[str] = []
            landing_candidates: list[str] = []
            pdf_url = best_oa.get("pdf_url")
            if pdf_url and not self._looks_like_pdf_url(pdf_url):
                if isinstance(pdf_url, str):
                    landing_candidates.append(pdf_url)
                pdf_url = None
            if not pdf_url:
                oa_url = open_access.get("oa_url")
                if isinstance(oa_url, str) and oa_url:
                    if self._looks_like_pdf_url(oa_url):
                        pdf_url = oa_url
                    else:
                        landing_candidates.append(oa_url)

            for location in locations if isinstance(locations, list) else []:
                if not isinstance(location, dict):
                    continue
                candidate = location.get("pdf_url")
                valid_pdf = self._looks_like_pdf_url(candidate)
                if location.get("is_oa") is True and valid_pdf:
                    alternate_candidates.append(candidate)
                if pdf_url or location.get("is_oa") is False:
                    continue
                if valid_pdf:
                    pdf_url = candidate
                    continue
                landing = location.get("landing_page_url")
                if isinstance(landing, str) and landing:
                    if self._looks_like_pdf_url(landing):
                        pdf_url = landing
                    else:
                        landing_candidates.append(landing)
            primary_location = work.get("primary_location") or {}
            source = primary_location.get("source") or {}
            year = work.get("publication_year")
            if not pdf_url and is_oa:
                for landing in (
                    best_oa.get("landing_page_url"),
                    best_oa.get("url"),
                    primary_location.get("landing_page_url"),
                ):
                    if landing:
                        landing_candidates.append(landing)
                pdf_url = self._landing_fallback(landing_candidates)
            metadata = {
                "title": work.get("title") or work.get("display_name") or "",
                "year": int(year) if year else None,
                "journal": source.get("display_name", ""),
                "is_oa": is_oa,
                "oa_status": oa_status,
                "pdf_url": pdf_url,
                "openalex_id": work.get("id"),
                "source": "OpenAlex",
            }
            return self._prepare_pdf_metadata(metadata, alternate_candidates)
        except (KeyError, ValueError, TypeError) as e:
            logger.warning(f"[OpenAlex] Error parsing response for {doi}: {e}")
            raise PermanentError(f"Parse error: {e}") from e

    @staticmethod
    def _looks_like_pdf_url(url: str) -> bool:
        if not http_url_host(url):
            return False
        lowered = url.lower()
        if lowered.endswith(".pdf"):
            return True
        return any(
            token in lowered
            for token in ("/pdf", "/download/", "blobtype=pdf", "content/pdf", "/article-pdf/")
        )
