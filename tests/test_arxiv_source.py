from scihub_cli.sources.arxiv_source import ArxivSource


def test_arxiv_can_handle_urls():
    source = ArxivSource(timeout=5)

    assert source.can_handle("https://arxiv.org/abs/1202.2745")
    assert source.can_handle("https://arxiv.org/abs/1202.2745v2")
    assert source.can_handle("https://arxiv.org/pdf/1202.2745.pdf")
    assert source.can_handle("https://arxiv.org/html/1202.2745")
    assert source.can_handle("https://arxiv.org/html/1202.2745v2")


def test_arxiv_resolves_legacy_and_assigned_doi_without_head():
    source = ArxivSource(timeout=5)
    source.session = None  # No network needed to construct the canonical URL.
    for identifier in (
        "hep-th/9901001",
        "arXiv:hep-th/9901001",
        "https://arxiv.org/abs/hep-th/9901001",
        "10.48550/arXiv.hep-th/9901001",
        "https://doi.org/10.48550/arXiv.hep-th%2F9901001",
    ):
        assert source.can_handle(identifier)
        assert source.get_pdf_url(identifier) == "https://arxiv.org/pdf/hep-th/9901001"
    assert source.get_pdf_url("arXiv:1202.2745v2") == "https://arxiv.org/pdf/1202.2745v2"


def test_arxiv_does_not_claim_unrelated_urls_or_dois():
    source = ArxivSource()
    for value in (
        "https://arxiv.org.example/abs/1202.2745",
        "https://example.org/pdf/1202.2745",
        "10.1234/arXiv.1202.2745",
        "https://doi.org/10.1000/1202.2745",
        "10.48550/arXiv.1202.2745/other",
        "10.48550/arXiv.invalid",
    ):
        assert not source.can_handle(value)
        assert source.get_pdf_url(value) is None
