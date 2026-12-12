import pytest

from scihub_cli.core.doi_processor import DOIProcessor
from scihub_cli.core.parser import ContentParser
from scihub_cli.sources.scihub_source import SciHubSource


class _StubMirrorManager:
    def __init__(self, mirrors):
        self.mirrors = mirrors
        self.failed = []

    def get_working_mirror(self):
        return self.mirrors[0]

    def mark_failed(self, mirror):
        self.failed.append(mirror)

    def invalidate_cache(self):
        return None


class _StubDownloader:
    def __init__(self, url_to_response, *, fast_fail=False):
        self.url_to_response = url_to_response
        self.fast_fail = fast_fail
        self.calls = []
        self.call_kwargs = []

    def get_page_content(self, url, **kwargs):
        self.calls.append(url)
        self.call_kwargs.append(kwargs)
        return self.url_to_response.get(url, (None, None))


def test_scihub_source_switches_mirrors_on_failure():
    mirrors = ["https://m1.test", "https://m2.test"]
    doi = "10.1234/abcd"
    formatted = DOIProcessor.format_doi_for_url(doi)

    html = """
    <html><body>
      <iframe id="pdf" src="/downloads/10.1234/abcd.pdf"></iframe>
    </body></html>
    """
    responses = {
        f"{mirrors[0]}/{formatted}": ("Forbidden", 403),
        f"{mirrors[0]}/{doi}": ("Forbidden", 403),
        f"{mirrors[1]}/{formatted}": (html, 200),
    }

    mirror_manager = _StubMirrorManager(mirrors)
    downloader = _StubDownloader(responses)

    source = SciHubSource(
        mirror_manager=mirror_manager,
        parser=ContentParser(),
        doi_processor=DOIProcessor(),
        downloader=downloader,
    )

    url = source.get_pdf_url(doi)
    assert url == "https://m2.test/downloads/10.1234/abcd.pdf?download=true"
    assert mirror_manager.failed == [mirrors[0]]


def test_scihub_source_fast_fail_limits_mirror_attempts_and_skips_fallback():
    mirrors = ["https://m1.test", "https://m2.test", "https://m3.test"]
    doi = "10.1234/abcd"
    formatted = DOIProcessor.format_doi_for_url(doi)

    no_pdf_html = "<html><body>no pdf here</body></html>"
    success_html = """
    <html><body>
      <iframe id="pdf" src="/downloads/10.1234/abcd.pdf"></iframe>
    </body></html>
    """
    responses = {
        f"{mirrors[0]}/{formatted}": (no_pdf_html, 200),
        f"{mirrors[0]}/{doi}": (no_pdf_html, 200),
        f"{mirrors[1]}/{formatted}": (no_pdf_html, 200),
        f"{mirrors[1]}/{doi}": (no_pdf_html, 200),
        f"{mirrors[2]}/{formatted}": (success_html, 200),
    }

    mirror_manager = _StubMirrorManager(mirrors)
    downloader = _StubDownloader(responses, fast_fail=True)

    source = SciHubSource(
        mirror_manager=mirror_manager,
        parser=ContentParser(),
        doi_processor=DOIProcessor(),
        downloader=downloader,
    )

    url = source.get_pdf_url(doi)
    assert url is None
    assert downloader.calls == [
        f"{mirrors[0]}/{formatted}",
        f"{mirrors[1]}/{formatted}",
    ]


def test_scihub_source_fast_fail_skips_status_fallback_to_raw_doi(monkeypatch):
    monkeypatch.setenv("SCIHUB_DOI_URL_STYLE", "at")
    # The "@" URL style is what exercises the raw-DOI status fallback below.
    mirrors = ["https://m1.test"]
    doi = "10.1234/abcd"
    formatted = DOIProcessor.format_doi_for_url(doi)

    success_html = """
    <html><body>
      <iframe id="pdf" src="/downloads/10.1234/abcd.pdf"></iframe>
    </body></html>
    """
    responses = {
        f"{mirrors[0]}/{formatted}": ("Forbidden", 403),
        f"{mirrors[0]}/{doi}": (success_html, 200),
    }

    mirror_manager = _StubMirrorManager(mirrors)
    downloader = _StubDownloader(responses, fast_fail=True)
    source = SciHubSource(
        mirror_manager=mirror_manager,
        parser=ContentParser(),
        doi_processor=DOIProcessor(),
        downloader=downloader,
    )

    url = source.get_pdf_url(doi)
    assert url is None
    assert downloader.calls == [f"{mirrors[0]}/{formatted}"]


def test_scihub_source_fast_fail_uses_page_timeout_override():
    mirrors = ["https://m1.test"]
    doi = "10.1234/abcd"
    formatted = DOIProcessor.format_doi_for_url(doi)
    responses = {f"{mirrors[0]}/{formatted}": ("<html>no pdf</html>", 200)}

    mirror_manager = _StubMirrorManager(mirrors)
    downloader = _StubDownloader(responses, fast_fail=True)
    source = SciHubSource(
        mirror_manager=mirror_manager,
        parser=ContentParser(),
        doi_processor=DOIProcessor(),
        downloader=downloader,
    )

    _ = source.get_pdf_url(doi)
    assert downloader.calls == [f"{mirrors[0]}/{formatted}"]
    assert downloader.call_kwargs
    timeout = downloader.call_kwargs[0].get("timeout_seconds")
    assert isinstance(timeout, float)
    assert 1.0 <= timeout <= source._FAST_FAIL_PAGE_TIMEOUT_SECONDS


def test_scihub_source_fast_fail_rescue_doi_allows_status_fallback_and_bypass(monkeypatch):
    monkeypatch.setenv("SCIHUB_DOI_URL_STYLE", "at")
    # The "@" URL style is what exercises the raw-DOI status fallback below.
    mirrors = ["https://m1.test"]
    doi = "10.1016/j.applthermaleng.2021.116919"
    formatted = DOIProcessor.format_doi_for_url(doi)
    success_html = """
    <html><body>
      <iframe id="pdf" src="/downloads/10.1016/j.applthermaleng.2021.116919.pdf"></iframe>
    </body></html>
    """
    responses = {
        f"{mirrors[0]}/{formatted}": ("Forbidden", 403),
        f"{mirrors[0]}/{doi}": (success_html, 200),
    }

    mirror_manager = _StubMirrorManager(mirrors)
    downloader = _StubDownloader(responses, fast_fail=True)
    source = SciHubSource(
        mirror_manager=mirror_manager,
        parser=ContentParser(),
        doi_processor=DOIProcessor(),
        downloader=downloader,
    )

    url = source.get_pdf_url(doi)
    assert url == "https://m1.test/downloads/10.1016/j.applthermaleng.2021.116919.pdf?download=true"
    assert downloader.calls == [f"{mirrors[0]}/{formatted}", f"{mirrors[0]}/{doi}"]
    assert downloader.call_kwargs[0].get("force_challenge_bypass") is True
    assert downloader.call_kwargs[1].get("force_challenge_bypass") is True
    timeout = downloader.call_kwargs[0].get("timeout_seconds")
    assert isinstance(timeout, float)
    assert 1.0 <= timeout <= source._FAST_FAIL_RESCUE_PAGE_TIMEOUT_SECONDS


def test_scihub_source_fast_fail_rescue_doi_can_use_third_mirror():
    mirrors = ["https://m1.test", "https://m2.test", "https://m3.test"]
    doi = "10.1080/09593969.2015.1017773"
    formatted = DOIProcessor.format_doi_for_url(doi)
    success_html = """
    <html><body>
      <iframe id="pdf" src="/downloads/10.1080/09593969.2015.1017773.pdf"></iframe>
    </body></html>
    """
    responses = {
        f"{mirrors[0]}/{formatted}": ("<html>no pdf</html>", 200),
        f"{mirrors[1]}/{formatted}": ("<html>still no pdf</html>", 200),
        f"{mirrors[2]}/{formatted}": (success_html, 200),
    }

    mirror_manager = _StubMirrorManager(mirrors)
    downloader = _StubDownloader(responses, fast_fail=True)
    source = SciHubSource(
        mirror_manager=mirror_manager,
        parser=ContentParser(),
        doi_processor=DOIProcessor(),
        downloader=downloader,
    )

    url = source.get_pdf_url(doi)
    assert url == "https://m3.test/downloads/10.1080/09593969.2015.1017773.pdf?download=true"
    assert downloader.calls == [
        f"{mirrors[0]}/{formatted}",
        f"{mirrors[1]}/{formatted}",
        f"{mirrors[2]}/{formatted}",
    ]


def test_scihub_source_fast_fail_rescue_doi_can_fallback_after_no_result_200(monkeypatch):
    monkeypatch.setenv("SCIHUB_DOI_URL_STYLE", "at")
    # The "@" URL style is what exercises the raw-DOI status fallback below.
    mirrors = ["https://m1.test"]
    doi = "10.1080/09593969.2015.1017773"
    formatted = DOIProcessor.format_doi_for_url(doi)
    success_html = """
    <html><body>
      <iframe id="pdf" src="/downloads/10.1080/09593969.2015.1017773.pdf"></iframe>
    </body></html>
    """
    responses = {
        f"{mirrors[0]}/{formatted}": ("<html>no pdf here</html>", 200),
        f"{mirrors[0]}/{doi}": (success_html, 200),
    }

    mirror_manager = _StubMirrorManager(mirrors)
    downloader = _StubDownloader(responses, fast_fail=True)
    source = SciHubSource(
        mirror_manager=mirror_manager,
        parser=ContentParser(),
        doi_processor=DOIProcessor(),
        downloader=downloader,
    )

    url = source.get_pdf_url(doi)
    assert url == "https://m1.test/downloads/10.1080/09593969.2015.1017773.pdf?download=true"
    assert downloader.calls == [f"{mirrors[0]}/{formatted}", f"{mirrors[0]}/{doi}"]


def test_scihub_source_fast_fail_rescue_reorders_tail_mirrors_by_hint(monkeypatch):
    monkeypatch.setenv("SCIHUB_DOI_URL_STYLE", "at")
    mirrors = [
        "https://sci-hub.ren",
        "https://sci-hub.vg",
        "https://sci-hub.mk",
        "https://sci-hub.ee",
    ]
    doi = "10.1080/09593969.2015.1017773"
    formatted = DOIProcessor.format_doi_for_url(doi)
    success_html = """
    <html><body>
      <iframe id="pdf" src="/downloads/10.1080/09593969.2015.1017773.pdf"></iframe>
    </body></html>
    """
    responses = {
        f"{mirrors[0]}/{formatted}": ("<html>no pdf</html>", 200),
        f"{mirrors[0]}/{doi}": ("<html>still no pdf</html>", 200),
        f"{mirrors[1]}/{formatted}": ("<html>no pdf</html>", 200),
        f"{mirrors[1]}/{doi}": ("<html>still no pdf</html>", 200),
        f"{mirrors[2]}/{formatted}": (success_html, 200),
    }

    mirror_manager = _StubMirrorManager(mirrors)
    downloader = _StubDownloader(responses, fast_fail=True)
    source = SciHubSource(
        mirror_manager=mirror_manager,
        parser=ContentParser(),
        doi_processor=DOIProcessor(),
        downloader=downloader,
    )

    url = source.get_pdf_url(doi)
    assert url == "https://sci-hub.mk/downloads/10.1080/09593969.2015.1017773.pdf?download=true"
    assert downloader.calls == [
        f"{mirrors[0]}/{formatted}",
        f"{mirrors[0]}/{doi}",
        f"{mirrors[1]}/{formatted}",
        f"{mirrors[1]}/{doi}",
        f"{mirrors[2]}/{formatted}",
    ]


@pytest.mark.parametrize("fast_fail", [False, True])
@pytest.mark.parametrize("response", [(None, 504), ("<html>no pdf here</html>", 200)])
def test_slash_doi_failure_requests_each_mirror_once(monkeypatch, fast_fail, response):
    monkeypatch.delenv("SCIHUB_DOI_URL_STYLE", raising=False)
    mirrors = ["https://m1.test", "https://m2.test"]
    doi = "10.1016/j.applthermaleng.2021.116919"
    success_html = '<iframe id="pdf" src="/downloads/paper.pdf"></iframe>'
    downloader = _StubDownloader(
        {f"{mirrors[0]}/{doi}": response, f"{mirrors[1]}/{doi}": (success_html, 200)},
        fast_fail=fast_fail,
    )
    source = SciHubSource(_StubMirrorManager(mirrors), ContentParser(), DOIProcessor(), downloader)

    assert source.get_pdf_url(doi) == "https://m2.test/downloads/paper.pdf?download=true"
    assert downloader.calls == [f"{mirror}/{doi}" for mirror in mirrors]


def test_scihub_source_tracks_per_url_referer_including_fallback(monkeypatch):
    monkeypatch.setenv("SCIHUB_DOI_URL_STYLE", "at")
    mirrors = ["https://sci-hub.mk"]
    doi1 = "10.1016/0731-7085(85)80047-9"
    doi2 = "10.1002/jps.2600740102"
    formatted1 = DOIProcessor.format_doi_for_url(doi1)
    formatted2 = DOIProcessor.format_doi_for_url(doi2)

    html1 = """
    <html><body>
      <button onclick="location.href='https://sci.bban.top/pdf/10.1016/0731-7085%252885%252980047-9.pdf?download=true'"></button>
    </body></html>
    """
    html2 = """
    <html><body>
      <button onclick="location.href='https://sci.bban.top/pdf/10.1002/jps.2600740102.pdf?download=true'"></button>
    </body></html>
    """
    responses = {
        f"{mirrors[0]}/{formatted1}": ("Not Found", 404),
        f"{mirrors[0]}/{doi1}": (html1, 200),
        f"{mirrors[0]}/{formatted2}": (html2, 200),
    }

    source = SciHubSource(
        _StubMirrorManager(mirrors),
        ContentParser(),
        DOIProcessor(),
        _StubDownloader(responses),
    )

    pdf1 = source.get_pdf_url(doi1)
    pdf2 = source.get_pdf_url(doi2)

    assert pdf1 == "https://sci.bban.top/pdf/10.1016/0731-7085%252885%252980047-9.pdf?download=true"
    assert pdf2 == "https://sci.bban.top/pdf/10.1002/jps.2600740102.pdf?download=true"
    assert source.get_referer_for_url(pdf1) == f"{mirrors[0]}/{doi1}"
    assert source.get_referer_for_url(pdf2) == f"{mirrors[0]}/{formatted2}"
    assert source.last_referer == f"{mirrors[0]}/{formatted2}"


def test_scihub_turnstile_interstitial_is_blocked_and_switches_mirror():
    mirrors = ["https://sci-hub.ren", "https://sci-hub.mk"]
    doi = "10.1016/0731-7085(85)80047-9"
    turnstile_html = f"""
    <html><head><title>Verification - Sci-Hub</title></head><body>
      <div class="cf-turnstile" data-callback="onVerified"></div>
      <script>
        fetch('/api/verify-turnstile', {{method: 'POST'}});
        window.location.href='/{doi}';
      </script>
    </body></html>
    """
    pdf_html = '<iframe id="pdf" src="https://sci.bban.top/pdf/paper.pdf"></iframe>'
    mirror_manager = _StubMirrorManager(mirrors)
    source = SciHubSource(
        mirror_manager,
        ContentParser(),
        DOIProcessor(),
        _StubDownloader(
            {
                f"{mirrors[0]}/{doi}": (turnstile_html, 200),
                f"{mirrors[1]}/{doi}": (pdf_html, 200),
            }
        ),
    )

    assert source.get_pdf_url(doi) == "https://sci.bban.top/pdf/paper.pdf?download=true"
    assert mirror_manager.failed == [mirrors[0]]
    assert source.get_referer_for_url("https://sci.bban.top/pdf/paper.pdf?download=true") == (
        f"{mirrors[1]}/{doi}"
    )


def test_scihub_source_rejects_self_redirect_even_for_custom_parser():
    class _SelfRedirectParser:
        def _looks_like_scihub_block_page(self, html):
            return False

        def extract_download_url(self, html, mirror):
            return f"{mirror}/10.1016/0731-7085(85)80047-9?download=true"

    mirrors = ["https://sci-hub.ren"]
    doi = "10.1016/0731-7085(85)80047-9"
    source = SciHubSource(
        _StubMirrorManager(mirrors),
        _SelfRedirectParser(),
        DOIProcessor(),
        _StubDownloader({f"{mirrors[0]}/{doi}": ("<html>redirect</html>", 200)}),
    )

    assert source.get_pdf_url(doi) is None


def test_basic_session_sets_scihub_cookie_and_preserves_explicit_referer():
    from scihub_cli.network.session import BasicSession

    captured: list[tuple[str, dict]] = []

    class _FakeRequestsSession:
        def __init__(self):
            self.headers = {}

        def get(self, url, **kwargs):
            captured.append((url, kwargs))
            return object()

    session = BasicSession()
    fake = _FakeRequestsSession()
    session._local.session = fake

    explicit_headers = {"Referer": "https://sci-hub.mk/10.1016/0731-7085(85)80047-9"}
    session.get("https://sci.bban.top/pdf/paper.pdf", headers=explicit_headers)
    session.get("https://sci-hub.ren/10.1016/0731-7085(85)80047-9")

    assert captured[0][1]["headers"]["Referer"] == "https://sci-hub.mk/10.1016/0731-7085(85)80047-9"
    assert "Cookie" not in captured[0][1]["headers"]
    assert explicit_headers == {"Referer": "https://sci-hub.mk/10.1016/0731-7085(85)80047-9"}

    assert captured[1][1]["headers"]["Referer"] == "https://sci-hub.ren/"
    assert captured[1][1]["headers"]["Cookie"] == "scihub_verified=1"


def test_downloader_forwards_explicit_referer_to_session_and_bypasses(tmp_path):
    from scihub_cli.core.downloader import FileDownloader

    session_calls: list[dict] = []

    class _FakeResponse:
        status_code = 200
        headers = {"Content-Type": "application/pdf", "Content-Length": "10"}

        def iter_content(self, chunk_size=8192):
            yield b"%PDF-1.4\n%"

        def close(self):
            return None

    class _FakeSession:
        def get(self, url, **kwargs):
            session_calls.append({"url": url, "kwargs": kwargs})
            return _FakeResponse()

    downloader = FileDownloader(session=_FakeSession(), timeout=10)
    out1 = tmp_path / "with_ref.pdf"
    ok, err = downloader.download_file(
        "https://sci.bban.top/pdf/paper.pdf",
        str(out1),
        referer="https://sci-hub.mk/10.1016/0731-7085(85)80047-9",
    )
    assert ok is True
    assert err is None
    assert session_calls[0]["kwargs"]["headers"] == {
        "Referer": "https://sci-hub.mk/10.1016/0731-7085(85)80047-9"
    }

    out2 = tmp_path / "without_ref.pdf"
    ok, err = downloader.download_file("https://arxiv.org/pdf/2301.00001.pdf", str(out2))
    assert ok is True
    assert err is None
    assert "headers" not in session_calls[1]["kwargs"]


def test_client_passes_scihub_referer_and_invalidates_mirror_cache_for_bban(tmp_path):
    from scihub_cli.client import SciHubClient

    pdf_url = "https://sci.bban.top/pdf/10.1016/0731-7085%252885%252980047-9.pdf?download=true"
    article_referer = "https://sci-hub.mk/10.1016/0731-7085(85)80047-9"
    download_calls: list[dict] = []

    class _DummyMirrorManager:
        def __init__(self):
            self.invalidated = 0

        def invalidate_cache(self):
            self.invalidated += 1

    class _DummySciHubSource:
        name = "Sci-Hub"

        def __init__(self):
            self.mirror_manager = _DummyMirrorManager()

        def get_referer_for_url(self, url):
            return article_referer if url == pdf_url else None

    class _DummySourceManager:
        def __init__(self, scihub_source):
            self.sources = {"scihub": scihub_source}

        def get_pdf_url_with_metadata_and_trace(self, identifier, **kwargs):
            return pdf_url, {"title": "Test", "year": "1985"}, "Sci-Hub", []

    class _DummyDownloader:
        def __init__(self, should_succeed: bool):
            self.should_succeed = should_succeed
            self.fast_fail = False

        def download_file(self, url, output_path, progress_callback=None, **kwargs):
            download_calls.append({"url": url, "kwargs": kwargs})
            if self.should_succeed:
                with open(output_path, "wb") as f:
                    f.write(b"%PDF-1.4\n" + b"0" * 16384)
                return True, None
            return False, "Access denied (403)"

    scihub_src = _DummySciHubSource()
    client = SciHubClient(
        output_dir=str(tmp_path),
        source_manager=_DummySourceManager(scihub_src),
        downloader=_DummyDownloader(should_succeed=True),
    )
    res = client.download_paper("10.1016/0731-7085(85)80047-9")
    assert res.success is True
    assert download_calls[0]["kwargs"] == {"referer": article_referer}
    assert scihub_src.mirror_manager.invalidated == 0

    failing_client = SciHubClient(
        output_dir=str(tmp_path / "fail"),
        source_manager=_DummySourceManager(scihub_src),
        downloader=_DummyDownloader(should_succeed=False),
    )
    res_fail = failing_client.download_paper("10.1016/0731-7085(85)80047-9")
    assert res_fail.success is False
    assert scihub_src.mirror_manager.invalidated == 1
