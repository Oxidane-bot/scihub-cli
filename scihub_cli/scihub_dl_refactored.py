#!/usr/bin/env python3
"""
Sci-Hub Batch Downloader - Refactored Version

A command-line tool to batch download academic papers from Sci-Hub.
This is the backward-compatible interface that uses the new modular architecture.
"""

import argparse
import json
import os
import re
import sys
import tempfile
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .config.settings import settings
from .config.user_config import user_config
from .models import DownloadResult
from .utils.logging import get_logger, setup_logging


def __getattr__(name: str):
    """Keep the historical module level client import available on demand."""
    if name == "SciHubClient":
        from .client import SciHubClient

        globals()[name] = SciHubClient
        return SciHubClient
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _client_class():
    # Resolve the lazy module attribute, including overrides by API clients.
    return sys.modules[__name__].SciHubClient


def _result_to_dict(result: DownloadResult) -> dict:
    return {
        "identifier": result.identifier,
        "normalized_identifier": result.normalized_identifier,
        "success": result.success,
        "source": result.source,
        "download_url": result.download_url,
        "file_path": result.file_path,
        "file_size": result.file_size,
        "download_time": result.download_time,
        "title": result.title,
        "year": result.year,
        "error": result.error,
        "md_path": result.md_path,
        "md_success": result.md_success,
        "md_error": result.md_error,
        "source_attempts": result.source_attempts,
        "html_snapshots": result.html_snapshots,
    }


def _write_failure_report(results: list[DownloadResult], output_dir: str) -> str | None:
    download_success_count = md_attempted_count = md_success_count = md_failure_count = 0
    for result in results:
        if result.success:
            download_success_count += 1
            md_attempted_count += result.md_success is not None
            md_success_count += result.md_success is True
            md_failure_count += result.md_success is False
    download_failure_count = len(results) - download_success_count

    if not download_failure_count and not md_failure_count:
        return None

    report_path = Path(output_dir) / "download-report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "total": len(results),
            "download_success": download_success_count,
            "download_failures": download_failure_count,
            "md_attempted": md_attempted_count,
            "md_success": md_success_count,
            "md_failures": md_failure_count,
        },
    }
    result_encoder = json.JSONEncoder(ensure_ascii=False)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=report_path.parent, delete=False
        ) as report_file:
            temp_path = report_file.name
            report_file.write("{\n")
            report_file.write(
                ",\n".join(
                    f"  {json.dumps(key)}: {result_encoder.encode(value)}"
                    for key, value in payload.items()
                )
            )

            def write_field(name: str, values) -> None:
                report_file.write(f",\n  {json.dumps(name)}: [")
                item_first = True
                for value in values:
                    report_file.write(",\n" if not item_first else "\n")
                    item_first = False
                    # Keep each record readable on its own line without building the
                    # full report string or nested copies of every result.
                    report_file.write("    ")
                    report_file.write(result_encoder.encode(value))
                if not item_first:
                    report_file.write("\n  ")
                report_file.write("]")

            write_field(
                "download_failures",
                (_result_to_dict(result) for result in results if not result.success),
            )
            write_field(
                "md_failures",
                (
                    _result_to_dict(result)
                    for result in results
                    if result.success and result.md_success is False
                ),
            )
            write_field("results", (_result_to_dict(result) for result in results))
            report_file.write("\n}\n")
        os.replace(temp_path, report_path)
    except Exception:
        if temp_path is not None:
            with suppress(FileNotFoundError):
                os.unlink(temp_path)
        raise
    return str(report_path)


def _parse_mirror_argument(value: str | None) -> list[str] | None:
    """Split a --mirror argument into an ordered, de-duplicated mirror list.

    A single value behaves exactly as before.  A comma-separated value keeps a
    fallback chain: MirrorManager probes the tier in parallel and rotates to the
    next mirror when one is blocked or stops exposing a PDF link.
    """
    if not value:
        return None
    mirrors: list[str] = []
    for candidate in re.split(r"[,\s]+", value.strip()):
        candidate = candidate.strip().rstrip("/")
        if candidate and candidate not in mirrors:
            mirrors.append(candidate)
    return mirrors or None


def main():
    """Main entry point for the script."""
    if len(sys.argv) > 1 and sys.argv[1] == "skill":
        from .skill_installer import main as skill_main

        return skill_main(sys.argv[2:])

    parser = argparse.ArgumentParser(
        prog="scihub-cli",
        description="Multi-source academic paper downloader.",
        epilog=(
            f"v{__version__} - Sources: OpenAlex, PMC Open Data, Europe PMC, OpenAIRE, "
            "Unpaywall, arXiv, CORE, Sci-Hub "
            "| Features: intelligent routing"
        ),
    )

    add = parser.add_argument
    add("input_file", help="Text file containing DOIs or URLs (one per line)")
    add(
        "-o",
        "--output",
        default=settings.output_dir,
        help=f"Output directory for downloaded PDFs (default: {settings.output_dir})",
    )
    mirror_options = parser.add_mutually_exclusive_group()
    mirror_options.add_argument(
        "-m",
        "--mirror",
        "--scihub-mirror",
        type=_parse_mirror_argument,
        help=(
            "Specific Sci-Hub mirror(s) to use, e.g. https://sci-hub.ren. "
            "Separate several mirrors with commas to keep a fallback chain."
        ),
    )
    mirror_options.add_argument(
        "--no-scihub",
        dest="mirror",
        action="store_const",
        const=[],
        help="Disable the Sci-Hub source and its mirror checks for this run",
    )
    for short, option, default, description in (
        ("-t", "--timeout", settings.timeout, "Request timeout in seconds"),
        ("-r", "--retries", settings.retries, "Number of retries for failed downloads"),
        ("-p", "--parallel", settings.parallel, "Number of parallel downloads (threads)"),
    ):
        add(short, option, type=int, default=default, help=f"{description} (default: {default})")
    add("--to-md", action="store_true", help="Convert downloaded PDFs to Markdown")
    add("--md-output", help="Output directory for generated Markdown (default: <pdf_output>/md)")
    add(
        "--md-backend",
        default="pymupdf4llm",
        help="Markdown conversion backend (default: pymupdf4llm)",
    )
    add("--md-overwrite", action="store_true", help="Overwrite existing Markdown files")
    add(
        "--md-warn-only",
        action="store_true",
        help="Do not fail the run if Markdown conversion fails",
    )
    add(
        "--trace-html",
        action="store_true",
        help="Capture and persist HTML snapshots for failed downloads",
    )
    add("--trace-html-dir", help="Directory for HTML snapshots (default: <output>/trace-html)")
    add(
        "--trace-html-max-chars",
        type=int,
        default=2_000_000,
        help="Maximum characters per HTML snapshot file (default: 2000000)",
    )
    add(
        "--enable-core",
        action="store_true",
        help="Enable CORE source lookups (disabled by default to avoid rate-limit slowdown)",
    )
    add("--disable-core", action="store_true", help=argparse.SUPPRESS)
    add(
        "--fast-fail",
        dest="fast_fail",
        action="store_true",
        default=True,
        help="Enable fast-fail profile (default): skip expensive bypass/recovery on permanent failures for better throughput",
    )
    add(
        "--no-fast-fail",
        dest="fast_fail",
        action="store_false",
        help="Disable fast-fail profile and allow slower but more aggressive recovery behavior",
    )
    add(
        "--download-deadline",
        type=float,
        help="Hard per-attempt download deadline in seconds (overrides auto profile)",
    )
    add(
        "--academic-only",
        dest="academic_only",
        action="store_true",
        default=True,
        help="Filter out obvious non-academic URLs before downloading (default)",
    )
    add(
        "--no-academic-only",
        dest="academic_only",
        action="store_false",
        help="Disable academic-only filtering and process all input URLs",
    )
    add("--email", help="Email for Unpaywall API (saves to config file)")
    add(
        "--resume",
        action="store_true",
        help="Reuse previously downloaded, verified PDFs from this output directory",
    )
    add("-v", "--verbose", action="store_true", help="Enable verbose logging")
    add("--version", action="version", version=f"scihub-cli v{__version__}")

    args = parser.parse_args()

    # Import the client after argparse handles --help and --version.
    client_class = _client_class()

    # Set up logging
    setup_logging(verbose=args.verbose)
    logger = get_logger(__name__)

    # Handle email configuration
    email = args.email or settings.email
    if args.email:
        user_config.set_email(args.email)
        logger.info(f"Email saved to config: {args.email}")
    elif not email:
        logger.info("No email configured; Unpaywall will be disabled for this run")

    # Initialize client with parameters
    md_output_dir = args.md_output
    if args.to_md and not md_output_dir:
        md_output_dir = os.path.join(args.output, "md")

    client = client_class(
        output_dir=args.output,
        mirrors=args.mirror,
        timeout=args.timeout,
        retries=args.retries,
        email=email,
        convert_to_md=args.to_md,
        md_output_dir=md_output_dir,
        md_backend=args.md_backend,
        md_strict=not args.md_warn_only,
        md_overwrite=args.md_overwrite,
        trace_html=args.trace_html,
        trace_html_dir=args.trace_html_dir,
        trace_html_max_chars=args.trace_html_max_chars,
        enable_core=args.enable_core and not args.disable_core,
        fast_fail=args.fast_fail,
        download_deadline_seconds=args.download_deadline,
        academic_only=args.academic_only,
        resume=args.resume,
    )

    # Download papers
    try:
        results = client.download_from_file(args.input_file, args.parallel)

        # Print failures if any
        failures = False
        for result in results:
            if not result.success:
                if not failures:
                    logger.warning("The following papers failed to download:")
                    failures = True
                logger.warning("  - %s: %s", result.identifier, result.error or "Unknown error")

        strict_md = args.to_md and not args.md_warn_only
        md_failures = False
        for result in results:
            if result.success and result.md_success is False:
                if not md_failures:
                    logger.warning("The following papers failed to convert to Markdown:")
                    md_failures = True
                logger.warning("  - %s: %s", result.identifier, result.md_error or "Unknown error")

        report_path = _write_failure_report(results, args.output)
        if report_path:
            logger.warning(f"Failure report saved to: {report_path}")

        return int(failures or (strict_md and md_failures))

    except Exception as e:
        logger.error(f"An error occurred: {e}")
        return 1


# Backward compatibility: expose the old SciHubDownloader class interface
class SciHubDownloader:
    """Legacy interface for backward compatibility."""

    def __init__(self, output_dir=None, mirror=None, timeout=None, retries=None):
        """Initialize with legacy interface."""
        mirrors = _parse_mirror_argument(mirror)
        self.client = _client_class()(
            output_dir=output_dir, mirrors=mirrors, timeout=timeout, retries=retries
        )

    def download_paper(self, identifier):
        """Download a paper (legacy interface)."""
        return self.client.download_paper(identifier)

    def download_from_file(self, input_file, parallel=None):
        """Download from file (legacy interface)."""
        return self.client.download_from_file(input_file, parallel)


if __name__ == "__main__":
    sys.exit(main())
