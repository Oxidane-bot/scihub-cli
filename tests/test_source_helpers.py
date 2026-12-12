from __future__ import annotations

from scihub_cli.sources.source_helpers import fetch_cached_metadata
from scihub_cli.utils.retry import APIRetryConfig, PermanentError, RetryableError


def _single_attempt_config():
    config = APIRetryConfig()
    config.max_attempts = 1
    return config


def test_fetch_cached_metadata_does_not_cache_transient_failure():
    cache = {}

    def fail_transiently():
        raise RetryableError("temporary")

    assert (
        fetch_cached_metadata(
            cache,
            "10.1000/example",
            fail_transiently,
            _single_attempt_config(),
            "test API",
        )
        is None
    )
    assert "10.1000/example" not in cache


def test_fetch_cached_metadata_caches_permanent_failure():
    cache = {}

    def fail_permanently():
        raise PermanentError("missing")

    assert (
        fetch_cached_metadata(
            cache,
            "10.1000/example",
            fail_permanently,
            _single_attempt_config(),
            "test API",
        )
        is None
    )
    assert cache == {"10.1000/example": None}


def test_fetch_cached_metadata_returns_cached_value_while_api_is_skipped():
    cache = {"10.1000/example": {"title": "cached"}}

    def should_skip():
        raise AssertionError("cache hits must precede cooldown checks")

    def should_not_fetch():
        raise AssertionError("cache hit should not fetch")

    assert fetch_cached_metadata(
        cache,
        "10.1000/example",
        should_not_fetch,
        _single_attempt_config(),
        "test API",
        skip_fetch=should_skip,
    ) == {"title": "cached"}
