# Sci-Hub CLI

A command-line tool for batch downloading academic papers with multi-source support (OpenAlex, Europe PMC, OpenAIRE, Sci-Hub, Unpaywall, arXiv, CORE).

*Read this in other languages: [English](README.md), [简体中文](README.zh-CN.md)*

## Features

- **Multi-Source Support**: Intelligently routes downloads across multiple sources
  - **OpenAlex**: OA metadata + full-text link discovery (no email required)
  - **PMC Open Data** checks the current version and open-access PDF for a DOI or PMCID
  - **Europe PMC**: OA full-text links for biomedical literature (no email required)
  - **OpenAIRE**: Repository-link fallback after faster OA sources (no email required)
  - **arXiv**: Prioritized for preprints (free, no API key needed)
  - **Unpaywall**: For open access papers (requires email)
  - **Sci-Hub**: Fallback for older papers, disabled with `--no-scihub`
  - **CORE**: Additional OA fallback (disabled by default; opt in with `--enable-core`)
- **Smart Year-Based Routing**:
  - Papers before 2021: OA sources first, optional Sci-Hub fallback
  - Papers 2021+: OA sources only (skip Sci-Hub)
- **Parallel Source Querying**: Fast sources queried in parallel with slow-source fallback
- **Article-Specific Mirror Testing**: Checks a probe article for a PDF or a download link
- **Smart Metadata Caching**: Avoids redundant API calls across sources
- **Smart Fallback**: Automatically tries alternative sources if primary fails
- **Flexible Input**: Download papers using DOIs, arXiv IDs, or URLs
- Batch processing from a text file
- Customizable output directory
- Robust error handling and retries
- PDF validation (rejects HTML files)
- Progress reporting
- **Metadata-based Filenames**: Automatically names files as `[YYYY] - [Title].pdf` for easy organization

## Recent Updates

### v0.6.2

- Forward the Sci-Hub article-page `Referer` when downloading PDFs hosted on `sci.bban.top` and other Sci-Hub hosts, using thread-safe per-URL referer tracking and invalidating mirror caches when `bban.top` downloads fail.
- Detect Cloudflare Turnstile interstitials on Sci-Hub mirrors as block pages, reject self-redirect download links, and send the `scihub_verified=1` cookie on `sci-hub.*` page requests.

### v0.6.1

- OpenAlex and Unpaywall now retain up to two additional open PDF copies per source on separate hosts. The client skips duplicate URLs and rejects provider responses that report a different DOI.
- Batches with repeated inputs use less memory while preserving input order and a separate result for each entry.
- Shared metadata lookups and HTML parsing reduce duplicate work across providers.

### v0.6.0

- Parse HTML with Lexbor, extract PMC metadata and PDF links in one pass, and skip links that lead back to the article or to a verification page.
- Read input line by line, cap the number of queued downloads and stream failure reports. Sequential downloads use per-host throttling without a fixed two-second pause between papers.
- Added `--resume` to reuse verified local PDFs. DOI lookups now resolve the publication year only when it affects fallback routing.
- Added [PMC Open Data](https://pmc.ncbi.nlm.nih.gov/tools/cloud/) for current open copies and moved OpenAIRE lookups to the [Graph API](https://graph.openaire.eu/docs/apis/graph-api/searching-entities/filtering-search-results/).
- Unified legacy arXiv IDs and [arXiv-assigned DOIs](https://info.arxiv.org/help/doi.html) with the standard arXiv download path. Direct PDF links skip metadata requests.
- Restored default mirrors for older or undated papers. Use `--no-scihub` to skip that source and its mirror checks.

### v0.5.4

- Retained unique alternate candidate URLs and added bounded cross-source fallback when a primary
  candidate fails
- Safely deduplicated equivalent arXiv, PMC, and DOI inputs, and routed direct arXiv PDF URLs
  straight to download
- Added crash-safe process reservations with stale/dead-process recovery
- Respected provider `Retry-After` responses and added host throttling; improved OpenAIRE parsing
  and added bounded deadline grace for OSTI downloads
- Tuned the default download parallelism to `4` based on open-access batch benchmarks; increase it
  explicitly with `--parallel` when appropriate

### v0.5.3

- Repaired the wheel-install network E2E and added CI for Python 3.10-3.14
- Added test, lint, build, and installed-wheel checks before PyPI publishing
- Fixed CLI/package version drift, unreadable-input exit codes, and arXiv retry classification
- Prevented existing or concurrent downloads from being overwritten by filename collisions
- Removed stale default Sci-Hub mirrors; mirror domains must be supplied and pass an article-specific check
- Added a streamed download size limit and private permissions for local configuration and logs
- Stopped forwarding landing-page query strings to the optional `r.jina.ai` reader fallback

### v0.5.2

- Added personal Skill installation for GitHub Copilot, OpenClaw, and OpenCode
- Kept Gemini CLI in the default installation alongside the new targets

### v0.5.1

- Added `scihub-cli skill install` to install a bundled Skill for Codex, Claude Code, and Gemini CLI
- Added OpenAIRE as a sequential OA fallback after faster sources

### v0.4.1

- Improved `--to-md` stability by serializing Markdown conversion internally, reducing random converter crashes under parallel downloads
- Added release guidance for stale `uv tool` environments that may still run old converter code

### v0.5.0

- Enabled `--academic-only` filtering by default to exclude obvious non-academic links before download
- Added high-signal URL normalization/deduplication for noisy inputs (tracking params/fragments/`www` variants)
- Added OpenAlex source integration and improved OA-first routing behavior
- Added Europe PMC OA source (biomedical OA coverage, no email required)
- Improved fail-fast behavior for challenge/paywall pages to reduce wasted retries
- Added robust PMC fallback to EuropePMC render endpoints when primary PMC PDF URLs return HTML
- The v0.5.0 release used a default parallelism of `16` for better speed/success balance on large
  batches

### Current defaults

- Default download parallelism is `4`, which improves reliability with rate-limited open-access
  providers. Increase it explicitly with `--parallel` when the input set and providers can support
  higher concurrency.

## Installation

[uv](https://docs.astral.sh/uv/) is an extremely fast Python package and project manager, written in Rust.

### Install uv

```bash
# macOS and Linux
curl -LsSf https://astral.sh/uv/install.sh | sh

# Windows
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

### Install scihub-cli (recommended)

```bash
# From PyPI
pip install scihub-cli

# Or install globally with uv
uv tool install scihub-cli

# Try without installing (temporary run)
uvx scihub-cli papers.txt
```

### Development / source install

```bash
# Install from the current directory while developing
uv tool install .

# Or install from GitHub for an unreleased snapshot
uv tool install git+https://github.com/Oxidane-bot/scihub-cli.git
```

**Note**: `pip install` and `uv tool install scihub-cli` use the published release. `uv tool install .` is best for local development.

### Install the bundled AI coding-agent Skill

After installing the CLI, install its bundled Skill into all supported user-level agents:

```bash
scihub-cli skill install
```

The default targets are Codex, Claude Code, Gemini CLI, GitHub Copilot, OpenClaw, and OpenCode.
Select targets explicitly (or replace an existing Skill) when needed:

```bash
scihub-cli skill install --target copilot,openclaw,opencode
scihub-cli skill install --target gemini-cli --force
```

The Skill tells an agent how to prepare batch inputs, run the downloader, and verify results. It
does not configure an MCP server. Cursor is not listed because its public customization format is
Rules/Commands rather than a native user-level `SKILL.md` location.

### Global vs Temporary Usage

- **Global Installation**: Use `pip install scihub-cli` or `uv tool install scihub-cli`
- **Temporary Usage**: Use `uvx scihub-cli` to run the tool without installing it
- **Source Code**: Clone the repo and run directly with Python for development

### Manual Installation (Alternative)

If you prefer to run directly from source:

1. Clone this repository:
   ```
   git clone https://github.com/Oxidane-bot/scihub-cli.git
   cd scihub-cli
   ```

2. Sync dependencies with the lockfile:
   ```bash
   uv sync --frozen
   ```

3. Run directly with Python:
   ```bash
   uv run python -m scihub_cli input_file.txt
   ```

### Troubleshooting Installation

If you encounter issues with the installation, try the following:

1. Ensure you have Python 3.10+ installed:
   ```bash
   python --version
   ```

2. Verify uv is installed correctly:
   ```bash
   uv --version
   ```

3. Check if the command is in your PATH:
   ```bash
   # On Windows
   where scihub-cli
   
   # On macOS/Linux
   which scihub-cli
   ```

4. If you get "command not found" errors after installation:
   ```bash
   # Update shell environment
   uv tool update-shell
   
   # Manual PATH refresh
   # On Windows
   $env:Path = [System.Environment]::GetEnvironmentVariable("Path","User")
   
   # On macOS/Linux
   source ~/.bashrc  # or .zshrc, .bash_profile, etc.
   ```

5. If having issues, try:
   ```bash
   # Upgrade a PyPI install
   pip install --upgrade scihub-cli

   # List installed tools
   uv tool list
   
   # Upgrade a tool
   uv tool upgrade scihub-cli
   
   # Reinstall
   uv tool uninstall scihub-cli
   uv tool install scihub-cli
   ```

6. If `--to-md` still behaves like an old version after upgrade, force refresh the local tool environment:
   ```bash
   # Published release
   uv tool install --force --reinstall --refresh scihub-cli

   # Local development checkout
   uv tool install --force --reinstall --refresh .
   ```

## Usage

### Basic Usage

```bash
# If installed with uv
scihub-cli input_file.txt

# If running temporarily with uv
uvx scihub-cli input_file.txt

# If running directly from source repository
uv run python -m scihub_cli input_file.txt
```

Where `input_file.txt` is a text file containing DOIs or paper URLs, one per line.

### Resume a batch

Use `--resume` on the first run and on subsequent runs with the same output directory.

```bash
scihub-cli papers.txt -o research/papers --resume
```

Each successful download saves a verification record under `.scihub-cli-resume/` in the output directory.
On the next run, the client checks the input identifier, PDF size and SHA-256 digest before reusing a local file.
Failed entries, missing files and files that fail verification go through the normal download process.
Markdown conversion still follows your `--to-md` settings.

Reusing a PDF skips remote update checks. Omit `--resume` to fetch a fresh copy.
The default behavior keeps existing files and adds a numeric suffix when names collide.

### Input File Format

Create a text file with one identifier per line. Supports:
- **DOIs**: `10.1038/nature12373`
- **arXiv IDs and DOIs** include `2301.12345`, `arxiv:2401.00001v2`, `hep-th/9901001` and `10.48550/arXiv.2005.14165`
- **PMC IDs** include `PMC6505544`
- **URLs**:
  - DOI URLs: `https://doi.org/10.1126/science.abc1234`
  - Direct PDF URLs: `https://files.eric.ed.gov/fulltext/EJ1358705.pdf`
  - PMC article URLs: `https://pmc.ncbi.nlm.nih.gov/articles/PMC6505544/`
  - OA landing pages (auto PDF extraction): `https://example.org/article/123`

Example `papers.txt`:
```
# Comments start with a hash symbol
10.1038/s41586-020-2649-2
2301.12345
arxiv:2401.00001
https://files.eric.ed.gov/fulltext/EJ1358705.pdf
https://pmc.ncbi.nlm.nih.gov/articles/PMC6505544/
10.1016/s1003-6326(21)65629-7
```

### Optional Email (Unpaywall)

Set an email if you want Unpaywall open-access lookup. If no email is provided, Unpaywall is skipped automatically.

```bash
# Enable Unpaywall by setting email
scihub-cli papers.txt --email your-email@university.edu
```

The CLI saves the email in `~/.scihub-cli/config.json`. It can also be included in OpenAlex and Crossref requests.

### Command-Line Options

```
usage: scihub-cli [-h] [-o OUTPUT] [--resume] [-m MIRROR | --no-scihub] [-t TIMEOUT] [-r RETRIES] [-p PARALLEL]
                  [--enable-core] [--fast-fail] [--no-fast-fail] [--academic-only]
                  [--no-academic-only]
                  [--email EMAIL] [-v] [--version] input_file

Download academic papers from multiple open-access sources, with optional Sci-Hub fallback.

positional arguments:
  input_file            Text file containing DOIs or URLs (one per line)

options:
  -h, --help            show this help message and exit
  -o OUTPUT, --output OUTPUT
                        Output directory for downloaded PDFs (default: ./downloads)
  --resume              Verify and reuse PDFs saved with --resume in this output directory
  -m MIRROR, --mirror MIRROR, --scihub-mirror MIRROR
                        Override defaults with one or more comma-separated mirrors
  --no-scihub           Disable the Sci-Hub source and its mirror checks
  -t TIMEOUT, --timeout TIMEOUT
                        Request timeout in seconds (default: 15)
  -r RETRIES, --retries RETRIES
                        Number of retries for failed downloads (default: 3)
  -p PARALLEL, --parallel PARALLEL
                        Number of parallel downloads (threads) (default: 4)
  --to-md              Convert downloaded PDFs to Markdown
  --md-output MD_OUTPUT
                        Output directory for generated Markdown (default: <pdf_output>/md)
  --md-backend MD_BACKEND
                        Markdown conversion backend (default: pymupdf4llm)
  --md-overwrite        Overwrite existing Markdown files
  --md-warn-only        Do not fail the run if Markdown conversion fails
  --trace-html          Capture and persist HTML snapshots for failed downloads
  --trace-html-dir TRACE_HTML_DIR
                        Directory for HTML snapshots (default: <output>/trace-html)
  --trace-html-max-chars TRACE_HTML_MAX_CHARS
                        Maximum characters per HTML snapshot file (default: 2000000)
  --enable-core         Enable CORE source lookups (disabled by default to avoid rate-limit slowdown)
  --fast-fail           Skip bypass and HTML recovery on permanent failures (default)
  --no-fast-fail        Allow slower bypass and HTML recovery attempts
  --download-deadline DOWNLOAD_DEADLINE
                        Hard per-attempt download deadline in seconds
  --academic-only       Filter out obvious non-academic URLs before downloading (default)
  --no-academic-only    Disable academic-only filtering and process all input URLs
  --email EMAIL         Email for Unpaywall API (saves to config file)
  -v, --verbose         Enable verbose logging
  --version             show program's version number and exit
```

### Configuration

scihub-cli stores configuration in `~/.scihub-cli/config.json`:

```json
{
  "email": "your-email@university.edu"
}
```

You can edit this file directly or use `--email` to update it.

The directory is created with mode `0700` and the file with mode `0600` on
POSIX systems. Downloads are capped at 100 MiB by default; set the positive
`SCIHUB_MAX_FILE_SIZE` environment variable (bytes) to use a different cap.

Version 0.6.0 restores default Sci-Hub mirrors. Use `--mirror` to replace
the list for one run or `--no-scihub` to disable this source entirely. The two options
are mutually exclusive. Set `SCIHUB_MIRROR_PROBE_DOI` to choose the article used for
mirror checks.

### Examples

```bash
# Basic usage
scihub-cli papers.txt

# Download PDFs and convert them to Markdown
# Default markdown output: <pdf_output_dir>/md
scihub-cli --to-md papers.txt

# Custom markdown output directory
scihub-cli --to-md --md-output research/markdown papers.txt

# Enable failure diagnostics (source attempts + HTML snapshots in download-report.json)
scihub-cli --to-md --md-warn-only --trace-html papers.txt

# Fast-fail is enabled by default (and default parallelism is 4)
scihub-cli -r 1 -t 8 papers.txt

# Academic-only filtering is enabled by default
scihub-cli papers.txt

# Disable academic-only filtering (process all URLs)
scihub-cli --no-academic-only papers.txt

# Disable fast-fail when you want slower but more aggressive recovery
scihub-cli --no-fast-fail papers.txt

# Opt in to CORE (off by default)
scihub-cli --enable-core papers.txt

# Specify output directory
scihub-cli -o research/papers papers.txt

# Run the mixed sample without Sci-Hub
uv run --locked scihub-cli docs/sample_oa_identifiers.txt --no-scihub -o downloads/oa

# Increase verbosity
scihub-cli -v papers.txt
```

## How It Works

The tool uses intelligent multi-source routing:

1. Read identifiers line by line, group equivalent inputs and return results in input order.
2. Handle direct links and repository identifiers first. For ordinary DOIs, try the fast open-access sources, then OpenAIRE.
3. If the publication year affects fallback routing, check cached metadata before querying Crossref.
   By default, only papers from before 2021 or with an unknown year proceed to Sci-Hub. Use `--no-scihub` to skip this step.
4. Download and validate the file.
   - Get PDF URL from selected source
   - Download with progress tracking
   - Validate PDF (reject HTML files)
   - Generate filename from metadata: `[YYYY] - [Title].pdf`

### Why Multi-Source?

- **Sci-Hub**: A fallback for older or undated papers when an available mirror passes the article check
- **Unpaywall**: Open-access discovery that requires an email address
- **Combined**: OA-first routing with optional, article-checked Sci-Hub fallback

### Domain-Specific User-Agents

The tool automatically adapts HTTP headers for different publishers:
- **MDPI**: Uses `curl/8.0.0` (required by their CDN)
- **Others**: Uses browser User-Agent for compatibility

## Coverage and Success Rates

OpenAlex and Unpaywall can each return up to two extra PDF links from distinct
open repositories. The client tries the primary links first and skips duplicate
URLs. If a provider reports a different DOI, the client discards that response.

The [sample list](docs/sample_oa_identifiers.txt) includes 28 inputs and retains unresolved cases.
Check `download-report.json` in the output directory when a run has failures. Results vary
with the identifier, publication date, OA availability, provider rate limits,
network conditions, and whether a working optional mirror or Unpaywall email
is configured. The project does not promise a fixed percentage.

## Limitations

- Not all papers are available through Sci-Hub or Unpaywall
- Unpaywall only covers open access papers
- Some publishers may block automated downloads
- Mirror availability changes frequently, including for the built-in list
- `r.jina.ai` fallback requests omit query strings, so pages that require a query parameter may not recover
- A 100 MiB per-file cap prevents accidental/unbounded downloads; large papers require `SCIHUB_MAX_FILE_SIZE`

## Use with AI Agents (MCP)

[paper-download-mcp](https://github.com/Oxidane-bot/paper-download-mcp) is a separate MCP server built on the same core and published on PyPI. It exposes paper downloading as a tool your agent can call. Install `uv` first (`uvx --version` to verify), then:

### Claude Code

```bash
claude mcp add --transport stdio --scope project --env PAPER_DOWNLOAD_EMAIL=your-email@university.edu paper-download -- uvx paper-download-mcp
```

### Claude Desktop

Edit MCP config (`~/Library/Application Support/Claude/claude_desktop_config.json` on macOS, `%APPDATA%\Claude\claude_desktop_config.json` on Windows):

```json
{
  "mcpServers": {
    "paper-download": {
      "command": "uvx",
      "args": ["paper-download-mcp"],
      "env": {
        "PAPER_DOWNLOAD_EMAIL": "your-email@university.edu"
      }
    }
  }
}
```

### Codex

```bash
codex mcp add paper-download --env PAPER_DOWNLOAD_EMAIL=your-email@university.edu -- uvx paper-download-mcp
```

## Legal Disclaimer

This tool is provided for educational and research purposes only. Users are responsible for ensuring they comply with applicable laws and regulations when using this tool.

## Longrun Iteration Workflow

For the agent-driven longrun process that runs the downloader, inspects failure diagnostics, updates code or configuration, and keeps the best final version, see:

- `docs/longrun_benchmark.md`

## Testing

The project includes comprehensive tests for multi-source functionality:

### Running Tests

```bash
# Run the default offline/unit test suite
uv run pytest -q

# Run opt-in network integration tests
SCIHUB_CLI_RUN_NETWORK_TESTS=1 uv run pytest -q -m integration

# Run the installed-package E2E suite after building/installing the wheel
SCIHUB_CLI_RUN_INTEGRATION=1 uv run pytest -q -m e2e
```

### Offline performance measurements

On Linux or macOS, run the following from the source checkout.

```bash
uv run --locked python scripts/benchmark_performance.py --count 100000 --repeats 3
```

Add `--baseline /path/to/older/checkout` to compare both revisions with the same interpreter.
The script measures startup, writing a synthetic failure report and processing repeated, mixed and unique DOI lists.
It substitutes a local result for each download, so batch timing excludes network traffic.
Each measurement uses a fresh process. The table reports median times and median peak resident memory (MiB).

### Test Coverage

The test suite covers:

- ✅ **Multi-Source Download**: Tests OA-first routing with Sci-Hub fallback for pre-2021 papers
- ✅ **PDF Validation**: Verifies downloaded files have valid PDF headers
- ✅ **Mirror Validation**: Ensures HTTP 200 home pages are not mistaken for article/PDF availability
- ✅ **Configuration Safety**: Checks private permissions for credentials and logs
- ✅ **Metadata Extraction**: Tests provider metadata parsing (network tests are opt-in)
- ✅ **Filename Generation**: Tests filename sanitization and edge cases

Network/provider availability is intentionally not represented as a fixed
number in this README. Run the opt-in integration commands above against the
environment where the CLI will be used and inspect the generated failure
report for the current result.

## License

This project is licensed under the MIT License - see the LICENSE file for details. 
