from __future__ import annotations

import threading

from scihub_cli.core.source_manager import SourceManager


class _Source:
    def __init__(self, name: str, url: str | None = None):
        self._name = name
        self.url = url
        self.calls = 0

    @property
    def name(self) -> str:
        return self._name

    def can_handle(self, _identifier: str) -> bool:
        return True

    def get_pdf_url(self, _identifier: str) -> str | None:
        self.calls += 1
        return self.url


class _BarrierSource(_Source):
    def __init__(self, name: str, url: str, barrier: threading.Barrier):
        super().__init__(name, url)
        self.barrier = barrier

    def get_pdf_url(self, _identifier: str) -> str:
        self.calls += 1
        self.barrier.wait(timeout=3)
        return self.url


def _pmcid_sources(*, europe: list[_Source] | None = None):
    return [
        _Source("PMC Open Data"),
        _Source("PMC"),
        *(europe or [_Source("Europe PMC"), _Source("Europe PMC OA")]),
        _Source("OpenAIRE"),
        _Source("Sci-Hub"),
    ]


def test_pmcid_europe_sources_run_concurrently_after_both_primary_misses():
    rendezvous = threading.Barrier(2)
    europe = [
        _BarrierSource("Europe PMC", "https://europe.example/preferred.pdf", rendezvous),
        _BarrierSource("Europe PMC OA", "https://europe-oa.example/other.pdf", rendezvous),
    ]
    sources = _pmcid_sources(europe=europe)
    manager = SourceManager(sources, enable_year_routing=False, max_workers=2)

    url, _metadata, source, attempts = manager.get_pdf_url_with_metadata_and_trace("PMC6505544")

    assert url == "https://europe.example/preferred.pdf"
    assert source == "Europe PMC"
    assert [attempt["source"] for attempt in attempts] == [
        "PMC Open Data",
        "PMC",
        "Europe PMC",
        "Europe PMC OA",
    ]
    assert [attempt["priority"] for attempt in attempts] == [1, 2, 3, 4]
    assert [attempt["phase"] for attempt in attempts] == [
        "sequential",
        "sequential",
        "fast_parallel",
        "fast_parallel",
    ]
    candidates = {attempt["source"]: attempt.get("pdf_url") for attempt in attempts}
    assert candidates == {
        "PMC Open Data": None,
        "PMC": None,
        "Europe PMC": "https://europe.example/preferred.pdf",
        "Europe PMC OA": "https://europe-oa.example/other.pdf",
    }


def test_primary_repository_hit_stops_before_other_sources():
    data = _Source("PMC Open Data", "https://data.example/paper.pdf")
    pmc = _Source("PMC", "https://pmc.example/paper.pdf")
    europe = [_Source("Europe PMC", "https://europe.example/paper.pdf"), _Source("Europe PMC OA")]
    sources = [data, pmc, *europe, _Source("OpenAIRE"), _Source("Sci-Hub")]
    manager = SourceManager(sources, enable_year_routing=False, max_workers=2)

    url, _metadata, source, attempts = manager.get_pdf_url_with_metadata_and_trace("PMC6505544")

    assert url == "https://data.example/paper.pdf"
    assert source == "PMC Open Data"
    assert [attempt["source"] for attempt in attempts] == ["PMC Open Data"]
    assert pmc.calls == 0
    assert all(item.calls == 0 for item in europe)


def test_force_sequential_keeps_pmcid_fallback_order():
    sources = _pmcid_sources()
    sources[2].url = "https://europe.example/paper.pdf"
    manager = SourceManager(sources, enable_year_routing=False, max_workers=2)

    url, _metadata, source, attempts = manager.get_pdf_url_with_metadata_and_trace(
        "PMC6505544", force_sequential=True
    )

    assert url == "https://europe.example/paper.pdf"
    assert source == "Europe PMC"
    assert [attempt["source"] for attempt in attempts] == [
        "PMC Open Data",
        "PMC",
        "Europe PMC",
    ]
    assert all(attempt["phase"] == "sequential" for attempt in attempts)
    assert sources[3].calls == 0
