"""Europe PMC source restricted to records marked open access."""

from .europe_pmc_source import EuropePMCSource


class EuropePMCOASource(EuropePMCSource):
    """Europe PMC lookup with the API's Open Access query filter."""

    _source_name = "Europe PMC OA"
    _query_open_access = True
