"""
Main Sci-Hub client providing high-level interface with multi-source support.
"""

import os
import re
import time
from collections import deque
from collections.abc import Callable
from copy import copy
from dataclasses import dataclass
from functools import lru_cache
from html import unescape
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

from .config.domains import (
    ACADEMIC_HOST_HINTS,
    ACADEMIC_PATH_HINTS,
    NON_ACADEMIC_HOST_EXTRA_MARKERS,
    NON_ACADEMIC_PATH_HINTS,
)
from .config.settings import settings
from .converters.pdf_to_md import PdfToMarkdownConverter
from .core.doi_processor import DOIProcessor
from .core.downloader import FileDownloader
from .core.file_manager import FileManager
from .core.identifier_classifier import (
    extract_identifier_from_line,
    is_probably_academic_identifier,
    is_retryable_identifier,
    select_best_identifier_variant,
    select_retry_identifier,
    should_fast_fail_url,
    should_retry_sources_after_download_failure,
)
from .core.mirror_manager import MirrorManager
from .core.parser import ContentParser
from .core.resume import ResumeCache
from .core.source_manager import SourceManager
from .models import DownloadProgress, DownloadResult, ProgressCallback
from .network.session import BasicSession
from .sources.arxiv_source import ArxivSource
from .sources.core_source import CORESource
from .sources.direct_pdf_source import DirectPDFSource
from .sources.europe_pmc_oa_source import EuropePMCOASource
from .sources.europe_pmc_source import EuropePMCSource
from .sources.html_landing_source import HTMLLandingSource
from .sources.openaire_source import OpenAireSource
from .sources.openalex_source import OpenAlexSource
from .sources.osti_source import OSTISource
from .sources.pmc_open_data_source import PMCOpenDataSource
from .sources.pmc_source import PMCSource
from .sources.scihub_source import SciHubSource
from .sources.unpaywall_source import UnpaywallSource
from .utils.logging import get_logger
from .utils.retry import RetryConfig

logger = get_logger(__name__)

# A source lookup can return a stale or temporarily unavailable endpoint.  A
# small, explicit cap lets us move through a couple of alternate providers
# without turning a single paper into an unbounded retry loop.
MAX_SOURCE_FALLBACK_ROUNDS = 2


@dataclass(slots=True)
class _BatchGroup:
    representative: str
    entries: list[tuple[int, str, str]]


class SciHubClient:
    """Main client interface with multi-source support (Sci-Hub, Unpaywall, arXiv, CORE)."""

    _ACADEMIC_HOST_HINTS = ACADEMIC_HOST_HINTS
    _ACADEMIC_ONLY_EXTRA_NON_ACADEMIC_HOST_MARKERS = NON_ACADEMIC_HOST_EXTRA_MARKERS
    _ACADEMIC_PATH_HINTS = ACADEMIC_PATH_HINTS
    _NON_ACADEMIC_PATH_HINTS = NON_ACADEMIC_PATH_HINTS

    def __init__(
        self,
        output_dir: str = None,
        mirrors: list[str] = None,
        timeout: int = None,
        retries: int = None,
        email: str = None,
        mirror_manager: MirrorManager = None,
        parser: ContentParser = None,
        file_manager: FileManager = None,
        downloader: FileDownloader = None,
        source_manager: SourceManager = None,
        convert_to_md: bool = False,
        md_output_dir: str | None = None,
        md_backend: str = "pymupdf4llm",
        md_strict: bool = True,
        md_overwrite: bool = False,
        md_converter: PdfToMarkdownConverter | None = None,
        trace_html: bool = False,
        trace_html_dir: str | None = None,
        trace_html_max_chars: int = 2_000_000,
        enable_core: bool = False,
        fast_fail: bool = False,
        download_deadline_seconds: float | None = None,
        academic_only: bool = False,
        resume: bool = False,
    ):
        """Initialize client with optional dependency injection."""

        # Configuration
        self.output_dir = output_dir or settings.output_dir
        self.timeout = timeout or settings.timeout
        self.retry_config = RetryConfig(max_attempts=retries or settings.retries)
        self.email = email or settings.email

        self.convert_to_md = convert_to_md
        self.md_output_dir = md_output_dir
        self.md_backend = md_backend
        self.md_strict = md_strict
        self.md_overwrite = md_overwrite
        self.md_converter = md_converter
        self.trace_html = trace_html
        self.trace_html_dir = trace_html_dir
        self.trace_html_max_chars = trace_html_max_chars
        self.enable_core = enable_core
        self.fast_fail = fast_fail
        self.download_deadline_seconds = download_deadline_seconds
        self.academic_only = academic_only
        self.resume_cache = ResumeCache(self.output_dir) if resume else None
        self._pii_doi_cache: dict[str, str | None] = {}

        # Dependency injection with defaults
        self.mirror_manager = mirror_manager or MirrorManager(mirrors, self.timeout)
        self.parser = parser or ContentParser()
        self.file_manager = file_manager or FileManager(self.output_dir)
        self.downloader = downloader or FileDownloader(
            BasicSession(self.timeout),
            timeout=self.timeout,
            fast_fail=self.fast_fail,
            retries=retries,
            download_deadline_seconds=self.download_deadline_seconds,
        )

        # DOI processor (stateless)
        self.doi_processor = DOIProcessor()

        # Multi-source support
        if source_manager is None:
            # Initialize paper sources
            sources = []
            if self.mirror_manager.mirrors:
                sources.append(
                    SciHubSource(
                        mirror_manager=self.mirror_manager,
                        parser=self.parser,
                        doi_processor=self.doi_processor,
                        downloader=self.downloader,
                    )
                )

            # Direct URL sources: enable direct PDF and PMC handling for URL inputs
            sources.insert(0, HTMLLandingSource(downloader=self.downloader))
            sources.insert(0, PMCSource(downloader=self.downloader))
            sources.insert(0, DirectPDFSource())

            # arXiv: Free and open, always enabled (high priority for preprints)
            sources.insert(0, ArxivSource(timeout=self.timeout))

            # OSTI: DOE technical report DOIs (10.2172)
            sources.insert(0, OSTISource())

            # OpenAlex: OA metadata + PDF links, no email required
            sources.insert(
                0,
                OpenAlexSource(
                    timeout=self.timeout,
                    email=self.email,
                    api_key=settings.openalex_api_key,
                    fast_fail=self.fast_fail,
                ),
            )

            # Europe PMC: OA discovery for biomedical literature (no email required)
            sources.insert(
                0,
                EuropePMCSource(timeout=self.timeout, fast_fail=self.fast_fail),
            )
            sources.insert(
                0,
                EuropePMCOASource(timeout=self.timeout, fast_fail=self.fast_fail),
            )

            # Only enable Unpaywall when email is provided
            if self.email:
                sources.insert(
                    0,
                    UnpaywallSource(
                        email=self.email, timeout=self.timeout, fast_fail=self.fast_fail
                    ),
                )

            # CORE does not require email, keep as OA fallback (unless explicitly disabled)
            if self.enable_core:
                sources.append(CORESource(api_key=settings.core_api_key, timeout=self.timeout))
            else:
                logger.info("CORE source disabled by configuration")

            sources.append(PMCOpenDataSource(timeout=min(5, self.timeout)))
            # OpenAIRE is a sequential fallback after faster OA sources.
            sources.append(OpenAireSource(timeout=self.timeout, fast_fail=self.fast_fail))

            self.source_manager = SourceManager(
                sources=sources,
                year_threshold=settings.year_threshold,
                enable_year_routing=settings.enable_year_routing,
                max_workers=2,
            )
        else:
            self.source_manager = source_manager

    def download_paper(
        self, identifier: str, progress_callback: ProgressCallback | None = None
    ) -> DownloadResult:
        """
        Download a paper given its DOI or URL.

        Uses fine-grained retry at lower layers (download, API calls).
        No coarse-grained retry at this level.
        """
        try:
            cleaned_identifier = extract_identifier_from_line(identifier)
            if cleaned_identifier:
                identifier = cleaned_identifier

            doi = self.doi_processor.normalize_doi(identifier)
            logger.info(f"Downloading paper: {doi}")

            if self.fast_fail and should_fast_fail_url(identifier, doi):
                error = "Fast-fail: non-academic or non-document URL"
                logger.error(error)
                return DownloadResult(
                    identifier=identifier,
                    normalized_identifier=doi,
                    success=False,
                    error=error,
                )

            if self.resume_cache is not None:
                started = time.time()
                cached = self.resume_cache.lookup(identifier)
                if cached is not None:
                    md_path, md_success, md_error = self._maybe_convert_pdf(cached.path)
                    if progress_callback:
                        progress_callback(
                            DownloadProgress(
                                identifier=identifier,
                                url=Path(cached.path).as_uri(),
                                bytes_downloaded=cached.size,
                                total_bytes=cached.size,
                                done=True,
                            )
                        )
                    logger.info("Reusing verified local PDF for %s", doi)
                    return DownloadResult(
                        identifier=identifier,
                        normalized_identifier=doi,
                        success=True,
                        file_path=cached.path,
                        file_size=cached.size,
                        source="local-resume",
                        download_time=time.time() - started,
                        md_path=md_path,
                        md_success=md_success,
                        md_error=md_error,
                    )

            return self._download_single_paper(
                identifier=identifier,
                normalized_identifier=doi,
                progress_callback=progress_callback,
            )
        except Exception as e:
            logger.error(f"Download failed for {identifier}: {e}")
            return DownloadResult(
                identifier=identifier,
                normalized_identifier=identifier,
                success=False,
                error=str(e),
            )

    def _download_single_paper(
        self,
        identifier: str,
        normalized_identifier: str,
        progress_callback: ProgressCallback | None = None,
    ) -> DownloadResult:
        """
        Single download attempt using multi-source manager.

        Gets URL and metadata in one pass to avoid duplicate API calls.
        """
        start_time = time.time()
        html_events: list[dict[str, Any]] = []
        if (
            normalized_identifier.startswith("http")
            and "sciencedirect.com" in normalized_identifier.lower()
        ):
            try:
                resolved = self._resolve_sciencedirect_pii_to_doi(normalized_identifier)
            except Exception as e:
                logger.debug(f"Failed to resolve ScienceDirect PII: {e}")
                resolved = None
            if resolved:
                logger.info(f"Resolved ScienceDirect PII to DOI: {resolved}")
                normalized_identifier = resolved

        def _build_result(
            *,
            success: bool,
            file_path: str | None = None,
            file_size: int | None = None,
            metadata: dict | None = None,
            source: str | None = None,
            download_url: str | None = None,
            error: str | None = None,
            md_path: str | None = None,
            md_success: bool | None = None,
            md_error: str | None = None,
            source_attempts: list[dict[str, Any]] | None = None,
            html_snapshots: list[dict[str, Any]] | None = None,
        ) -> DownloadResult:
            title = metadata.get("title") if isinstance(metadata, dict) else None
            year = metadata.get("year") if isinstance(metadata, dict) else None
            return DownloadResult(
                identifier=identifier,
                normalized_identifier=normalized_identifier,
                success=success,
                file_path=file_path,
                file_size=file_size,
                source=source,
                metadata=metadata,
                title=title,
                year=year,
                download_url=download_url,
                download_time=time.time() - start_time,
                error=error,
                md_path=md_path,
                md_success=md_success,
                md_error=md_error,
                source_attempts=source_attempts,
                html_snapshots=html_snapshots,
            )

        def _collect_html_snapshot(snapshot: dict[str, Any]) -> None:
            if self.trace_html:
                html_events.append(dict(snapshot))

        source_attempts: list[dict[str, Any]]
        download_url, metadata, source, source_attempts = (
            self._query_sources_with_identifier_fallback(
                identifier=identifier,
                normalized_identifier=normalized_identifier,
                html_snapshot_callback=_collect_html_snapshot if self.trace_html else None,
            )
        )

        if not download_url:
            error = f"Could not find PDF URL for {normalized_identifier} from any source"
            logger.error(error)
            return _build_result(
                success=False,
                metadata=metadata,
                source=source,
                error=error,
                source_attempts=source_attempts,
                html_snapshots=self._persist_html_snapshots(identifier, html_events),
            )

        progress_state = {"bytes": 0, "total": None}
        active_download_url = {"url": download_url}

        def _handle_progress(bytes_downloaded: int, total_bytes: int | None) -> None:
            progress_state["bytes"] = bytes_downloaded
            progress_state["total"] = total_bytes
            if progress_callback:
                progress_callback(
                    DownloadProgress(
                        identifier=identifier,
                        url=active_download_url["url"],
                        bytes_downloaded=bytes_downloaded,
                        total_bytes=total_bytes,
                        done=False,
                    )
                )

        # Download the PDF (with automatic retry at download layer)
        success = False
        error_msg: str | None = None
        attempted_errors: list[tuple[str, str]] = []
        tried_download_urls: set[str] = set()

        attempted_sources: set[str] = set()
        max_fallback_rounds = MAX_SOURCE_FALLBACK_ROUNDS
        fallback_round = 0
        reserved_output_path: str | None = None

        def _release_reserved_output(*, remove_file: bool) -> None:
            """Release the current output reservation, if the file manager supports it."""
            nonlocal reserved_output_path
            if reserved_output_path is None:
                return

            path = reserved_output_path
            reserved_output_path = None
            release = getattr(self.file_manager, "release_output_path", None)
            if callable(release):
                release(path, remove_file=remove_file)

        while True:
            all_download_candidates = self._collect_download_candidates(
                primary_url=download_url,
                source=source,
                metadata=metadata,
                source_attempts=source_attempts,
            )
            if not all_download_candidates:
                error = f"No valid download URL candidates for {normalized_identifier}"
                logger.error(error)
                return _build_result(
                    success=False,
                    metadata=metadata,
                    source=source,
                    download_url=download_url,
                    error=error,
                    source_attempts=source_attempts,
                    html_snapshots=self._persist_html_snapshots(identifier, html_events),
                )

            # Source metadata is cumulative across fallback rounds.  Do not
            # download a URL again when a provider ignores ``exclude_sources``
            # or re-advertises a URL already exercised in an earlier round.
            download_candidates = [
                candidate
                for candidate in all_download_candidates
                if (normalized_candidate := self._normalize_download_candidate(candidate))
                and normalized_candidate not in tried_download_urls
            ]
            if not download_candidates:
                error_msg = "No untried download URL candidates remain"
                source_attempts.append(
                    {
                        "source": source or "source_manager",
                        "phase": "download",
                        "status": "skipped",
                        "reason": "all_candidates_already_tried",
                        "tried_urls": sorted(tried_download_urls),
                    }
                )
                logger.warning(error_msg)
                break
            logger.debug(
                f"Download URL candidates ({len(download_candidates)}): {download_candidates}"
            )

            # Generate filename from metadata if available
            filename = self._generate_filename(normalized_identifier, metadata)
            reserve = getattr(self.file_manager, "reserve_output_path", None)
            if callable(reserve):
                output_path = reserve(filename)
                reserved_output_path = output_path
            else:
                # Keep compatibility with custom FileManager implementations that
                # predate collision-safe reservations.
                output_path = self.file_manager.get_output_path(filename)

            success = False
            error_msg = None
            round_errors: list[tuple[str, str]] = []
            active_download_url["url"] = download_candidates[0]

            try:
                for index, candidate_url in enumerate(download_candidates, start=1):
                    active_download_url["url"] = candidate_url
                    normalized_candidate = self._normalize_download_candidate(candidate_url)
                    if normalized_candidate:
                        tried_download_urls.add(normalized_candidate)
                    candidate_source = self._source_for_candidate_url(
                        candidate_url,
                        fallback_source=source,
                        source_attempts=source_attempts,
                    )
                    if candidate_source:
                        attempted_sources.add(candidate_source)
                    logger.info(
                        f"Downloading via candidate URL ({index}/{len(download_candidates)}): {candidate_url}"
                    )
                    push_trace = getattr(self.downloader, "push_trace_context", None)
                    clear_trace = getattr(self.downloader, "clear_trace_context", None)
                    use_download_trace = (
                        self.trace_html and callable(push_trace) and callable(clear_trace)
                    )

                    if use_download_trace:
                        push_trace(
                            {
                                "identifier": normalized_identifier,
                                "source": candidate_source or "unknown_source",
                                "phase": "download",
                                "candidate_index": index,
                                "candidate_total": len(download_candidates),
                            },
                            html_snapshot_callback=_collect_html_snapshot,
                        )
                    try:
                        try:
                            success, error_msg = self.downloader.download_file(
                                candidate_url,
                                output_path,
                                progress_callback=_handle_progress if progress_callback else None,
                            )
                        except Exception as e:
                            success = False
                            error_msg = str(e)
                            logger.warning(
                                "Download failed for candidate URL %s: %s", candidate_url, e
                            )
                    finally:
                        if use_download_trace:
                            clear_trace()
                    if success:
                        if self.file_manager.validate_file(output_path):
                            download_url = candidate_url
                            source = candidate_source or source
                            _release_reserved_output(remove_file=False)
                            break

                        error_msg = "Downloaded file validation failed"
                        logger.error(error_msg)
                        if os.path.exists(output_path):
                            os.unlink(output_path)
                        success = False

                    if "sci-hub" in candidate_url.lower():
                        logger.warning("Sci-Hub download failed, invalidating mirror cache")
                        scihub = [
                            s for s in self.source_manager.sources.values() if s.name == "Sci-Hub"
                        ]
                        if scihub:
                            scihub[0].mirror_manager.invalidate_cache()

                    failure_reason = error_msg or "Download failed"
                    source_attempts.append(
                        {
                            "source": candidate_source or source or "unknown_source",
                            "phase": "download",
                            "priority": index,
                            "status": "download_failed",
                            "url": candidate_url,
                            "error": failure_reason,
                        }
                    )
                    attempted_errors.append((candidate_url, failure_reason))
                    round_errors.append((candidate_url, failure_reason))
            except Exception:
                _release_reserved_output(remove_file=True)
                raise

            if success:
                break

            # No candidate produced a valid file.  Remove the reservation and any
            # partial output before trying another source or returning failure.
            _release_reserved_output(remove_file=True)

            if fallback_round >= max_fallback_rounds or not any(
                should_retry_sources_after_download_failure(reason) for _, reason in round_errors
            ):
                break

            retry_identifier = select_retry_identifier(normalized_identifier, metadata)
            if not is_retryable_identifier(retry_identifier):
                break

            # Every candidate in this round has been exercised.  Mark the
            # source names represented by their query attempts so the next
            # lookup cannot hand the same failed provider back to us.
            attempted_sources.update(
                self._source_names_for_candidates(
                    download_candidates,
                    fallback_source=source,
                    source_attempts=source_attempts,
                )
            )
            # A sequential retry should reach providers that have not run yet.
            # Avoid replaying exhausted API lookups for the same identifier.
            if retry_identifier == identifier:
                attempted_sources.update(
                    attempt["source"]
                    for attempt in source_attempts
                    if attempt.get("status") == "no_result" and attempt.get("source")
                )

            fallback_round += 1
            logger.info(
                f"Retrying sources after download failure (round {fallback_round}/{max_fallback_rounds})"
            )
            source_attempts.append(
                {
                    "source": source or "source_manager",
                    "phase": "source_fallback",
                    "priority": fallback_round,
                    "status": "retrying",
                    "reason": "download_failure",
                    "error": error_msg or "Download failed",
                    "failed_candidates": [
                        {"url": url, "error": reason} for url, reason in round_errors
                    ],
                    "excluded_sources": sorted(attempted_sources),
                }
            )
            retry_result = self._query_source_manager(
                retry_identifier,
                html_snapshot_callback=_collect_html_snapshot if self.trace_html else None,
                exclude_sources=attempted_sources if attempted_sources else None,
                force_sequential=True,
            )
            retry_url, retry_metadata, retry_source, retry_attempts = retry_result
            if retry_attempts:
                source_attempts.extend(retry_attempts)
            if not retry_url:
                break
            download_url, metadata, source = retry_url, retry_metadata, retry_source

            if source and source in attempted_sources:
                # Custom source managers may ignore ``exclude_sources``.  A
                # repeated provider may still advertise a genuinely new URL,
                # so only stop when this lookup has no untried candidate.
                retry_candidates = self._collect_download_candidates(
                    primary_url=download_url,
                    source=source,
                    metadata=metadata,
                    source_attempts=source_attempts,
                )
                has_new_candidate = any(
                    (normalized_candidate := self._normalize_download_candidate(candidate))
                    and normalized_candidate not in tried_download_urls
                    for candidate in retry_candidates
                )
                if not has_new_candidate:
                    source_attempts.append(
                        {
                            "source": source,
                            "phase": "source_fallback",
                            "priority": fallback_round,
                            "status": "skipped",
                            "reason": "source_already_attempted",
                        }
                    )
                    break

        if progress_callback:
            progress_callback(
                DownloadProgress(
                    identifier=identifier,
                    url=active_download_url["url"],
                    bytes_downloaded=progress_state["bytes"],
                    total_bytes=progress_state["total"],
                    done=True,
                )
            )
        if not success:
            error_msg = error_msg or "Download failed"
            if len(attempted_errors) > 1:
                details = "; ".join(f"{url} => {reason}" for url, reason in attempted_errors)
                error_msg = f"{error_msg}. Tried {len(attempted_errors)} candidate URLs: {details}"
            logger.error(f"Failed to download {normalized_identifier}: {error_msg}")
            return _build_result(
                success=False,
                metadata=metadata,
                source=source,
                download_url=active_download_url["url"],
                error=error_msg,
                source_attempts=source_attempts,
                html_snapshots=self._persist_html_snapshots(identifier, html_events),
            )

        file_size = os.path.getsize(output_path)
        if self.resume_cache is not None:
            self.resume_cache.remember(identifier, output_path)
        md_path, md_success, md_error = self._maybe_convert_pdf(output_path)
        logger.info(f"Successfully downloaded {normalized_identifier} ({file_size} bytes)")
        return _build_result(
            success=True,
            file_path=output_path,
            file_size=file_size,
            metadata=metadata,
            source=source,
            download_url=download_url,
            md_path=md_path,
            md_success=md_success,
            md_error=md_error,
            source_attempts=source_attempts,
        )

    def _query_sources_with_identifier_fallback(
        self,
        *,
        identifier: str,
        normalized_identifier: str,
        html_snapshot_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[str | None, dict | None, str | None, list[dict[str, Any]]]:
        """
        Query URL-specific handlers with the original input before falling back to the
        normalized DOI/identifier chain.
        """
        lookup_candidates: list[str] = []
        for candidate in (identifier, normalized_identifier):
            cleaned = (candidate or "").strip()
            if cleaned and cleaned not in lookup_candidates:
                lookup_candidates.append(cleaned)

        combined_attempts: list[dict[str, Any]] = []
        combined_metadata: dict | None = None
        final_source: str | None = None

        for lookup_identifier in lookup_candidates:
            query_result = self._query_source_manager(
                lookup_identifier,
                html_snapshot_callback=html_snapshot_callback,
            )
            download_url, metadata, source, attempts = query_result
            if attempts:
                combined_attempts.extend(attempts)
            if metadata and not combined_metadata:
                combined_metadata = metadata
            if download_url:
                return download_url, metadata or combined_metadata, source, combined_attempts
            if source:
                final_source = source

        return None, combined_metadata, final_source, combined_attempts

    def _query_source_manager(
        self,
        lookup_identifier: str,
        *,
        html_snapshot_callback: Callable[[dict[str, Any]], None] | None = None,
        exclude_sources: set[str] | None = None,
        force_sequential: bool = False,
    ) -> tuple[str | None, dict | None, str | None, list[dict[str, Any]]]:
        """Query the configured source manager while preserving trace output when available."""
        if hasattr(self.source_manager, "get_pdf_url_with_metadata_and_trace"):
            return self.source_manager.get_pdf_url_with_metadata_and_trace(
                lookup_identifier,
                html_snapshot_callback=html_snapshot_callback,
                exclude_sources=exclude_sources,
                force_sequential=force_sequential,
            )

        download_url, metadata, source = self.source_manager.get_pdf_url_with_metadata(
            lookup_identifier
        )
        return download_url, metadata, source, []

    def _persist_html_snapshots(
        self, identifier: str, snapshots: list[dict[str, Any]]
    ) -> list[dict[str, Any]] | None:
        """
        Persist captured HTML snapshots to disk and return metadata records.

        Snapshots are only persisted when trace_html is enabled.
        """
        if not self.trace_html or not snapshots:
            return None

        base_dir = (
            Path(self.trace_html_dir)
            if self.trace_html_dir
            else Path(self.output_dir) / "trace-html"
        )
        identifier_dir = base_dir / self._safe_trace_token(identifier)
        identifier_dir.mkdir(parents=True, exist_ok=True)

        saved_records: list[dict[str, Any]] = []
        for index, snapshot in enumerate(snapshots, start=1):
            record = {k: v for k, v in snapshot.items() if k != "html"}

            raw_html = snapshot.get("html")
            html_text = raw_html if isinstance(raw_html, str) else None
            record["html_chars"] = len(html_text) if html_text is not None else 0

            status_part = str(
                snapshot.get("status_code") if snapshot.get("status_code") is not None else "na"
            )
            source_part = self._safe_trace_token(str(snapshot.get("source") or "unknown_source"))
            fetcher_part = self._safe_trace_token(str(snapshot.get("fetcher") or "requests"))

            if not html_text:
                record["file_path"] = None
                saved_records.append(record)
                continue

            truncated = False
            if len(html_text) > self.trace_html_max_chars:
                html_text = html_text[: self.trace_html_max_chars]
                truncated = True

            record["truncated"] = truncated
            target = identifier_dir / f"{index:03d}_{source_part}_{fetcher_part}_{status_part}.html"
            try:
                target.write_text(html_text, encoding="utf-8", errors="ignore")
                record["file_path"] = str(target)
            except Exception as e:
                record["file_path"] = None
                record["snapshot_error"] = str(e)

            saved_records.append(record)

        return saved_records

    @staticmethod
    def _safe_trace_token(value: str) -> str:
        cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", value).strip("._-")
        if not cleaned:
            return "unknown"
        return cleaned[:120]

    def _source_for_candidate_url(
        self,
        candidate_url: str,
        *,
        fallback_source: str | None,
        source_attempts: list[dict[str, Any]] | None,
    ) -> str | None:
        """Resolve the source that advertised a candidate download URL."""
        normalized_candidate = self._normalize_download_candidate(candidate_url)
        if normalized_candidate and source_attempts:
            for attempt in source_attempts:
                if not isinstance(attempt, dict):
                    continue
                advertised_raw = attempt.get("pdf_url")
                if not isinstance(advertised_raw, str):
                    continue
                advertised_url = self._normalize_download_candidate(advertised_raw)
                if advertised_url == normalized_candidate:
                    advertised_source = attempt.get("source")
                    if isinstance(advertised_source, str) and advertised_source:
                        return advertised_source
        return fallback_source

    def _source_names_for_candidates(
        self,
        candidate_urls: list[str],
        *,
        fallback_source: str | None,
        source_attempts: list[dict[str, Any]] | None,
    ) -> set[str]:
        """Return providers whose advertised URLs were tried in a round."""
        source_names: set[str] = set()
        if fallback_source:
            source_names.add(fallback_source)

        normalized_candidates = {
            normalized
            for candidate in candidate_urls
            if (normalized := self._normalize_download_candidate(candidate))
        }
        if not normalized_candidates or not source_attempts:
            return source_names

        for attempt in source_attempts:
            if not isinstance(attempt, dict):
                continue
            advertised_raw = attempt.get("pdf_url")
            if not isinstance(advertised_raw, str):
                continue
            advertised_url = self._normalize_download_candidate(advertised_raw)
            advertised_source = attempt.get("source")
            if (
                advertised_url in normalized_candidates
                and isinstance(advertised_source, str)
                and advertised_source
            ):
                source_names.add(advertised_source)
        return source_names

    def _collect_download_candidates(
        self,
        *,
        primary_url: str,
        source: str | None,
        metadata: dict[str, Any] | None,
        source_attempts: list[dict[str, Any]] | None = None,
    ) -> list[str]:
        """
        Collect candidate URLs for final file download.

        For CORE results, try additional metadata URLs when the primary URL fails.
        """
        seen: set[str] = set()
        candidates: list[str] = []

        def _add(candidate: Any) -> None:
            if not isinstance(candidate, str):
                return
            cleaned = self._normalize_download_candidate(candidate)
            if not cleaned or cleaned in seen:
                return
            seen.add(cleaned)
            candidates.append(cleaned)

        _add(primary_url)
        if isinstance(metadata, dict):
            _add(metadata.get("pdf_url"))
        if source_attempts:
            for attempt in source_attempts:
                if not isinstance(attempt, dict):
                    continue
                candidate = attempt.get("pdf_url")
                _add(candidate)

        if source == "CORE" and isinstance(metadata, dict):
            for key in ("source_fulltext_urls", "links_download_urls"):
                values = metadata.get(key)
                if isinstance(values, list):
                    for value in values:
                        _add(value)
            links = metadata.get("links")
            if isinstance(links, list):
                for item in links:
                    if not isinstance(item, dict):
                        continue
                    if str(item.get("type", "")).lower() != "download":
                        continue
                    _add(item.get("url"))
            _add(metadata.get("core_download_url"))
        for candidate in self._derive_pmc_fallback_download_candidates(primary_url):
            _add(candidate)

        return candidates

    @staticmethod
    def _normalize_download_candidate(candidate: str) -> str | None:
        cleaned = unescape(candidate.strip())
        if not cleaned:
            return None

        def _sanitize(url: str) -> str:
            trimmed = re.split(r"\)\]\(https?://", url, maxsplit=1)[0]
            trimmed = re.split(r"\]\(https?://", trimmed, maxsplit=1)[0]
            return trimmed.rstrip(")}],;")

        # Keep the most plausible URL token when inputs contain markdown/link concatenation.
        urls = re.findall(r"https?://[^\s\"'<>]+", cleaned)
        if urls:
            cleaned = _sanitize(
                next(
                    (
                        url
                        for url in urls
                        if ".pdf" in url.lower()
                        or "/pdf" in url.lower()
                        or "/download/" in url.lower()
                        or "blobtype=pdf" in url.lower()
                    ),
                    urls[0],
                )
            )
        else:
            cleaned = _sanitize(cleaned)
        try:
            parsed = urlparse(cleaned)
        except ValueError:
            return None
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return None
        return cleaned

    @staticmethod
    def _derive_pmc_fallback_download_candidates(primary_url: str) -> list[str]:
        """Only derive alternate PDF URLs from a recognized PMC article endpoint."""
        pmc_id = DOIProcessor.extract_pmc_id(primary_url)
        if not pmc_id:
            return []
        return [
            f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={pmc_id}&blobtype=pdf",
            f"https://europepmc.org/articles/{pmc_id}?pdf=render",
        ]

    def _maybe_convert_pdf(self, pdf_path: str) -> tuple[str | None, bool | None, str | None]:
        if not self.convert_to_md:
            return None, None, None
        try:
            return self._convert_pdf_to_markdown(pdf_path)
        except Exception as exc:
            return None, False, str(exc)

    def _convert_pdf_to_markdown(self, pdf_path: str) -> tuple[str | None, bool | None, str | None]:
        from .converters.pdf_to_md import MarkdownConvertOptions

        pdf = Path(pdf_path)
        output_dir = Path(self.md_output_dir) if self.md_output_dir else pdf.parent / "md"
        md_path = output_dir / f"{pdf.stem}.md"
        output_dir.mkdir(parents=True, exist_ok=True)

        if md_path.exists() and not self.md_overwrite:
            return str(md_path), True, None

        backend = (self.md_backend or "pymupdf4llm").lower().strip()
        converter = self.md_converter
        if converter is None:
            if backend != "pymupdf4llm":
                return str(md_path), False, f"Unsupported markdown backend: {self.md_backend}"
            from .converters.pymupdf4llm_converter import Pymupdf4llmConverter

            converter = Pymupdf4llmConverter()

        ok, error = converter.convert(
            str(pdf),
            str(md_path),
            options=MarkdownConvertOptions(overwrite=self.md_overwrite),
        )
        if not ok:
            return str(md_path), False, error or "Markdown conversion failed"
        return str(md_path), True, None

    def _generate_filename(self, doi: str, metadata: dict | None) -> str:
        """
        Generate filename from metadata or DOI.

        Args:
            doi: The DOI
            metadata: Optional metadata dict from source

        Returns:
            Generated filename
        """
        if metadata and metadata.get("title"):
            try:
                from .metadata_utils import generate_filename_from_metadata

                return generate_filename_from_metadata(
                    metadata.get("title", ""), metadata.get("year", ""), doi
                )
            except Exception as e:
                logger.debug(f"Could not generate filename from metadata: {e}")

        # If the identifier is a URL (e.g., direct PDF link), use URL-based naming.
        parsed = urlparse(doi)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            return self.file_manager.generate_filename_from_url(doi)

        # Fallback to DOI-based filename
        return self.file_manager.generate_filename(doi, html_content=None)

    def download_from_file(
        self,
        input_file: str,
        parallel: int = None,
        progress_callback: ProgressCallback | None = None,
    ) -> list[DownloadResult]:
        """Download papers from a file containing DOIs or URLs."""
        parallel = parallel or settings.parallel
        parallel = max(1, parallel)

        # Parse in a generator so the file itself is never materialized. Cache
        # repeated lines/identifiers: corpora often contain duplicate records,
        # and extraction, host checks, and normalization all parse URLs.
        def _entries():
            try:
                with open(input_file, encoding="utf-8") as input_lines:

                    @lru_cache(maxsize=4096)
                    def _extract(raw_line: str) -> str | None:
                        return extract_identifier_from_line(raw_line)

                    for line in input_lines:
                        raw_line = (line or "").strip()
                        if not raw_line or raw_line.startswith("#"):
                            continue
                        identifier = _extract(raw_line)
                        if identifier:
                            yield raw_line, identifier
            except OSError as e:
                logger.error(f"Error reading input file: {e}")
                # Preserve the caller-visible error for a missing/unreadable file.
                raise

        normalized_groups: dict[str, _BatchGroup] = {}

        @lru_cache(maxsize=4096)
        def _normalize(identifier: str) -> tuple[str, str]:
            return (
                self.doi_processor.normalize_identifier(identifier),
                self.doi_processor.normalize_doi(identifier),
            )

        @lru_cache(maxsize=4096)
        def _is_academic(identifier: str) -> bool:
            return is_probably_academic_identifier(
                identifier,
                is_obvious_non_academic_host=self.downloader._is_obvious_non_academic_host,
            ) and not (self.fast_fail and should_fast_fail_url(identifier, identifier))

        def _store_result(base_result: DownloadResult, entries: list[tuple[int, str, str]]) -> None:
            for index, original_identifier, original_normalized in entries:
                result = copy(base_result)
                result.identifier = original_identifier
                result.normalized_identifier = original_normalized
                results[index] = result

        input_count = 0
        accepted_count = 0
        dropped_count = 0
        for original_identifier, identifier in _entries():
            input_count += 1
            if self.academic_only and not _is_academic(identifier):
                dropped_count += 1
                continue
            index = accepted_count
            accepted_count += 1
            # Use a source-aware identity key for batching.  The public
            # ``normalize_doi`` result is still retained per input below so
            # DownloadResult keeps the original URL/DOI semantics, while
            # arXiv and PMC URL/ID variants share one download task.
            normalized, result_normalized = _normalize(identifier)
            group = normalized_groups.get(normalized)
            if group is None:
                # Group keeps only its best download variant and the compact
                # per-input values needed to reconstruct the public results.
                group = _BatchGroup(identifier, [])
                normalized_groups[normalized] = group
            elif group.representative != identifier:
                group.representative = select_best_identifier_variant(
                    [group.representative, identifier]
                )
            group.entries.append((index, original_identifier, result_normalized))

        if self.academic_only:
            logger.info(
                "Academic-only filter enabled: kept %s/%s identifiers (dropped %s non-academic or non-document URLs)",
                accepted_count,
                input_count,
                dropped_count,
            )

        logger.info(
            "Found %s papers to download (%s unique after normalization)",
            accepted_count,
            len(normalized_groups),
        )

        # Keep a compact ordered work list instead of retaining the lookup
        # dictionary while downloads and the full result set are in memory.
        groups = deque(normalized_groups.values())
        group_count = len(groups)
        del normalized_groups
        _normalize.cache_clear()
        _is_academic.cache_clear()
        del _normalize, _is_academic

        results: list[DownloadResult | None] = [None] * accepted_count

        if parallel == 1 or group_count <= 1:
            for i in range(group_count):
                group = groups.popleft()
                logger.info(f"Processing {i + 1}/{group_count}: {group.representative}")
                base_result = self.download_paper(
                    group.representative, progress_callback=progress_callback
                )
                _store_result(base_result, group.entries)

        else:
            from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

            workers = min(parallel, group_count)
            logger.info(f"Downloading {group_count} unique papers with {workers} workers")

            def _download_one(group: _BatchGroup) -> DownloadResult:
                return self.download_paper(
                    group.representative, progress_callback=progress_callback
                )

            with ThreadPoolExecutor(max_workers=workers) as executor:
                pending = {}
                window_size = workers * 2
                while True:
                    while len(pending) < window_size and groups:
                        group = groups.popleft()
                        pending[executor.submit(_download_one, group)] = group
                    if not pending:
                        break
                    completed, _ = wait(pending, return_when=FIRST_COMPLETED)
                    for future in completed:
                        group = pending.pop(future)
                        base_result = future.result()
                        _store_result(base_result, group.entries)
                        group.entries.clear()

        # Every accepted input belongs to exactly one group, and each group is
        # stored once above. The cast documents that invariant without copying
        # the result array or checking each slot at runtime.
        final_results = cast(list[DownloadResult], results)

        successful = sum(1 for result in final_results if result.success)
        logger.info(f"Downloaded {successful}/{accepted_count} papers")

        return final_results

    def _resolve_sciencedirect_pii_to_doi(self, identifier: str) -> str | None:
        parsed = urlparse(identifier or "")
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return None
        host = parsed.netloc.lower()
        if "sciencedirect.com" not in host:
            return None

        pii_match = re.search(r"/pii/([A-Z0-9]+)", parsed.path, flags=re.I)
        if not pii_match:
            return None
        pii = pii_match.group(1).upper()
        if pii in self._pii_doi_cache:
            return self._pii_doi_cache[pii]

        try:
            params = {"filter": f"alternative-id:{pii}", "rows": 1}
            headers = {}
            if self.email:
                headers["User-Agent"] = f"scihub-cli/1.0 (mailto:{self.email})"
            response = self.downloader.session.get(
                "https://api.crossref.org/works",
                params=params,
                headers=headers,
                timeout=min(5, self.timeout),
            )
            if response.status_code == 429:
                logger.info("[Crossref] Rate limited during PII resolve; skipping cache")
                return None
            if response.status_code != 200:
                self._pii_doi_cache[pii] = None
                return None
            payload = response.json()
            items = (payload.get("message") or {}).get("items") or []
            if not items:
                self._pii_doi_cache[pii] = None
                return None
            doi = items[0].get("DOI") if isinstance(items[0], dict) else None
            if not isinstance(doi, str):
                self._pii_doi_cache[pii] = None
                return None
            doi = DOIProcessor._clean_doi_candidate(doi)
            if DOIProcessor._is_valid_doi(doi):
                self._pii_doi_cache[pii] = doi
                return doi
        except Exception as e:
            logger.debug(f"Failed to resolve PII via Crossref: {e}")

        self._pii_doi_cache[pii] = None
        return None
