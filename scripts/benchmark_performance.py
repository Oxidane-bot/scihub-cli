#!/usr/bin/env python3
"""Offline CLI, report, and batch performance comparison."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent.parent
MARKER = "__BENCH_JSON__="
CLI_WORKER = r"""
import json, os, resource, runpy, sys
from pathlib import Path
import scihub_cli
if not Path(scihub_cli.__file__).resolve().is_relative_to(Path(os.environ['SCIHUB_BENCH_CHECKOUT']).resolve()):
    raise RuntimeError('CLI imported from outside requested checkout')
try:
    sys.argv = ['scihub-cli', sys.argv[1]]
    runpy.run_module('scihub_cli', run_name='__main__')
except SystemExit:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print('__BENCH_JSON__=' + json.dumps({'peak_rss_mib': peak / (1024*1024 if sys.platform == 'darwin' else 1024)}))
    raise
"""
WORKER = r"""
import json, os, resource, sys, time
from pathlib import Path
sys.path.insert(0, os.environ['SCIHUB_BENCH_CHECKOUT'])
import scihub_cli
if not Path(scihub_cli.__file__).resolve().is_relative_to(Path(os.environ['SCIHUB_BENCH_CHECKOUT']).resolve()):
    raise RuntimeError('imported package from outside requested checkout')
from scihub_cli.models import DownloadResult
kind = sys.argv[1]
if kind == 'report':
    from scihub_cli.scihub_dl_refactored import _write_failure_report
    count, output = int(sys.argv[2]), os.environ['SCIHUB_OUTPUT_DIR']
    results = [DownloadResult(
        identifier=f'10.1234/failure-{i}', normalized_identifier=f'10.1234/failure-{i}',
        success=False, error='synthetic failure: ' + ('x' * 180),
        source_attempts=[{'source': 'source-a', 'status': 'error', 'error': 'x' * 180}],
        html_snapshots=[{'source': 'source-a', 'status_code': 403, 'html': 'h' * 512}],
    ) for i in range(count)]
    started = time.perf_counter()
    path = _write_failure_report(results, output)
    elapsed = time.perf_counter() - started
    if path is None or not Path(path).is_file():
        raise RuntimeError('failure report was not written')
    details = {'scope_s': elapsed, 'report_bytes': os.path.getsize(path), 'entries': count}
elif kind == 'batch':
    from scihub_cli.client import SciHubClient
    from scihub_cli.core.source_manager import SourceManager
    expected, input_path, parallel = int(sys.argv[2]), sys.argv[3], int(sys.argv[4])
    client = SciHubClient(
        output_dir=os.environ['SCIHUB_OUTPUT_DIR'],
        source_manager=SourceManager(sources=[], enable_year_routing=False),
    )
    def offline_download(identifier, progress_callback=None):
        return DownloadResult(identifier=identifier, normalized_identifier=identifier, success=True)
    client.download_paper = offline_download
    started = time.perf_counter()
    results = client.download_from_file(input_path, parallel=parallel)
    elapsed = time.perf_counter() - started
    if len(results) != expected:
        raise RuntimeError(f'expected {expected} results, got {len(results)}')
    details = {'scope_s': elapsed, 'entries': len(results)}
else:
    raise ValueError(kind)
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
details['peak_rss_mib'] = peak / (1024*1024 if sys.platform == 'darwin' else 1024)
print('__BENCH_JSON__=' + json.dumps(details))
"""


def _environment(checkout: Path, work: Path) -> dict[str, str]:
    env = os.environ.copy()
    for name in ("CORE_API_KEY", "OPENALEX_API_KEY", "SCIHUB_CLI_EMAIL"):
        env.pop(name, None)
    env.update(
        PYTHONPATH=str(checkout),
        SCIHUB_BENCH_CHECKOUT=str(checkout),
        SCIHUB_OUTPUT_DIR=str(work / "output"),
        HOME=str(work / "home"),
        XDG_CONFIG_HOME=str(work / "xdg"),
    )
    (work / "home").mkdir()
    return env


def _child(checkout: Path, command: list[str]) -> tuple[float, dict]:
    with tempfile.TemporaryDirectory(prefix="scihub-bench-") as temp:
        work = Path(temp)
        env = _environment(checkout, work)
        started = time.perf_counter()
        result = subprocess.run(
            command, cwd=checkout, env=env, capture_output=True, text=True, check=False
        )
        wall = time.perf_counter() - started
    if result.returncode != 0:
        raise RuntimeError(f"child failed ({result.returncode}): {result.stderr[-2000:]}")
    for line in reversed(result.stdout.splitlines()):
        if line.startswith(MARKER):
            return wall, json.loads(line[len(MARKER) :])
    raise RuntimeError(f"child returned no measurement marker: {result.stdout[-1000:]}")


def _write_input(path: Path, workload: str, count: int) -> None:
    with path.open("w", encoding="utf-8") as output:
        if workload == "repeated":
            output.writelines("10.5555/repeated-paper\n" for _ in range(count))
        elif workload == "mixed":
            output.writelines(f"10.5555/mixed-paper-{i % 250}\n" for i in range(count))
        else:
            output.writelines(f"10.5555/unique-paper-{i}\n" for i in range(count))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=ROOT)
    parser.add_argument("--baseline", type=Path, help="Optional comparison source checkout")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--report-count", type=int, default=20_000)
    parser.add_argument("--count", type=int, default=30_000, help="Entries per batch workload")
    parser.add_argument("--parallel", type=int, default=4)
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args()
    if min(args.repeats, args.report_count, args.count, args.parallel) < 1:
        parser.error("repeats, report-count, count, and parallel must be positive")

    checkouts = [("checkout", args.checkout.resolve())]
    if args.baseline:
        checkouts.insert(0, ("baseline", args.baseline.resolve()))
    for _label, checkout in checkouts:
        if not (checkout / "scihub_cli" / "client.py").is_file():
            parser.error("checkout must contain scihub_cli/client.py")

    samples = []
    python = sys.executable
    with tempfile.TemporaryDirectory(prefix="scihub-benchmark-inputs-") as temp:
        inputs = Path(temp)
        for workload in ("repeated", "mixed", "unique"):
            _write_input(inputs / f"{workload}.txt", workload, args.count)
        for label, checkout in checkouts:
            for flag in ("--help", "--version"):
                cli_runs = [
                    _child(checkout, [python, "-c", CLI_WORKER, flag]) for _ in range(args.repeats)
                ]
                cli_details = [details for _wall, details in cli_runs]
                samples.append(
                    {
                        "checkout": label,
                        "workload": f"CLI {flag}",
                        "entries": 1,
                        "scope": "child wall: interpreter startup, imports, CLI output and exit",
                        "wall_s": median([wall for wall, _details in cli_runs]),
                        "peak_rss_mib": median([s["peak_rss_mib"] for s in cli_details]),
                    }
                )

            command = [python, "-c", WORKER, "report", str(args.report_count)]
            report_runs = [_child(checkout, command) for _ in range(args.repeats)]
            report_samples = [details for _wall, details in report_runs]
            samples.append(
                {
                    "checkout": label,
                    "workload": "failure report",
                    "entries": args.report_count,
                    "scope": "wall includes process/setup/write; scope_s is report generation",
                    "wall_s": median([wall for wall, _details in report_runs]),
                    "scope_s": median([s["scope_s"] for s in report_samples]),
                    "peak_rss_mib": median([s["peak_rss_mib"] for s in report_samples]),
                    "report_bytes": report_samples[-1]["report_bytes"],
                }
            )

            for workload in ("repeated", "mixed", "unique"):
                batch_samples = []
                for _ in range(args.repeats):
                    command = [
                        python,
                        "-c",
                        WORKER,
                        "batch",
                        str(args.count),
                        str(inputs / f"{workload}.txt"),
                        str(args.parallel),
                    ]
                    batch_samples.append(_child(checkout, command))
                batch_details = [details for _wall, details in batch_samples]
                samples.append(
                    {
                        "checkout": label,
                        "workload": f"batch {workload} (-p {args.parallel})",
                        "entries": args.count,
                        "scope": "scope_s is download_from_file; RSS includes child imports and setup",
                        "wall_s": median([wall for wall, _details in batch_samples]),
                        "scope_s": median([s["scope_s"] for s in batch_details]),
                        "peak_rss_mib": median([s["peak_rss_mib"] for s in batch_details]),
                        "results": batch_details[-1]["entries"],
                    }
                )

    if args.format == "json":
        print(json.dumps(samples, indent=2))
    else:
        print(
            f"Offline benchmark, repeats={args.repeats}, batch count={args.count}, report count={args.report_count}"
        )
        print("Each row is measured in fresh Python subprocesses. RSS is peak MiB.")
        print(
            "Wall time includes interpreter startup. Scope time covers the measured function only."
        )
        print(
            "| Checkout | Workload | Entries | Scope seconds | Wall seconds | Peak RSS MiB | Results |"
        )
        print("|---|---|---:|---:|---:|---:|---:|")
        for row in samples:
            scope = row.get("scope_s")
            wall = row.get("wall_s")
            scope_text = f"{scope:.3f}" if scope is not None else "—"
            wall_text = f"{wall:.3f}" if wall is not None else "—"
            rss_text = f"{row.get('peak_rss_mib', 0):.1f}" if "peak_rss_mib" in row else "—"
            print(
                f"| {row['checkout']} | {row['workload']} | {row['entries']} | "
                f"{scope_text} | {wall_text} | {rss_text} | {row.get('results', '—')} |"
            )


if __name__ == "__main__":
    main()
