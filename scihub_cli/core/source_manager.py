"""
Multi-source manager with intelligent routing and parallel querying.
"""

import contextlib
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import urlparse

from ..sources.base import PaperSource
from ..utils.logging import get_logger
from .doi_processor import DOIProcessor

logger = get_logger(__name__)

SourceAttempt = dict[str, Any]
HtmlSnapshotCallback = Callable[[dict[str, Any]], None]

# Configuration for source routing and parallel queries.
PARALLEL_QUERY_WORKERS = 4  # Max concurrent source queries
PARALLEL_QUERY_ENABLED = True  # Can be disabled for debugging
PMC_DATA = "PMC Open Data"
EUROPE_PMC_SOURCES = {"Europe PMC OA", "Europe PMC"}
OPEN_ACCESS_SOURCE_CHAIN = (
    "OpenAlex",
    "Unpaywall",
    PMC_DATA,
    "Europe PMC OA",
    "Europe PMC",
    "arXiv",
    "CORE",
)
OPENAIRE_FALLBACK = "OpenAIRE"
SLOW_SOURCES = {OPENAIRE_FALLBACK, "Sci-Hub"}


class SourceManager:
    """Manages multiple paper sources with intelligent routing based on publication year."""

    def __init__(
        self,
        sources: list[PaperSource],
        year_threshold: int = 2021,
        enable_year_routing: bool = True,
        max_workers: int | None = None,
    ):
        """
        Initialize source manager.

        Args:
            sources: List of paper sources (order matters for fallback)
            year_threshold: Year threshold for routing strategy (default 2021)
            enable_year_routing: Enable intelligent year-based routing
            max_workers: Max concurrent source queries (default: PARALLEL_QUERY_WORKERS)
        """
        self.sources = {source.name: source for source in sources}
        self.year_threshold = year_threshold
        self.enable_year_routing = enable_year_routing
        self._max_workers = max_workers or PARALLEL_QUERY_WORKERS

        # Lazy-loaded year detector (only created when needed)
        self._year_detector = None
        self._year_detector_lock = threading.Lock()

    @property
    def year_detector(self):
        """Lazy-load YearDetector only when needed."""
        if self._year_detector is None:
            with self._year_detector_lock:
                if self._year_detector is None:
                    from .year_detector import YearDetector

                    self._year_detector = YearDetector()
        return self._year_detector

    def get_source_chain(
        self,
        doi: str,
        year: int | None = None,
        *,
        exclude_sources: set[str] | None = None,
        _defer_year: bool = False,
    ) -> list[PaperSource]:
        """
        Get the optimal source chain for a given identifier based on publication year.

        Strategy:
        - URLs: Direct PDF -> PMC -> HTML Landing (URL-specific handlers)
        - arXiv identifiers: arXiv first (direct match)
        - Papers before 2021: fast OA sources, OpenAIRE, then Sci-Hub
        - Papers 2021+: fast OA sources, then OpenAIRE
        - Unknown year: fast OA sources, OpenAIRE, then Sci-Hub

        Args:
            doi: The DOI or identifier to route
            year: Publication year (will be detected if not provided)
            _defer_year: Internal flag used by the lookup path to wait until
                all open-access providers fail before resolving the year.

        Returns:
            Ordered list of sources to try
        """
        parsed = urlparse(doi)
        is_url_input = parsed.scheme in {"http", "https"} and parsed.netloc

        # A URL that already names a PDF is a complete download instruction.
        # Route it directly instead of asking arXiv for metadata first.  This
        # matters in particular for arXiv PDF URLs: the metadata API is slower,
        # rate-limited, and unnecessary when the caller supplied the exact
        # document endpoint.  Keep this check before the broader arXiv URL
        # branch so /abs/ and /html/ URLs retain their metadata-aware routing.
        direct_pdf = is_url_input and (
            parsed.path.lower().endswith(".pdf")
            or ".pdf" in parsed.query.lower()
            or DOIProcessor.is_arxiv_pdf_url(doi)
        )
        direct_failed = "Direct PDF" in (exclude_sources or ())
        if direct_pdf and "Direct PDF" in self.sources and not direct_failed:
            logger.info("[Router] Detected direct PDF URL input, using Direct PDF only")
            return [self.sources["Direct PDF"]]

        # arXiv URLs: use arXiv fast path with URL handlers as fallback.
        if is_url_input and "arXiv" in self.sources and self.sources["arXiv"].can_handle(doi):
            logger.info(
                "[Router] Detected arXiv URL, using arXiv -> Direct PDF -> PMC -> HTML Landing"
            )
            return self._filter_chain(
                self._build_chain(["arXiv", "Direct PDF", "PMC", "HTML Landing"]),
                exclude_sources,
            )

        # Non-URL arXiv identifiers: OA chain is still appropriate.
        if "arXiv" in self.sources and self.sources["arXiv"].can_handle(doi):
            logger.info("[Router] Detected arXiv identifier, trying arXiv first")
            return self._filter_chain(
                self._build_chain(
                    [
                        "arXiv",
                        "OpenAlex",
                        "Unpaywall",
                        "Europe PMC OA",
                        "Europe PMC",
                        "CORE",
                        "Sci-Hub",
                    ]
                ),
                exclude_sources,
            )

        # Prefer the public dataset for bare IDs. Preserve explicit article
        # URLs, but don't let PMC hand back a failed direct PDF unchanged.
        if DOIProcessor.extract_pmc_id(doi):
            logger.info("[Router] Detected PMCID, using PMC and open-access repositories")
            primary = ["PMC", PMC_DATA] if is_url_input else [PMC_DATA, "PMC"]
            if direct_pdf and direct_failed:
                primary = [PMC_DATA]
            return self._filter_chain(
                self._build_chain(
                    [*primary, "Europe PMC", "Europe PMC OA", OPENAIRE_FALLBACK, "Sci-Hub"]
                ),
                exclude_sources,
            )

        # If the input is a URL, prefer URL-specific handlers first.
        if is_url_input:
            if direct_pdf:
                return []
            logger.info("[Router] Detected URL input, using Direct PDF -> PMC -> HTML Landing")
            return self._filter_chain(
                self._build_chain(["Direct PDF", "PMC", "HTML Landing"]), exclude_sources
            )

        # Detect year if not provided and routing is enabled (Crossref only supports DOIs)
        if year is None and not _defer_year and self.enable_year_routing and doi.startswith("10."):
            year = self._get_year_smart(doi)

        names = [*OPEN_ACCESS_SOURCE_CHAIN, OPENAIRE_FALLBACK]
        if not _defer_year and (year is None or year < self.year_threshold):
            names.append("Sci-Hub")
        chain = self._build_chain(names)

        if (
            "OSTI" in self.sources
            and self.sources["OSTI"].can_handle(doi)
            and not any(source.name == "OSTI" for source in chain)
        ):
            logger.info("[Router] Detected OSTI DOI, prioritizing OSTI source")
            chain = [self.sources["OSTI"], *chain]

        chain = self._filter_chain(chain, exclude_sources)
        logger.info(
            "[Router] Year %s for %s, using %s", year or "unknown", doi, [s.name for s in chain]
        )
        return chain

    def _build_chain(self, source_names: list[str]) -> list[PaperSource]:
        """
        Build a source chain from source names.

        Args:
            source_names: Ordered list of source names

        Returns:
            List of source instances
        """
        chain = []
        for name in source_names:
            if name in self.sources:
                chain.append(self.sources[name])
            else:
                logger.debug(f"[Router] Source '{name}' not available, skipping")
        return chain

    @staticmethod
    def _filter_chain(
        chain: list[PaperSource], exclude_sources: set[str] | None
    ) -> list[PaperSource]:
        if not exclude_sources:
            return chain
        return [source for source in chain if source.name not in exclude_sources]

    def get_pdf_url(self, doi: str, year: int | None = None) -> str | None:
        """
        Get PDF URL trying sources in optimal order.

        Args:
            doi: The DOI to look up
            year: Publication year (optional, will be detected)

        Returns:
            PDF URL if found, None otherwise
        """
        pdf_url, _metadata, _source = self.get_pdf_url_with_metadata(doi, year)
        return pdf_url

    def get_pdf_url_with_metadata(
        self, doi: str, year: int | None = None
    ) -> tuple[str | None, dict | None, str | None]:
        """
        Get PDF URL and metadata in one pass (avoids duplicate API calls).

        Uses parallel querying when enabled for faster results.

        Args:
            doi: The DOI to look up
            year: Publication year (optional, will be detected)

        Returns:
            Tuple of (pdf_url, metadata, source) - all can be None
        """
        pdf_url, metadata, source, _attempts = self.get_pdf_url_with_metadata_and_trace(doi, year)
        return pdf_url, metadata, source

    def get_pdf_url_with_metadata_and_trace(
        self,
        doi: str,
        year: int | None = None,
        html_snapshot_callback: HtmlSnapshotCallback | None = None,
        *,
        exclude_sources: set[str] | None = None,
        force_sequential: bool = False,
    ) -> tuple[str | None, dict | None, str | None, list[SourceAttempt]]:
        """
        Get PDF URL/metadata and source-attempt trace in one pass.

        Args:
            doi: The DOI to look up
            year: Publication year (optional, will be detected)
            html_snapshot_callback: Optional callback for HTML page snapshots

        Returns:
            Tuple of (pdf_url, metadata, source, source_attempts)
        """
        # For DOI lookups the year affects only whether the terminal Sci-Hub
        # fallback is present.  Resolve the open-access chain first so a
        # successful repository lookup does not pay for an unrelated
        # Crossref request.  Keep get_source_chain's public routing behavior
        # unchanged for callers that explicitly ask for a chain.
        defer_year = year is None and self.enable_year_routing and doi.startswith("10.")
        chain = self.get_source_chain(
            doi,
            year,
            exclude_sources=exclude_sources,
            _defer_year=defer_year,
        )

        # A recognized repository identifier already specifies its provider.
        # Try that provider before issuing unrelated metadata requests.
        use_sequential = (
            force_sequential
            or not PARALLEL_QUERY_ENABLED
            or len(chain) <= 1
            or chain[0].name in {"arXiv", "PMC"}
            or (chain[0].name == PMC_DATA and DOIProcessor.extract_pmc_id(doi))
        )
        # PMCID routes keep the two primary repositories in order. Only
        # after both miss do we need the two independent Europe PMC queries.
        pmc_fast_fallback = (
            not force_sequential
            and PARALLEL_QUERY_ENABLED
            and self._max_workers > 1
            and len(chain) >= 4
            and {chain[0].name, chain[1].name} == {PMC_DATA, "PMC"}
            and {chain[2].name, chain[3].name} == EUROPE_PMC_SOURCES
        )
        if pmc_fast_fallback:
            result = self._query_sources_sequential(
                doi,
                chain[:2],
                phase="sequential",
                html_snapshot_callback=html_snapshot_callback,
            )
            if result[0]:
                return result
            pdf_url, metadata, source, attempts = self._query_sources_fast_then_slow(
                doi,
                chain[2:],
                html_snapshot_callback=html_snapshot_callback,
            )
            for attempt in attempts:
                attempt["priority"] = self._priority_of(chain, attempt["source"])
            return pdf_url, metadata, source, [*result[3], *attempts]
        if use_sequential:
            result = self._query_sources_sequential(
                doi,
                chain,
                phase="sequential",
                html_snapshot_callback=html_snapshot_callback,
            )
        else:
            result = self._query_sources_fast_then_slow(
                doi,
                chain,
                html_snapshot_callback=html_snapshot_callback,
            )
        # Repository-specific chains (including arXiv DOIs) may already
        # include their own fallback, independent of the publication year.
        fallback = self.sources.get("Sci-Hub")
        if (
            result[0]
            or not defer_year
            or fallback is None
            or fallback.name in (exclude_sources or ())
            or fallback in chain
        ):
            return result
        detected_year = self._get_year_smart(doi)
        if detected_year is not None and detected_year >= self.year_threshold:
            return result

        pdf_url, metadata, source, attempts = self._query_sources_sequential(
            doi,
            [fallback],
            phase="sequential" if use_sequential else "slow_sequential",
            html_snapshot_callback=html_snapshot_callback,
        )
        return pdf_url, metadata, source, [*result[3], *attempts]

    def _query_sources_fast_then_slow(
        self,
        doi: str,
        chain: list[PaperSource],
        *,
        html_snapshot_callback: HtmlSnapshotCallback | None = None,
    ) -> tuple[str | None, dict | None, str | None, list[SourceAttempt]]:
        """
        Query fast sources in parallel first, then fall back to slow sources sequentially.

        This avoids slow providers delaying successful results from faster sources.
        """
        fast_chain = [source for source in chain if source.name not in SLOW_SOURCES]
        slow_chain = [source for source in chain if source.name in SLOW_SOURCES]
        attempts: list[SourceAttempt] = []

        # Both Europe PMC queries use the same API host. Keep them as a
        # second group when PMC Open Data is available so a slow response
        # there cannot hold up an already resolved open copy.
        groups = [fast_chain]
        if any(source.name == PMC_DATA for source in fast_chain):
            groups = [
                [source for source in fast_chain if source.name not in EUROPE_PMC_SOURCES],
                [source for source in fast_chain if source.name in EUROPE_PMC_SOURCES],
            ]
        for group in groups:
            if not group:
                continue
            if len(group) > 1:
                pdf_url, metadata, source, fast_attempts = self._query_sources_parallel(
                    doi,
                    group,
                    phase="fast_parallel",
                    html_snapshot_callback=html_snapshot_callback,
                )
            else:
                pdf_url, metadata, source, fast_attempts = self._query_sources_sequential(
                    doi,
                    group,
                    phase="fast_sequential",
                    html_snapshot_callback=html_snapshot_callback,
                )
            attempts.extend(fast_attempts)
            if pdf_url:
                return pdf_url, metadata, source, attempts

        if slow_chain:
            logger.info(
                f"[Router] Fast sources exhausted, trying slow sources: {[s.name for s in slow_chain]}"
            )
            pdf_url, metadata, source, slow_attempts = self._query_sources_sequential(
                doi,
                slow_chain,
                phase="slow_sequential",
                html_snapshot_callback=html_snapshot_callback,
            )
            attempts.extend(slow_attempts)
            return pdf_url, metadata, source, attempts

        return None, None, None, attempts

    def _query_sources_sequential(
        self,
        doi: str,
        chain: list[PaperSource],
        *,
        phase: str,
        html_snapshot_callback: HtmlSnapshotCallback | None = None,
    ) -> tuple[str | None, dict | None, str | None, list[SourceAttempt]]:
        """Query sources sequentially (fallback mode)."""
        attempts: list[SourceAttempt] = []

        for priority, source in enumerate(chain, start=1):
            started_at = time.time()
            attempt: SourceAttempt = {
                "source": source.name,
                "phase": phase,
                "priority": priority,
                "started_at": started_at,
                "status": "unknown",
            }
            metadata = None
            pdf_url = None

            try:
                can_handle = source.can_handle(doi)
                attempt["can_handle"] = can_handle
                if not can_handle:
                    logger.debug(f"[Router] Skipping {source.name} (cannot handle identifier)")
                    attempt["status"] = "skipped"
                    attempt["reason"] = "cannot_handle"
                else:
                    logger.info(f"[Router] Trying {source.name} for {doi}...")
                    with self._source_trace_context(
                        source=source,
                        doi=doi,
                        phase=phase,
                        html_snapshot_callback=html_snapshot_callback,
                    ):
                        pdf_url = source.get_pdf_url(doi)
                    if pdf_url:
                        logger.info(f"[Router] SUCCESS: Found PDF via {source.name}")

                        if hasattr(source, "get_metadata"):
                            try:
                                metadata = source.get_metadata(doi)
                            except Exception as e:
                                logger.debug(
                                    f"[Router] Failed to get metadata from {source.name}: {e}"
                                )

                        if isinstance(metadata, dict):
                            metadata.setdefault("source", source.name)
                        attempt["status"] = "success"
                        attempt["pdf_url"] = pdf_url
                        attempt["metadata_found"] = bool(metadata)
                    else:
                        logger.info(
                            f"[Router] {source.name} did not find PDF, trying next source..."
                        )
                        attempt["status"] = "no_result"
            except Exception as e:
                logger.warning(f"[Router] {source.name} error: {e}, trying next source...")
                attempt["status"] = "error"
                attempt["error"] = str(e)

            attempt["duration_ms"] = round((time.time() - started_at) * 1000.0, 3)
            attempts.append(attempt)
            if pdf_url:
                return pdf_url, metadata, source.name, attempts

        logger.warning(f"[Router] All sources failed for {doi}")
        return None, None, None, attempts

    def _query_sources_parallel(
        self,
        doi: str,
        chain: list[PaperSource],
        *,
        phase: str,
        html_snapshot_callback: HtmlSnapshotCallback | None = None,
    ) -> tuple[str | None, dict | None, str | None, list[SourceAttempt]]:
        """
        Query multiple sources in parallel, returning the best successful result.

        Strategy:
        - All sources query concurrently
        - Keep every successful URL in the attempt trace
        - Respect source priority when selecting the primary result

        Waiting for the submitted fast-source queries to finish is deliberate:
        the URL returned by a metadata provider is only a candidate and can
        still fail during the actual file download.  Retaining the other
        providers' URLs lets the client try those candidates without issuing
        another round of metadata requests.

        Args:
            doi: The DOI to look up
            chain: Ordered list of sources (priority order)

        Returns:
            Tuple of (pdf_url, metadata, source, attempts) - all can be None
        """
        source_names = [s.name for s in chain]
        logger.info(f"[Router] Parallel query to {len(chain)} sources: {source_names}")

        workers = min(self._max_workers, len(chain))

        # Track results by source name for priority handling
        results: dict[str, tuple[str | None, dict | None]] = {}
        attempts_by_source: dict[str, SourceAttempt] = {}

        def query_single_source(
            source: PaperSource, priority: int
        ) -> tuple[str, str | None, dict | None, SourceAttempt]:
            """Query a single source, return (source_name, pdf_url, metadata, attempt)."""
            started_at = time.time()
            attempt: SourceAttempt = {
                "source": source.name,
                "phase": phase,
                "priority": priority,
                "started_at": started_at,
                "status": "unknown",
            }
            try:
                can_handle = source.can_handle(doi)
                attempt["can_handle"] = can_handle
                if not can_handle:
                    logger.debug(f"[Router] Skipping {source.name} (cannot handle identifier)")
                    attempt["status"] = "skipped"
                    attempt["reason"] = "cannot_handle"
                    return source.name, None, None, attempt

                logger.debug(f"[Router] Starting parallel query to {source.name}...")
                with self._source_trace_context(
                    source=source,
                    doi=doi,
                    phase=phase,
                    html_snapshot_callback=html_snapshot_callback,
                ):
                    pdf_url = source.get_pdf_url(doi)

                metadata = None
                if pdf_url and hasattr(source, "get_metadata"):
                    with contextlib.suppress(Exception):
                        metadata = source.get_metadata(doi)

                if isinstance(metadata, dict):
                    metadata.setdefault("source", source.name)
                if pdf_url:
                    attempt["status"] = "success"
                    attempt["pdf_url"] = pdf_url
                    attempt["metadata_found"] = bool(metadata)
                else:
                    attempt["status"] = "no_result"
                return source.name, pdf_url, metadata, attempt
            except Exception as e:
                logger.debug(f"[Router] {source.name} parallel query error: {e}")
                attempt["status"] = "error"
                attempt["error"] = str(e)
                return source.name, None, None, attempt
            finally:
                attempt["duration_ms"] = round((time.time() - started_at) * 1000.0, 3)

        executor = ThreadPoolExecutor(max_workers=workers)
        future_to_source = {
            executor.submit(query_single_source, source, priority): source
            for priority, source in enumerate(chain, start=1)
        }

        try:
            # Process results as they complete
            for future in as_completed(future_to_source):
                source = future_to_source[future]
                try:
                    source_name, pdf_url, metadata, attempt = future.result()
                    attempts_by_source[source_name] = attempt
                    if pdf_url:
                        results[source_name] = (pdf_url, metadata)
                        logger.info(f"[Router] {source_name} found PDF (parallel)")
                    else:
                        logger.debug(f"[Router] {source_name} did not find PDF (parallel)")

                except Exception as e:
                    logger.debug(f"[Router] Future exception for {source.name}: {e}")
                    attempts_by_source[source.name] = {
                        "source": source.name,
                        "phase": phase,
                        "priority": self._priority_of(chain, source.name),
                        "status": "error",
                        "error": f"future_exception: {e}",
                    }
        finally:
            # ``as_completed`` drains every submitted future.  Wait for the
            # executor to close cleanly so no source result is lost after the
            # primary URL has already been selected.
            executor.shutdown(wait=True, cancel_futures=False)

        # All futures done, return best result by priority
        attempts = self._sort_attempts(chain, attempts_by_source)
        for source in chain:
            if source.name in results:
                pdf_url, metadata = results[source.name]
                if pdf_url:
                    logger.info(f"[Router] SUCCESS: Using {source.name} (parallel, best available)")
                    return pdf_url, metadata, source.name, attempts

        logger.warning(f"[Router] All sources failed for {doi} (parallel)")
        return None, None, None, attempts

    @contextlib.contextmanager
    def _source_trace_context(
        self,
        *,
        source: PaperSource,
        doi: str,
        phase: str,
        html_snapshot_callback: HtmlSnapshotCallback | None,
    ):
        """
        Bind per-source trace context into the underlying downloader when available.

        This allows FileDownloader.get_page_content() to emit HTML snapshots with
        source/identifier metadata without changing source interfaces.
        """
        if html_snapshot_callback is None:
            yield
            return

        downloader = getattr(source, "downloader", None)
        push = getattr(downloader, "push_trace_context", None)
        clear = getattr(downloader, "clear_trace_context", None)
        if not callable(push) or not callable(clear):
            yield
            return

        push(
            {
                "identifier": doi,
                "source": source.name,
                "phase": phase,
            },
            html_snapshot_callback=html_snapshot_callback,
        )
        try:
            yield
        finally:
            clear()

    @staticmethod
    def _priority_of(chain: list[PaperSource], source_name: str) -> int:
        for priority, source in enumerate(chain, start=1):
            if source.name == source_name:
                return priority
        return len(chain) + 1

    def _mark_cancelled_sources(
        self,
        *,
        chain: list[PaperSource],
        attempts_by_source: dict[str, SourceAttempt],
        reason: str,
    ) -> None:
        for priority, source in enumerate(chain, start=1):
            if source.name in attempts_by_source:
                continue
            attempts_by_source[source.name] = {
                "source": source.name,
                "phase": attempts_by_source[next(iter(attempts_by_source))].get("phase")
                if attempts_by_source
                else "parallel",
                "priority": priority,
                "status": "cancelled",
                "reason": reason,
            }

    @staticmethod
    def _sort_attempts(
        chain: list[PaperSource], attempts_by_source: dict[str, SourceAttempt]
    ) -> list[SourceAttempt]:
        order = {source.name: idx for idx, source in enumerate(chain)}
        return sorted(
            attempts_by_source.values(),
            key=lambda attempt: order.get(str(attempt.get("source")), 999),
        )

    def _get_year_smart(self, doi: str) -> int | None:
        """
        Get publication year using smart lookup strategy.

        Priority:
        1. Check Unpaywall cache (free, already fetched)
        2. Check OpenAlex cache
        3. Check YearDetector cache (from previous lookup)
        4. Fetch from Crossref via YearDetector (as fallback)

        This avoids redundant API calls when Unpaywall data is already available.
        """
        # 1. Try Unpaywall cache first (if source exists and exposes cached metadata)
        unpaywall = self.sources.get("Unpaywall")
        get_cached_metadata = getattr(unpaywall, "get_cached_metadata", None)
        if callable(get_cached_metadata):
            cached = get_cached_metadata(doi)
            if cached and cached.get("year"):
                year = cached["year"]
                logger.debug(f"[Router] Year {year} from Unpaywall cache for {doi}")
                return year

        # 2. Try OpenAlex cache (if source exists and exposes cached metadata)
        openalex = self.sources.get("OpenAlex")
        get_cached_metadata = getattr(openalex, "get_cached_metadata", None)
        if callable(get_cached_metadata):
            cached = get_cached_metadata(doi)
            if cached and cached.get("year"):
                year = cached["year"]
                logger.debug(f"[Router] Year {year} from OpenAlex cache for {doi}")
                return year

        # 3. Try YearDetector cache (avoids creating detector if not needed)
        if self._year_detector is not None and doi in self._year_detector.cache:
            year = self._year_detector.cache[doi]
            logger.debug(f"[Router] Year {year} from YearDetector cache for {doi}")
            return year

        # 4. Fallback: fetch from Crossref via YearDetector
        logger.debug(f"[Router] Fetching year from Crossref for {doi}")
        return self.year_detector.get_year(doi)
