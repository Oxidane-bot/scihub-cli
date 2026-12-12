from unittest.mock import MagicMock, patch

import pytest

from scihub_cli.sources.openalex_source import OpenAlexSource
from scihub_cli.sources.unpaywall_source import UnpaywallSource


def _response(payload):
    response = MagicMock(status_code=200)
    response.json.return_value = payload
    return response


def test_openalex_uses_distinct_oa_location_pdfs_when_fast_fail_skips_primary():
    source = OpenAlexSource(fast_fail=True)
    payload = {
        "results": [
            {
                "doi": "https://doi.org/10.1000/TARGET",
                "title": "Target",
                "publication_year": 2024,
                "open_access": {"is_oa": True, "oa_status": "green"},
                "best_oa_location": {"pdf_url": "https://www.sciencedirect.com/paper.pdf"},
                "locations": [
                    {"is_oa": True, "pdf_url": "https://sciencedirect.com/other.pdf"},
                    {"is_oa": True, "pdf_url": "https://onlinelibrary.wiley.com/blocked.pdf"},
                    {"is_oa": True, "pdf_url": "https://academic.oup.com/blocked.pdf"},
                    {"is_oa": True, "pdf_url": "https://repo.example/paper.pdf"},
                    {"is_oa": True, "pdf_url": "https://repo.example/duplicate.pdf"},
                    {"is_oa": True, "pdf_url": "https://repo-two.example/paper.pdf"},
                    {"is_oa": True, "pdf_url": ["malformed"]},
                    {
                        "is_oa": False,
                        "pdf_url": "https://closed.example/paper.pdf",
                        "landing_page_url": "https://www.frontiersin.org/articles/10.3389/fake.2021.12345/full",
                    },
                ],
            }
        ]
    }
    with patch.object(source.session, "get", return_value=_response(payload)):
        metadata = source.get_metadata("10.1000/target")
        url = source.get_pdf_url("10.1000/target")

    assert metadata is not None
    assert metadata["pdf_url"] == "https://repo.example/paper.pdf"
    assert metadata["alternate_pdf_urls"] == ["https://repo-two.example/paper.pdf"]
    assert url == "https://repo.example/paper.pdf"


def test_openalex_ignores_response_for_a_different_doi():
    source = OpenAlexSource()
    payload = {"results": [{"doi": "https://doi.org/10.1000/other"}]}
    with patch.object(source.session, "get", return_value=_response(payload)):
        assert source.get_metadata("10.1000/target") is None


def test_unpaywall_alternates_are_public_deduped_and_used_after_fast_fail_skip():
    source = UnpaywallSource("reader@example.org", fast_fail=True)
    payload = {
        "doi": "10.1000/TARGET",
        "is_oa": True,
        "best_oa_location": {"url_for_pdf": "https://www.sciencedirect.com/main.pdf"},
        "oa_locations": [
            {"url_for_pdf": "https://sciencedirect.com/other.pdf"},
            {"url_for_pdf": "https://onlinelibrary.wiley.com/blocked.pdf"},
            {"url_for_pdf": "https://academic.oup.com/blocked.pdf"},
            {"url_for_pdf": "https://repo.example/paper.pdf"},
            {"url_for_pdf": "https://repo.example/duplicate.pdf"},
            {"url_for_pdf": "https://repo-two.example/paper.pdf"},
            {"url_for_pdf": ["malformed"]},
            {"url_for_pdf": "https://closed.example/paper.pdf", "oa_status": "closed"},
            {"url_for_pdf": "https://not-oa.example/paper.pdf", "is_oa": False},
        ],
    }
    with patch.object(source.session, "get", return_value=_response(payload)):
        metadata = source.get_metadata("10.1000/target")
        url = source.get_pdf_url("10.1000/target")

    assert metadata is not None
    assert metadata["pdf_url"] == "https://repo.example/paper.pdf"
    assert metadata["alternate_pdf_urls"] == ["https://repo-two.example/paper.pdf"]
    assert url == "https://repo.example/paper.pdf"


def test_unpaywall_non_oa_response_has_no_alternates_and_rejects_wrong_doi():
    source = UnpaywallSource("reader@example.org")
    payload = {
        "doi": "10.1000/other",
        "is_oa": False,
        "oa_locations": [{"url_for_pdf": "https://repo.example/paper.pdf"}],
    }
    with patch.object(source.session, "get", return_value=_response(payload)):
        assert source.get_metadata("10.1000/target") is None


@pytest.mark.parametrize("best_location", [None, {}])
def test_unpaywall_promotes_oa_location_when_best_location_is_missing(best_location):
    source = UnpaywallSource("reader@example.org")
    payload = {
        "doi": "10.1000/target",
        "is_oa": True,
        "best_oa_location": best_location,
        "oa_locations": [
            {"url_for_pdf": "https://repository-one.example/paper.pdf"},
            {"url_for_pdf": "https://repository-two.example/paper.pdf"},
        ],
    }
    with patch.object(source.session, "get", return_value=_response(payload)):
        metadata = source.get_metadata("10.1000/target")

    assert metadata is not None
    assert metadata["pdf_url"] == "https://repository-one.example/paper.pdf"
    assert metadata["alternate_pdf_urls"] == ["https://repository-two.example/paper.pdf"]


def test_openalex_does_not_select_a_location_marked_closed():
    source = OpenAlexSource()
    payload = {
        "results": [
            {
                "doi": "10.1000/target",
                "open_access": {"is_oa": True},
                "best_oa_location": {},
                "locations": [
                    {
                        "is_oa": False,
                        "pdf_url": "https://closed.example/paper.pdf",
                        "landing_page_url": "https://www.frontiersin.org/articles/10.3389/fake.2021.12345/full",
                    }
                ],
            }
        ]
    }
    with patch.object(source.session, "get", return_value=_response(payload)):
        metadata = source.get_metadata("10.1000/target")
    assert metadata is not None
    assert metadata["pdf_url"] is None
    assert "alternate_pdf_urls" not in metadata


def test_unpaywall_accepts_an_explicit_pdf_on_a_repository_landing_host():
    source = UnpaywallSource("reader@example.org")
    url = "https://repository.example/pure/paper.pdf"
    data = {"is_oa": True, "best_oa_location": {"url_for_pdf": url}}
    with patch.object(source.session, "get", return_value=_response(data)):
        assert source.get_pdf_url("10.1234/example") == url
