from unittest.mock import MagicMock

from scihub_cli.sources.base_oai_source import BASESource


def test_base_oai_extracts_http_pdf_url_from_record():
    response = MagicMock(status_code=200)
    response.text = """<OAI-PMH xmlns="urn:oai"><ListRecords><record><metadata>
      <identifier>ftp://repo.example/paper.pdf</identifier>
      <identifier>https://repo.example/paper.pdf</identifier>
    </metadata></record></ListRecords></OAI-PMH>"""
    source = BASESource(timeout=5)
    source.session.get = MagicMock(return_value=response)

    assert source.get_pdf_url("10.1000/example") == "https://repo.example/paper.pdf"
    source.session.get.assert_called_once()


def test_base_oai_restricted_status_sets_cooldown_and_caches_miss():
    response = MagicMock(status_code=403)
    source = BASESource(timeout=5)
    source.session.get = MagicMock(return_value=response)

    assert source.get_metadata("10.1000/blocked") is None
    assert source._is_restricted()
    source.session.get.reset_mock()
    assert source.get_metadata("10.1000/other") is None
    source.session.get.assert_not_called()
