import json
import subprocess
import sys
from pathlib import Path

from scihub_cli.models import DownloadResult
from scihub_cli.scihub_dl_refactored import _write_failure_report


def _build_result(identifier: str, success: bool, **kwargs) -> DownloadResult:
    return DownloadResult(
        identifier=identifier,
        normalized_identifier=kwargs.pop("normalized_identifier", identifier),
        success=success,
        **kwargs,
    )


def test_write_failure_report_skips_when_all_success(tmp_path: Path):
    results = [
        _build_result(
            "10.1/ok",
            True,
            source="arXiv",
            md_success=True,
            file_path=str(tmp_path / "ok.pdf"),
        )
    ]

    report_path = _write_failure_report(results, str(tmp_path))

    assert report_path is None
    assert not (tmp_path / "download-report.json").exists()


def test_write_failure_report_contains_failures(tmp_path: Path):
    results = [
        _build_result(
            "10.1/fail-download",
            False,
            source="Unpaywall",
            error="Access denied (403)",
            source_attempts=[
                {"source": "Unpaywall", "status": "error", "error": "Access denied (403)"}
            ],
            html_snapshots=[
                {
                    "source": "Unpaywall",
                    "status_code": 403,
                    "fetcher": "requests",
                    "file_path": "trace/fail-download-403.html",
                }
            ],
        ),
        _build_result(
            "10.1/fail-md",
            True,
            source="arXiv",
            file_path=str(tmp_path / "fail-md.pdf"),
            md_success=False,
            md_error="conversion failed",
        ),
        _build_result(
            "10.1/success",
            True,
            source="CORE",
            file_path=str(tmp_path / "success.pdf"),
            md_success=True,
        ),
    ]

    report_path = _write_failure_report(results, str(tmp_path))

    assert report_path is not None
    payload = json.loads(Path(report_path).read_text(encoding="utf-8"))
    assert payload["summary"]["total"] == 3
    assert payload["summary"]["download_failures"] == 1
    assert payload["summary"]["md_failures"] == 1
    assert payload["download_failures"][0]["identifier"] == "10.1/fail-download"
    assert payload["download_failures"][0]["source_attempts"]
    assert payload["download_failures"][0]["html_snapshots"]
    assert payload["md_failures"][0]["identifier"] == "10.1/fail-md"


def test_failure_report_streams_large_unicode_diagnostics_and_keeps_json_readable(tmp_path: Path):
    diagnostic = "访问被拒绝 / challenge 页面：\u2028\u2029\u0085" + (
        "<html>错误内容</html>" * 4000
    )
    results = [
        _build_result(
            f"10.1/失败-{index}",
            False,
            error=diagnostic,
            source_attempts=[{"source": "测试源", "status": "error", "error": diagnostic}],
            html_snapshots=[{"source": "测试源", "html": diagnostic}],
        )
        for index in range(4)
    ]

    report_path = _write_failure_report(results, str(tmp_path))
    serialized = Path(report_path).read_text(encoding="utf-8")
    payload = json.loads(serialized)

    assert payload["summary"]["download_failures"] == 4
    assert payload["download_failures"][0]["identifier"] == "10.1/失败-0"
    assert payload["results"][0]["html_snapshots"][0]["html"] == diagnostic
    assert '\n  "results": [\n' in serialized


def test_failure_report_does_not_replace_existing_report_on_write_error(
    tmp_path: Path, monkeypatch
):
    from scihub_cli import scihub_dl_refactored

    report = tmp_path / "download-report.json"
    report.write_text("existing report", encoding="utf-8")
    result = _build_result("10.1/fail", False)

    def fail_conversion(_result):
        raise RuntimeError("serialization failed")

    monkeypatch.setattr(scihub_dl_refactored, "_result_to_dict", fail_conversion)
    try:
        _write_failure_report([result], str(tmp_path))
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected report generation to fail")

    assert report.read_text(encoding="utf-8") == "existing report"
    assert list(tmp_path.glob("tmp*")) == []


def test_failure_report_omits_non_json_metadata(tmp_path: Path):
    report_path = _write_failure_report(
        [_build_result("10.1/non-json", False, metadata={"private": object()})],
        str(tmp_path),
    )

    payload = json.loads(Path(report_path).read_text(encoding="utf-8"))
    assert "metadata" not in payload["results"][0]


def test_client_import_does_not_load_html_parser_until_needed():
    check = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, scihub_cli.client; assert 'selectolax' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert check.returncode == 0, check.stderr


def test_cli_uses_a_patched_module_level_client(tmp_path: Path, monkeypatch):
    from scihub_cli import scihub_dl_refactored

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def download_from_file(self, _path, _parallel):
            return []

    monkeypatch.setitem(vars(scihub_dl_refactored), "SciHubClient", FakeClient)
    monkeypatch.setattr(
        sys,
        "argv",
        ["scihub-cli", str(tmp_path / "input.txt"), "--output", str(tmp_path)],
    )

    assert scihub_dl_refactored.main() == 0
