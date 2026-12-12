"""
arXiv source implementation.
"""

import re
import xml.etree.ElementTree as ET

import requests

from ..core.doi_processor import DOIProcessor
from ..utils.logging import get_logger
from ..utils.retry import (
    APIRetryConfig,
    PermanentError,
    RetryableError,
)
from .base import PaperSource
from .source_helpers import fetch_cached_metadata

logger = get_logger(__name__)


class ArxivSource(PaperSource):
    """arXiv preprint source."""

    def __init__(self, timeout: int = 30):
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "scihub-cli/1.0"})

        self._metadata_cache: dict[str, dict | None] = {}
        self.retry_config = APIRetryConfig()

    @property
    def name(self) -> str:
        return "arXiv"

    def can_handle(self, identifier: str) -> bool:
        """Accept the same arXiv IDs, URLs and assigned DOIs as batch deduplication."""
        return DOIProcessor.extract_arxiv_id(identifier) is not None

    def get_pdf_url(self, identifier: str) -> str | None:
        """Let the download layer validate the PDF in one GET, without a HEAD preflight."""
        arxiv_id = DOIProcessor.extract_arxiv_id(identifier)
        return f"https://arxiv.org/pdf/{arxiv_id}" if arxiv_id else None

    def get_metadata(self, identifier: str) -> dict[str, str] | None:
        arxiv_id = DOIProcessor.extract_arxiv_id(identifier)
        if not arxiv_id:
            return None

        logger.debug(f"[arXiv] Fetching metadata for {arxiv_id}")
        return fetch_cached_metadata(
            self._metadata_cache,
            arxiv_id,
            lambda: self._fetch_from_api(arxiv_id),
            self.retry_config,
            f"arXiv API for {arxiv_id}",
            logger=logger,
        )

    def _fetch_from_api(self, arxiv_id: str) -> dict[str, str] | None:
        try:
            response = self.session.get(
                "https://export.arxiv.org/api/query",
                params={"id_list": arxiv_id, "max_results": 1},
                timeout=self.timeout,
            )
            if response.status_code != 200:
                if response.status_code == 429:
                    logger.warning("[arXiv] Rate limited for %s", arxiv_id)
                    raise RetryableError("Rate limited")
                if response.status_code >= 500:
                    logger.warning("[arXiv] Server error %s for %s", response.status_code, arxiv_id)
                    raise RetryableError(f"Server error {response.status_code}")
                logger.warning("[arXiv] API returned %s for %s", response.status_code, arxiv_id)
                raise PermanentError(f"Unexpected status {response.status_code}")

            root = ET.fromstring(response.content)
            ns = {"atom": "http://www.w3.org/2005/Atom"}
            entry = root.find("atom:entry", ns)
            if entry is None:
                logger.debug("[arXiv] No entry found for %s", arxiv_id)
                raise PermanentError("arXiv ID not found")

            title = entry.findtext("atom:title", default="", namespaces=ns).strip()
            published = entry.findtext("atom:published", default="", namespaces=ns)
            year_match = re.match(r"(\d{4})", published)
            return {
                "title": title,
                "year": int(year_match.group(1)) if year_match else None,
                "source": "arXiv",
            }
        except requests.Timeout as error:
            logger.warning("[arXiv] Request timeout for %s", arxiv_id)
            raise RetryableError("Request timeout") from error
        except requests.RequestException as error:
            logger.warning("[arXiv] Request error for %s: %s", arxiv_id, error)
            raise RetryableError(f"Request error: {error}") from error
        except (RetryableError, PermanentError):
            raise
        except Exception as error:
            logger.warning("[arXiv] Error parsing response for %s: %s", arxiv_id, error)
            raise PermanentError(f"Parse error: {error}") from error
