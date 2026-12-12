import hashlib
import json
from pathlib import Path

from scihub_cli.client import SciHubClient
from scihub_cli.core.resume import ResumeCache


def _pdf_bytes() -> bytes:
    return b"%PDF-1.7\n" + (b"resume test content\n" * 700)


class _Sources:
    def __init__(self, forbidden=False):
        self.calls = 0
        self.forbidden = forbidden

    def get_pdf_url_with_metadata(self, identifier):
        self.calls += 1
        if self.forbidden:
            raise AssertionError("resume hit should not query sources")
        return (
            "https://example.test/paper.pdf",
            {"title": "Cached Paper", "year": 2024},
            "test-source",
        )


class _Downloader:
    def __init__(self):
        self.calls = 0

    def download_file(self, url, output_path, progress_callback=None):
        self.calls += 1
        Path(output_path).write_bytes(_pdf_bytes())
        if progress_callback:
            progress_callback(len(_pdf_bytes()), len(_pdf_bytes()))
        return True, None


class _Converter:
    def __init__(self):
        self.calls = 0

    def convert(self, pdf_path, md_path, *, options):
        self.calls += 1
        Path(md_path).write_text(f"converted {Path(pdf_path).name}", encoding="utf-8")
        return True, None


def _client(output: Path, sources, downloader, **kwargs):
    return SciHubClient(
        output_dir=str(output),
        source_manager=sources,
        downloader=downloader,
        resume=kwargs.pop("resume", True),
        **kwargs,
    )


def test_default_client_does_not_write_resume_metadata(tmp_path: Path):
    output = tmp_path / "output"
    sources, downloader = _Sources(), _Downloader()
    result = _client(output, sources, downloader, resume=False).download_paper("10.1234/paper")

    assert result.success
    assert not (output / ResumeCache.DIRECTORY).exists()


def test_resume_records_then_reuses_verified_pdf_without_source_lookup(tmp_path: Path):
    output = tmp_path / "output"
    result = _client(output, _Sources(), _Downloader()).download_paper("10.1234/Paper")
    assert result.success and result.source == "test-source"

    sources, downloader = _Sources(forbidden=True), _Downloader()
    cached = _client(output, sources, downloader).download_paper("10.1234/Paper")

    assert cached.success
    assert cached.source == "local-resume"
    assert cached.file_path == result.file_path
    assert cached.file_size == result.file_size
    assert sources.calls == downloader.calls == 0
    manifest = next((output / ResumeCache.DIRECTORY).glob("*.json"))
    contents = manifest.read_text(encoding="utf-8")
    assert "10.1234/Paper" not in contents
    assert json.loads(contents)["key"] == hashlib.sha256(b"10.1234/Paper").hexdigest()


def test_cache_keys_are_exact_and_isolated_by_output_directory(tmp_path: Path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    pdf = first / "paper.pdf"
    pdf.write_bytes(_pdf_bytes())
    cache = ResumeCache(str(first))
    assert cache.remember("10.1234/Paper", str(pdf))

    assert cache.lookup("10.1234/Paper") is not None
    assert cache.lookup("10.1234/paper") is None
    assert ResumeCache(str(second)).lookup("10.1234/Paper") is None


def test_same_size_corruption_and_missing_pdf_fall_back_to_download(tmp_path: Path):
    output = tmp_path / "output"
    original = _client(output, _Sources(), _Downloader()).download_paper("10.1234/paper")
    pdf_path = Path(original.file_path)
    damaged = bytearray(pdf_path.read_bytes())
    damaged[-1] ^= 0x01
    pdf_path.write_bytes(damaged)

    sources, downloader = _Sources(), _Downloader()
    repaired = _client(output, sources, downloader).download_paper("10.1234/paper")
    assert repaired.success and repaired.source == "test-source"
    assert sources.calls == downloader.calls == 1

    Path(repaired.file_path).unlink()
    missing_sources, missing_downloader = _Sources(), _Downloader()
    redownloaded = _client(output, missing_sources, missing_downloader).download_paper(
        "10.1234/paper"
    )
    assert redownloaded.success and redownloaded.source == "test-source"
    assert missing_sources.calls == missing_downloader.calls == 1


def test_cache_rejects_symlink_and_path_traversal_records(tmp_path: Path):
    output = tmp_path / "output"
    output.mkdir()
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(_pdf_bytes())
    cache = ResumeCache(str(output))
    identifier = "10.1234/restricted"
    assert cache._ensure_cache_dir()
    digest = hashlib.sha256(outside.read_bytes()).hexdigest()
    key = cache._key(identifier)
    manifest = output / ResumeCache.DIRECTORY / f"{key}.json"
    record = {
        "version": 1,
        "key": key,
        "filename": "../outside.pdf",
        "size": outside.stat().st_size,
        "sha256": digest,
    }
    manifest.write_text(json.dumps(record), encoding="utf-8")
    assert cache.lookup(identifier) is None

    manifest.write_text(json.dumps({**record, "filename": "linked.pdf"}), encoding="utf-8")
    (output / "linked.pdf").symlink_to(outside)
    assert cache.lookup(identifier) is None


def test_wrong_key_and_invalid_json_are_cache_misses(tmp_path: Path):
    output = tmp_path / "output"
    output.mkdir()
    cache = ResumeCache(str(output))
    cache._ensure_cache_dir()
    identifier = "10.1234/wrong-key"
    path = output / ResumeCache.DIRECTORY / f"{cache._key(identifier)}.json"
    path.write_text("{", encoding="utf-8")
    assert cache.lookup(identifier) is None
    path.write_text(json.dumps({"version": 1, "key": "other"}), encoding="utf-8")
    assert cache.lookup(identifier) is None


def test_resume_hit_still_runs_markdown_conversion_and_emits_completion(tmp_path: Path):
    output = tmp_path / "output"
    identifier = "10.1234/markdown"
    _client(output, _Sources(), _Downloader()).download_paper(identifier)
    converter = _Converter()
    client = _client(
        output,
        _Sources(forbidden=True),
        _Downloader(),
        convert_to_md=True,
        md_converter=converter,
        md_overwrite=True,
    )
    progress = []

    result = client.download_paper(identifier, progress.append)

    assert result.success and result.source == "local-resume"
    assert result.md_success is True
    assert converter.calls == 1
    assert progress[-1].done is True
    assert progress[-1].bytes_downloaded == result.file_size


def test_cache_index_write_failure_does_not_fail_download(tmp_path: Path, monkeypatch):
    from scihub_cli.core import resume as resume_module

    def fail_replace(_source, _destination):
        raise OSError("disk refused index update")

    monkeypatch.setattr(resume_module.os, "replace", fail_replace)
    output = tmp_path / "output"
    result = _client(output, _Sources(), _Downloader()).download_paper("10.1234/write-fail")

    assert result.success
    assert result.source == "test-source"


def test_cli_resume_flag_is_passed_to_client(tmp_path: Path, monkeypatch):
    from scihub_cli import scihub_dl_refactored

    captured = {}

    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def download_from_file(self, _path, _parallel):
            return []

    monkeypatch.setattr(scihub_dl_refactored, "_client_class", lambda: FakeClient)
    monkeypatch.setattr(
        "sys.argv",
        ["scihub-cli", str(tmp_path / "ids.txt"), "--output", str(tmp_path), "--resume"],
    )

    assert scihub_dl_refactored.main() == 0
    assert captured["resume"] is True
