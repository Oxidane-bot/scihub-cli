from unittest.mock import Mock, patch

import pytest
import requests

from scihub_cli.sources.pmc_open_data_source import PMCOpenDataSource
from scihub_cli.utils.host_throttle import HostThrottle


@pytest.fixture
def source(monkeypatch):
    monkeypatch.setattr(HostThrottle, "wait_for_slot", Mock())
    provider = PMCOpenDataSource()
    provider.session = Mock()
    return provider


def _response(data):
    response = Mock(status_code=200)
    response.json.return_value = data
    return response


def _mapping(**updates):
    record = {
        "pmcid": "PMC123",
        "doi": "10.1234/example",
        "versions": [
            {"pmcid": "PMC123.1", "current": False},
            {"pmcid": "PMC123.2", "current": True},
            {"pmcid": "PMC123.3", "current": False},
        ],
    }
    return _response({"records": [{**record, **updates}]})


def _manifest(**updates):
    data = {
        "pmcid": "PMC123",
        "version": 2,
        "doi": "10.1234/example",
        "title": "A paper",
        "citation": "Journal. 2024 Dec 5;10:42.",
        "is_pmc_openaccess": True,
        "pdf_url": "s3://pmc-oa-opendata/PMC123.2/PMC123.2.pdf?md5=abc",
    }
    return _response({**data, **updates})


@pytest.mark.parametrize(
    ("identifier", "lookup"),
    [
        ("PMC123", "PMC123"),
        ("https://europepmc.org/articles/PMC123?pdf=render", "PMC123"),
        ("10.1234/EXAMPLE", "10.1234/EXAMPLE"),
    ],
)
def test_matches_current_version_and_reuses_metadata(source, identifier, lookup):
    source.session.get.side_effect = [_mapping(), _manifest()]
    expected = "https://pmc-oa-opendata.s3.amazonaws.com/PMC123.2/PMC123.2.pdf"
    assert source.can_handle(identifier)
    assert source.get_pdf_url(identifier) == expected
    assert source.get_metadata(identifier)["title"] == "A paper"
    assert source.get_metadata(identifier)["year"] == 2024
    assert source.get_pdf_url(identifier) == expected
    first, second = source.session.get.call_args_list
    assert first.kwargs["params"]["ids"] == lookup
    assert first.kwargs["params"]["versions"] == "yes"
    assert second.args[0] == expected.removesuffix(".pdf") + ".json"


@pytest.mark.parametrize(
    "updates",
    [
        {"doi": "10.9999/wrong"},
        {"versions": [{"pmcid": "PMC123.1", "current": False}]},
        {"versions": [{"pmcid": "PMC999.2", "current": True}]},
        {"versions": None},
    ],
)
def test_missing_or_mismatched_current_record_skips_manifest(source, updates):
    source.session.get.return_value = _mapping(**updates)
    assert source.get_pdf_url("10.1234/example") is None
    assert source.session.get.call_count == 1


@pytest.mark.parametrize(
    "updates",
    [
        {"pmcid": "PMC999"},
        {"version": 1},
        {"doi": "10.9999/different"},
        {"is_pmc_openaccess": False},
        {"pdf_url": None},
        {"pdf_url": "s3://pmc-oa-opendata/PMC123.2/supplement.pdf"},
        {"pdf_url": "s3://other/PMC123.2/PMC123.2.pdf"},
    ],
)
def test_requires_matching_open_main_article_pdf(source, updates):
    source.session.get.side_effect = [_mapping(), _manifest(**updates)]
    assert source.get_pdf_url("10.1234/example") is None
    assert source.get_metadata("10.1234/example") is None


def test_pmc_without_doi_can_still_resolve(source):
    source.session.get.side_effect = [_mapping(doi=None), _manifest(doi=None)]
    assert source.get_pdf_url("PMC123").endswith("/PMC123.2.pdf")


def test_untrusted_query_and_mismatched_pmcid_do_not_resolve(source):
    identifier = "https://example.org/paper.pdf?pmcid=PMC123"
    assert not source.can_handle(identifier)
    assert source.get_pdf_url(identifier) is None
    source.session.get.assert_not_called()
    source.session.get.return_value = _mapping()
    assert source.get_pdf_url("PMC456") is None
    assert source.session.get.call_count == 1


def test_rate_limit_defers_host_and_transient_failures_are_not_cached(source):
    source.session.get.side_effect = [
        Mock(status_code=429, headers={"Retry-After": "12"}),
        requests.Timeout(),
        _mapping(),
        _manifest(),
    ]
    with patch.object(HostThrottle, "defer") as defer:
        assert source.get_pdf_url("PMC123") is None
        defer.assert_called_once_with(source._CONVERTER, 12.0)
    assert source.get_pdf_url("PMC123") is None
    assert source.get_pdf_url("PMC123").endswith("/PMC123.2.pdf")
