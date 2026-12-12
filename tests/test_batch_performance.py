import threading
from concurrent.futures import ThreadPoolExecutor as RealThreadPoolExecutor
from pathlib import Path

from scihub_cli.client import SciHubClient
from scihub_cli.core.doi_processor import DOIProcessor
from scihub_cli.core.source_manager import SourceManager
from scihub_cli.models import DownloadResult


def test_repeated_batch_entries_are_extracted_and_normalized_once(tmp_path, monkeypatch):
    import scihub_cli.client as client_module

    identifier = "https://arxiv.org/abs/1706.03762"
    input_file = tmp_path / "duplicates.txt"
    input_file.write_text((identifier + "\n") * 5000, encoding="utf-8")

    extraction_calls = 0
    original_extract = client_module.extract_identifier_from_line

    def count_extract(line):
        nonlocal extraction_calls
        extraction_calls += 1
        return original_extract(line)

    monkeypatch.setattr(client_module, "extract_identifier_from_line", count_extract)
    client = SciHubClient(
        output_dir=str(tmp_path / "out"),
        source_manager=SourceManager(sources=[], enable_year_routing=False),
    )
    normalize_identifier_calls = 0
    normalize_doi_calls = 0
    original_normalize_identifier = client.doi_processor.normalize_identifier
    original_normalize_doi = client.doi_processor.normalize_doi

    def count_normalize_identifier(value):
        nonlocal normalize_identifier_calls
        normalize_identifier_calls += 1
        return original_normalize_identifier(value)

    def count_normalize_doi(value):
        nonlocal normalize_doi_calls
        normalize_doi_calls += 1
        return original_normalize_doi(value)

    monkeypatch.setattr(client.doi_processor, "normalize_identifier", count_normalize_identifier)
    monkeypatch.setattr(client.doi_processor, "normalize_doi", count_normalize_doi)
    downloads = []

    def fake_download(value, progress_callback=None):  # noqa: ARG001
        downloads.append(value)
        return DownloadResult(
            identifier=value,
            normalized_identifier=DOIProcessor.normalize_doi(value),
            success=True,
        )

    client.download_paper = fake_download  # type: ignore[method-assign]

    results = client.download_from_file(str(input_file), parallel=4)

    assert len(results) == 5000
    assert all(result.identifier == identifier for result in results)
    assert downloads == [identifier]
    assert extraction_calls == 1
    assert normalize_identifier_calls == 1
    assert normalize_doi_calls == 1
    assert results[0] is not results[1]
    results[0].identifier = "changed independently"
    assert results[1].identifier == identifier


def test_parallel_batch_results_keep_input_order(tmp_path: Path):
    identifiers = [f"10.1000/item-{index}" for index in range(24)]
    input_file = tmp_path / "ordered.txt"
    input_file.write_text("\n".join(identifiers), encoding="utf-8")
    client = SciHubClient(
        output_dir=str(tmp_path / "out"),
        source_manager=SourceManager(sources=[], enable_year_routing=False),
    )

    def fake_download(value, progress_callback=None):  # noqa: ARG001
        return DownloadResult(identifier=value, normalized_identifier=value, success=True)

    client.download_paper = fake_download  # type: ignore[method-assign]

    results = client.download_from_file(str(input_file), parallel=4)

    assert [result.identifier for result in results] == identifiers


def test_batch_clone_does_not_mutate_base_result_or_share_results(tmp_path: Path):
    identifier = "10.1000/clone-check"
    input_file = tmp_path / "clone.txt"
    input_file.write_text((identifier + "\n") * 2, encoding="utf-8")
    client = SciHubClient(
        output_dir=str(tmp_path / "out"),
        source_manager=SourceManager(sources=[], enable_year_routing=False),
    )
    base = DownloadResult(identifier="base", normalized_identifier="base", success=True)
    client.download_paper = lambda *_args, **_kwargs: base  # type: ignore[method-assign]

    results = client.download_from_file(str(input_file), parallel=1)

    assert base.identifier == "base"
    assert [result.identifier for result in results] == [identifier, identifier]
    assert results[0] is not base and results[1] is not base and results[0] is not results[1]
    results[0].error = "changed"
    assert results[1].error is None and base.error is None


def test_batch_clone_falls_back_for_extended_result_attributes(tmp_path: Path):
    identifier = "10.1000/extended-clone-check"
    input_file = tmp_path / "extended-clone.txt"
    input_file.write_text((identifier + "\n") * 2, encoding="utf-8")
    client = SciHubClient(
        output_dir=str(tmp_path / "out"),
        source_manager=SourceManager(sources=[], enable_year_routing=False),
    )
    marker = object()
    base = DownloadResult(identifier="base", normalized_identifier="base", success=True)
    base.custom_marker = marker
    client.download_paper = lambda *_args, **_kwargs: base  # type: ignore[method-assign]

    result = client.download_from_file(str(input_file), parallel=1)[0]

    assert result is not base
    assert result.identifier == identifier
    assert result.custom_marker is marker
    assert base.identifier == "base"


def test_parallel_batch_bounds_submitted_downloads(tmp_path: Path, monkeypatch):
    import concurrent.futures

    identifiers = [f"10.1000/queued-{index}" for index in range(40)]
    input_file = tmp_path / "queued.txt"
    input_file.write_text("\n".join(identifiers), encoding="utf-8")
    client = SciHubClient(
        output_dir=str(tmp_path / "out"),
        source_manager=SourceManager(sources=[], enable_year_routing=False),
    )
    peak_active = 0
    submitted = 0
    lock = threading.Lock()
    release_workers = threading.Event()
    tracked_futures = []

    class TrackingExecutor(RealThreadPoolExecutor):
        def submit(self, fn, /, *args, **kwargs):
            nonlocal peak_active, submitted
            future = super().submit(fn, *args, **kwargs)
            with lock:
                tracked_futures.append(future)
                submitted += 1
                unfinished = sum(not item.done() for item in tracked_futures)
                peak_active = max(peak_active, unfinished)
                if submitted == 8:
                    release_workers.set()
            return future

    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", TrackingExecutor)

    def fake_download(value, progress_callback=None):  # noqa: ARG001
        assert release_workers.wait(timeout=5)
        return DownloadResult(identifier=value, normalized_identifier=value, success=True)

    client.download_paper = fake_download  # type: ignore[method-assign]

    results = client.download_from_file(str(input_file), parallel=4)

    assert len(results) == 40
    assert peak_active <= 8
    assert peak_active > 4
