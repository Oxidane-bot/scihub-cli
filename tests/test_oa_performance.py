from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from scihub_cli.core.source_manager import SourceManager
from scihub_cli.core.year_detector import YearDetector


class _Source:
    def __init__(self, name: str, result: str | None = None, *, can_handle: bool = True):
        self._name = name
        self.result = result
        self._can_handle = can_handle
        self.calls = 0

    @property
    def name(self) -> str:
        return self._name

    def can_handle(self, _identifier: str) -> bool:
        return self._can_handle

    def get_pdf_url(self, _identifier: str) -> str | None:
        self.calls += 1
        return self.result


class _SlowYearDetector:
    def __init__(self, year: int | None):
        self.year = year
        self.calls = 0
        self.cache: dict[str, int | None] = {}

    def get_year(self, _doi: str) -> int | None:
        self.calls += 1
        return self.year


def _manager(sources: list[_Source], year: int | None) -> tuple[SourceManager, _SlowYearDetector]:
    manager = SourceManager(sources, max_workers=2)
    detector = _SlowYearDetector(year)
    manager._year_detector = detector
    return manager, detector


def test_successful_open_access_lookup_skips_crossref_delay():
    openalex = _Source("OpenAlex", "https://oa.example/paper.pdf")
    manager, detector = _manager([openalex, _Source("OpenAIRE"), _Source("Sci-Hub")], year=2020)

    url, _metadata, source, _attempts = manager.get_pdf_url_with_metadata_and_trace("10.1234/paper")

    assert (url, source) == (openalex.result, "OpenAlex")
    assert detector.calls == 0


def test_crossref_is_deferred_until_oa_and_openaire_fail_then_old_year_uses_scihub():
    openalex, openaire = _Source("OpenAlex"), _Source("OpenAIRE")
    sci_hub = _Source("Sci-Hub", "https://fallback.example/paper.pdf")
    manager, detector = _manager([openalex, openaire, sci_hub], year=2020)

    url, _metadata, source, attempts = manager.get_pdf_url_with_metadata_and_trace("10.1234/paper")

    assert (url, source) == (sci_hub.result, "Sci-Hub")
    assert detector.calls == 1
    assert [attempt["source"] for attempt in attempts] == ["OpenAlex", "OpenAIRE", "Sci-Hub"]


def test_recent_year_still_excludes_scihub_after_deferred_lookup():
    openalex, openaire, sci_hub = (
        _Source("OpenAlex"),
        _Source("OpenAIRE"),
        _Source("Sci-Hub", "https://fallback.example/paper.pdf"),
    )
    manager, detector = _manager([openalex, openaire, sci_hub], year=2024)

    url, _metadata, source, attempts = manager.get_pdf_url_with_metadata_and_trace("10.1234/paper")

    assert (url, source) == (None, None)
    assert detector.calls == 1
    assert sci_hub.calls == 0
    assert all(attempt["source"] != "Sci-Hub" for attempt in attempts)


def test_without_scihub_provider_never_queries_crossref():
    manager, detector = _manager([_Source("OpenAlex"), _Source("OpenAIRE")], year=2020)

    manager.get_pdf_url_with_metadata_and_trace("10.1234/paper")

    assert detector.calls == 0


def test_excluding_scihub_skips_year_lookup():
    manager, detector = _manager(
        [_Source("OpenAlex"), _Source("OpenAIRE"), _Source("Sci-Hub")], year=2020
    )

    manager.get_pdf_url_with_metadata_and_trace("10.1234/paper", exclude_sources={"Sci-Hub"})

    assert detector.calls == 0


def test_public_source_chain_keeps_year_routing_behavior():
    manager, detector = _manager(
        [_Source("OpenAlex"), _Source("OpenAIRE"), _Source("Sci-Hub")], year=2024
    )

    chain = manager.get_source_chain("10.1234/paper")

    assert [source.name for source in chain] == ["OpenAlex", "OpenAIRE"]
    assert detector.calls == 1


def test_force_sequential_success_also_skips_crossref():
    openalex = _Source("OpenAlex", "https://oa.example/paper.pdf")
    manager, detector = _manager([openalex, _Source("OpenAIRE"), _Source("Sci-Hub")], 2020)

    url, _metadata, source, _attempts = manager.get_pdf_url_with_metadata_and_trace(
        "10.1234/paper", force_sequential=True
    )

    assert (url, source) == (openalex.result, "OpenAlex")
    assert detector.calls == 0


def test_force_sequential_failure_resolves_year_before_scihub_fallback():
    openalex, openaire = _Source("OpenAlex"), _Source("OpenAIRE")
    sci_hub = _Source("Sci-Hub", "https://fallback.example/paper.pdf")
    manager, detector = _manager([openalex, openaire, sci_hub], 2020)

    url, _metadata, source, attempts = manager.get_pdf_url_with_metadata_and_trace(
        "10.1234/paper", force_sequential=True
    )

    assert (url, source) == (sci_hub.result, "Sci-Hub")
    assert detector.calls == 1
    assert [attempt["source"] for attempt in attempts] == ["OpenAlex", "OpenAIRE", "Sci-Hub"]


def test_arxiv_first_sequential_route_still_reaches_deferred_scihub_fallback():
    arxiv, openaire = _Source("arXiv", can_handle=False), _Source("OpenAIRE")
    sci_hub = _Source("Sci-Hub", "https://fallback.example/paper.pdf")
    manager, detector = _manager([arxiv, openaire, sci_hub], 2020)

    url, _metadata, source, attempts = manager.get_pdf_url_with_metadata_and_trace("10.1234/paper")

    assert (url, source) == (sci_hub.result, "Sci-Hub")
    assert detector.calls == 1
    assert [attempt["source"] for attempt in attempts] == ["arXiv", "OpenAIRE", "Sci-Hub"]


def test_arxiv_doi_keeps_scihub_in_chain_without_crossref_when_arxiv_source_exists():
    arxiv = _Source("arXiv", "https://arxiv.org/pdf/1234.5678.pdf")
    manager, detector = _manager([arxiv, _Source("Sci-Hub")], 2020)

    url, _metadata, source, _attempts = manager.get_pdf_url_with_metadata_and_trace(
        "10.48550/arXiv.1234.5678"
    )

    assert (url, source) == (arxiv.result, "arXiv")
    assert detector.calls == 0


def test_arxiv_doi_without_arxiv_provider_still_uses_deferred_scihub_fallback():
    openalex, openaire = _Source("OpenAlex"), _Source("OpenAIRE")
    sci_hub = _Source("Sci-Hub", "https://fallback.example/paper.pdf")
    manager, detector = _manager([openalex, openaire, sci_hub], 2020)

    url, _metadata, source, _attempts = manager.get_pdf_url_with_metadata_and_trace(
        "10.48550/arXiv.1234.5678"
    )

    assert (url, source) == (sci_hub.result, "Sci-Hub")
    assert detector.calls == 1


def test_concurrent_year_requests_for_one_doi_share_one_network_call():
    entered = threading.Event()
    release = threading.Event()

    class _Response:
        status_code = 200

        @staticmethod
        def json() -> dict:
            return {"message": {"published": {"date-parts": [[2023]]}}}

    class _Session:
        calls = 0

        def get(self, _url: str, *, timeout: int) -> _Response:
            assert timeout == 10
            self.calls += 1
            entered.set()
            assert release.wait(timeout=1)
            return _Response()

    detector = YearDetector()
    session = _Session()
    detector.session = session  # type: ignore[assignment]
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = [executor.submit(detector.get_year, "10.1234/paper")]
        assert entered.wait(timeout=1)
        futures.extend(executor.submit(detector.get_year, "10.1234/paper") for _ in range(4))
        release.set()
        assert [future.result(timeout=1) for future in futures] == [2023] * 5

    assert session.calls == 1
    assert detector._inflight == {}
