"""Regression fixtures for fast, conservative HTML parsing."""

from scihub_cli.core.parser import ContentParser
from scihub_cli.core.pdf_link_extractor import extract_ranked_pdf_candidates
from scihub_cli.metadata_utils import extract_metadata


def test_pdf_extraction_skips_page_self_reference_and_verification_redirect():
    html = """
    <html><head><link rel="canonical" href="/article?view=full"></head><body>
      <a href="/article?view=full">Download PDF</a>
      <a href="/verify?next=/article.pdf">Continue to PDF</a>
      <a href="/challenge?return=/paper.pdf">PDF</a>
      <a href="/challenges-in-energy.pdf">Download PDF</a>
      <a href="?format=pdf">Download PDF</a>
      <a href="/files/paper.pdf?token=a%2Fb&expires=1700000000">Download PDF</a>
    </body></html>
    """
    ranked = extract_ranked_pdf_candidates(html, "https://example.org/article?view=full")
    urls = [url for _, url in ranked]

    assert "https://example.org/article?view=full" not in urls
    assert "https://example.org/verify?next=/article.pdf" not in urls
    assert "https://example.org/challenge?return=/paper.pdf" not in urls
    assert "https://example.org/files/paper.pdf?token=a%2Fb&expires=1700000000" in urls
    assert "https://example.org/challenges-in-energy.pdf" in urls
    assert "https://example.org/article?format=pdf" in urls


def test_empty_html_attributes_do_not_break_parsing():
    assert (
        ContentParser().extract_download_url(
            "<button onclick></button><meta name>", "https://mirror.example"
        )
        is None
    )


def test_content_parser_skips_self_reference_and_challenge_before_valid_pdf():
    html = """
    <a href="/article?ref=1">Download PDF</a>
    <a href="/verify?next=/paper.pdf">Download PDF</a>
    <a href="?format=pdf">Download PDF</a>
    <a href="/downloads/paper.pdf?token=ok">Download PDF</a>
    """
    url = ContentParser().extract_download_url(
        html, "https://mirror.example", article_url="https://mirror.example/article?ref=1"
    )
    assert url == "https://mirror.example/article?format=pdf&download=true"


def test_content_parser_keeps_ampersands_and_pdf_query_parameters():
    html = '<a href="/downloads/paper.pdf?token=a&amp;expires=2">Download PDF</a>'
    url = ContentParser().extract_download_url(html, "https://mirror.example")
    assert url == "https://mirror.example/downloads/paper.pdf?token=a&expires=2&download=true"


def test_lexbor_metadata_preserves_entities_and_citation_structure():
    html = """<div id="citation">Smith (2022). <i>A &amp; B: a study of &#x3B1; and beta. Journal, 4.</i></div>"""
    metadata = extract_metadata(html)
    assert metadata == {"title": "A & B: a study of α and beta", "year": "2022"}


def test_content_parser_rejects_self_links_and_empty_href_before_legal_pdf():
    html = r"""
    <button onclick="location.href='/article/with%2Fslash.pdf?view=full'"></button>
    <button onclick="location.href='#section'"></button>
    <a href="">Download PDF</a>
    <a href="/challenges-in-energy.pdf">Download PDF</a>
    """
    url = ContentParser().extract_download_url(
        html,
        "https://mirror.example",
        article_url="https://mirror.example/article/with/slash.pdf?view=full",
    )
    assert url == "https://mirror.example/challenges-in-energy.pdf?download=true"


def test_pdf_extractor_filters_same_page_even_when_path_looks_downloadable():
    html = """
    <a href="/downloads/article.pdf?view=full">Download PDF</a>
    <a href="#download">Download PDF</a>
    <a href="?format=pdf">Download PDF</a>
    <a href="?pdf=render">Download PDF</a>
    <a href="?download=1">Download PDF</a>
    """
    urls = [
        url
        for _, url in extract_ranked_pdf_candidates(
            html, "https://repo.example/downloads/article.pdf?view=full"
        )
    ]
    assert "https://repo.example/downloads/article.pdf?view=full" not in urls
    assert "https://repo.example/downloads/article.pdf?format=pdf" in urls
    assert "https://repo.example/downloads/article.pdf?pdf=render" in urls
    assert "https://repo.example/downloads/article.pdf?download=1" in urls


def test_script_redirect_to_current_article_is_not_a_pdf():
    html = """<script>location.href='/10.1000%2Fabc#page'</script>"""
    assert (
        ContentParser().extract_download_url(
            html, "https://example.org", article_url="https://example.org/10.1000/abc"
        )
        is None
    )
