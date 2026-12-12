from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

from scihub_cli.client import SciHubClient
from scihub_cli.core.source_manager import SourceManager
from scihub_cli.sources.openalex_source import OpenAlexSource
from scihub_cli.sources.unpaywall_source import UnpaywallSource


class _Downloader:
    def __init__(self, successful_url):
        self.successful_url = successful_url
        self.calls = []

    def download_file(self, url, output_path, progress_callback=None):  # noqa: ARG002
        self.calls.append(url)
        if url != self.successful_url:
            return False, "HTTP 503"
        Path(output_path).write_bytes(b"%PDF-1.4\n" + b"0" * 12000 + b"\n%%EOF\n")
        return True, None


def test_parallel_sources_keep_primaries_first_and_attribute_successful_copy(tmp_path: Path):
    doi = "10.1234/alternate-download"
    primary = "https://publisher.example/main.pdf"
    secondary = "https://repository.example/main.pdf"
    shared = "https://shared.example/paper.pdf"
    working = "https://working.example/paper.pdf"
    ignored = "https://third.example/paper.pdf"
    openalex = OpenAlexSource()
    unpaywall = UnpaywallSource("test@example.org")
    openalex.session.get = Mock()
    openalex.session.get.return_value.status_code = 200
    openalex.session.get.return_value.json.return_value = {
        "results": [
            {
                "doi": doi,
                "open_access": {"is_oa": True},
                "best_oa_location": {"pdf_url": primary},
                "locations": [{"is_oa": True, "pdf_url": shared}],
            }
        ]
    }
    unpaywall.session.get = Mock()
    unpaywall.session.get.return_value.status_code = 200
    unpaywall.session.get.return_value.json.return_value = {
        "doi": doi,
        "is_oa": True,
        "best_oa_location": {"url_for_pdf": secondary},
        "oa_locations": [
            {"url_for_pdf": url} for url in ("file:///invalid.pdf", shared, working, ignored)
        ],
    }
    manager = SourceManager([openalex, unpaywall], enable_year_routing=False, max_workers=2)
    downloader = _Downloader(working)
    client = SciHubClient(
        output_dir=str(tmp_path / "out"),
        downloader=downloader,  # type: ignore[arg-type]
        source_manager=manager,
    )
    result = client.download_paper(doi)

    assert result.success
    assert result.source == "Unpaywall"
    assert result.download_url == working
    assert downloader.calls == [primary, secondary, shared, working]
    openalex.session.get.assert_called_once()
    unpaywall.session.get.assert_called_once()
    attempts = {
        attempt["source"]: attempt
        for attempt in result.source_attempts
        if attempt["status"] == "success"
    }
    assert attempts["OpenAlex"]["alternate_pdf_urls"] == [shared]
    assert attempts["Unpaywall"]["alternate_pdf_urls"] == [shared, working]


def test_candidate_list_rejects_invalid_and_excess_mirrors(tmp_path):
    client = SciHubClient(output_dir=str(tmp_path), source_manager=SourceManager([]))
    primary, alternate = "https://first.example/main.pdf", "https://second.example/main.pdf"
    assert client._collect_download_candidates(
        primary_url=primary,
        source="OpenAlex",
        metadata={
            "alternate_pdf_urls": [
                alternate,
                "file:///invalid.pdf",
                "https://extra.example/paper.pdf",
            ]
        },
        source_attempts=[{"pdf_url": primary, "alternate_pdf_urls": [alternate, None]}],
    ) == [primary, alternate]
