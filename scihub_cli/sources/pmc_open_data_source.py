"""Resolve current, open-access PDFs in NLM's public PMC dataset."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import requests

from ..core.doi_processor import DOIProcessor
from ..utils.host_throttle import HostThrottle
from ..utils.logging import get_logger
from ..utils.retry import parse_retry_after
from .base import PaperSource

logger = get_logger(__name__)


class PMCOpenDataSource(PaperSource):
    """Use the PMC ID Converter and the matching version's public file manifest."""

    _CONVERTER = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
    _BUCKET = "pmc-oa-opendata"
    _BASE = f"https://{_BUCKET}.s3.amazonaws.com"

    def __init__(self, timeout: int = 5):
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "scihub-cli (PMC Open Data)"})
        self._metadata_cache: dict[str, dict] = {}

    @property
    def name(self) -> str:
        return "PMC Open Data"

    def can_handle(self, identifier: str) -> bool:
        return DOIProcessor._is_valid_doi(identifier) or bool(
            DOIProcessor.extract_pmc_id(identifier)
        )

    def _get_json(self, url: str, params: dict | None = None) -> dict:
        HostThrottle.wait_for_slot(url, interval_seconds=0.35)
        response = self.session.get(url, params=params, timeout=self.timeout)
        if response.status_code == 429:
            delay = parse_retry_after(response.headers.get("Retry-After"))
            HostThrottle.defer(url, delay if delay is not None else 1.0)
        if response.status_code != 200:
            return {}
        data = response.json()
        return data if isinstance(data, dict) else {}

    def _current_version(self, identifier: str) -> str | None:
        # Version 1 may be absent, or may be a manuscript rather than the
        # published paper. Use the current version identified by PMC.
        data = self._get_json(
            self._CONVERTER,
            {"ids": identifier, "format": "json", "versions": "yes", "tool": "scihub-cli"},
        )
        records = data.get("records")
        if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
            return None
        record = records[0]
        pmcid = record.get("pmcid")
        if not isinstance(pmcid, str) or not re.fullmatch(r"PMC[0-9]+", pmcid):
            return None
        if identifier.startswith("PMC"):
            if identifier != pmcid:
                return None
        elif identifier.lower() != str(record.get("doi")).lower():
            return None
        versions = record.get("versions")
        if not isinstance(versions, list):
            return None
        for version in versions:
            if not isinstance(version, dict) or version.get("current") is not True:
                continue
            key = version.get("pmcid")
            if isinstance(key, str) and re.fullmatch(rf"{pmcid}\.[1-9][0-9]*", key):
                return key
        return None

    def get_pdf_url(self, identifier: str) -> str | None:
        pmcid = DOIProcessor.extract_pmc_id(identifier)
        if not pmcid and not DOIProcessor._is_valid_doi(identifier):
            return None
        if identifier in self._metadata_cache:
            return self._metadata_cache[identifier]["pdf_url"]
        try:
            key = self._current_version(pmcid or identifier)
            if not key:
                return None
            manifest = self._get_json(f"{self._BASE}/{key}/{key}.json")
            article, version = key.split(".")
            if (
                manifest.get("pmcid") != article
                or str(manifest.get("version")) != version
                or manifest.get("is_pmc_openaccess") is not True
                or (not pmcid and str(manifest.get("doi")).lower() != identifier.lower())
            ):
                return None

            # Only accept the main article PDF for this exact version. The
            # manifest's S3 query contains a checksum, not an HTTP parameter.
            pdf = manifest.get("pdf_url")
            if not isinstance(pdf, str):
                return None
            location = urlsplit(pdf)
            if (location.scheme, location.netloc, location.path) != (
                "s3",
                self._BUCKET,
                f"/{key}/{key}.pdf",
            ):
                return None
            url = f"{self._BASE}{location.path}"
            year = re.search(r"\b(?:19|20)\d{2}\b", str(manifest.get("citation", "")))
            self._metadata_cache[identifier] = {
                "title": manifest.get("title"),
                "year": int(year[0]) if year else None,
                "doi": manifest.get("doi"),
                "pmcid": article,
                "pdf_url": url,
                "source": self.name,
            }
            return url
        except (requests.RequestException, ValueError) as exc:
            logger.debug("[PMC Open Data] Lookup failed for %s: %s", identifier, exc)
            return None

    def get_metadata(self, identifier: str) -> dict | None:
        return self._metadata_cache.get(identifier)
