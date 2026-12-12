"""
BASE OAI-PMH source implementation.

Uses the BASE OAI-PMH interface (IP-restricted) to resolve DOIs to OA links.
"""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from typing import Any

import requests

from ..utils.logging import get_logger
from ..utils.retry import (
    PermanentError,
    RetryableError,
)
from .api_source_base import MetadataAPISource
from .source_helpers import looks_like_repository_pdf_url

logger = get_logger(__name__)


class BASESource(MetadataAPISource):
    """BASE open-access source (OAI-PMH interface)."""

    _RESTRICTED_COOLDOWN_SECONDS = 3600

    def __init__(self, timeout: int = 30, *, fast_fail: bool = False):
        self._configure_api_client(
            timeout, fast_fail, "scihub-cli/1.0 (BASE OAI lookup)", pool_size=16
        )
        self.base_url = "http://oai.base-search.net/oai"
        self._restricted_until: float | None = None

    @property
    def name(self) -> str:
        return "BASE"

    def _is_restricted(self) -> bool:
        return self._restricted_until is not None and time.monotonic() < self._restricted_until

    def _skip_rate_limited_fetch(self) -> bool:
        if not self._is_restricted():
            return False
        logger.info("[BASE] Skipping API due to restricted access cooldown")
        return True

    def _fetch_from_api(self, doi: str) -> dict[str, Any] | None:
        params_primary = {
            "verb": "ListRecords",
            "metadataPrefix": "base_dc",
            "set": f'oa:1+doi:"{doi}"',
        }
        params_fallback = {
            "verb": "ListRecords",
            "metadataPrefix": "base_dc",
            "set": f'doi:"{doi}"',
        }
        for params in (params_primary, params_fallback):
            try:
                response = self.session.get(self.base_url, params=params, timeout=self.timeout)
            except requests.Timeout as e:
                raise RetryableError("Request timeout") from e
            except requests.RequestException as e:
                raise RetryableError(f"Request error: {e}") from e

            if response.status_code == 403:
                self._restricted_until = time.monotonic() + self._RESTRICTED_COOLDOWN_SECONDS
                raise PermanentError("Access denied (403)")
            if response.status_code == 429:
                raise RetryableError("Rate limited")
            if response.status_code >= 500:
                raise RetryableError(f"Server error {response.status_code}")
            if response.status_code != 200:
                raise PermanentError(f"Unexpected status {response.status_code}")

            try:
                root = ET.fromstring(response.text)
            except ET.ParseError as e:
                raise PermanentError(f"Parse error: {e}") from e

            error = root.find(".//{*}error")
            if error is not None:
                code = (error.attrib.get("code") or "").lower()
                if code == "restrictedinterface":
                    self._restricted_until = time.monotonic() + self._RESTRICTED_COOLDOWN_SECONDS
                    raise PermanentError("Restricted interface")
                if code == "norecordsmatch":
                    continue
                if code == "badargument":
                    continue
                raise PermanentError(f"OAI error: {code or 'unknown'}")

            records = root.findall(".//{*}record")
            if not records:
                continue

            for record in records:
                metadata_elem = record.find(".//{*}metadata")
                if metadata_elem is None:
                    continue

                urls = self._extract_urls_from_metadata(metadata_elem)
                pdf_url = next((url for url in urls if self._looks_like_pdf_url(url)), None)
                if not pdf_url:
                    pdf_url = self._landing_fallback(urls)
                if pdf_url:
                    return {
                        "title": "",
                        "year": None,
                        "journal": "",
                        "is_oa": True,
                        "pdf_url": pdf_url,
                        "source": "BASE",
                    }

        raise PermanentError("DOI not found")

    @staticmethod
    def _extract_urls_from_metadata(metadata_elem: ET.Element) -> list[str]:
        urls: list[str] = []
        for elem in metadata_elem.iter():
            if not elem.tag.lower().endswith(("identifier", "link", "url")):
                continue
            text = (elem.text or "").strip()
            if text.startswith("http://") or text.startswith("https://"):
                urls.append(text)
        return urls

    @staticmethod
    def _looks_like_pdf_url(url: str) -> bool:
        return looks_like_repository_pdf_url(url)
