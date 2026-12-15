#!/usr/bin/env python3
"""Tests for StormsCollector.source_url() -- storms' two ATCF mirror URLs live in
data_collector.datasources under two keys (jtwc/nhc), same as every other collector's
own URL, rather than in storms' own config section -- it overrides
CollectorBase.source_url()'s single-datasource_key lookup to try both, JTWC first.
"""
from unittest.mock import MagicMock

from terrascope.collectors.storms import StormsCollector


def make_collector(jtwc_url=None, nhc_url=None):
    c = StormsCollector.__new__(StormsCollector)
    c.config = MagicMock()
    datasources = {}
    if jtwc_url is not None:
        datasources["jtwc"] = jtwc_url
    if nhc_url is not None:
        datasources["nhc"] = nhc_url
    c.config.get_setting.return_value = datasources
    return c


def test_source_url_prefers_jtwc():
    c = make_collector(jtwc_url="https://jtwc.example", nhc_url="https://nhc.example")

    assert c.source_url() == "https://jtwc.example"


def test_source_url_falls_back_to_nhc_when_jtwc_unset():
    c = make_collector(nhc_url="https://nhc.example")

    assert c.source_url() == "https://nhc.example"


def test_source_url_none_when_neither_configured():
    c = make_collector()

    assert c.source_url() is None


def test_jtwc_year_urls_cover_prior_year_in_january_and_next_year_from_july():
    from datetime import datetime, timezone

    c = make_collector(jtwc_url="https://jtwc.example/bdecks/")

    assert c._jtwc_year_urls(datetime(2026, 12, 15, tzinfo=timezone.utc)) == [
        "https://jtwc.example/bdecks/2026/",
        "https://jtwc.example/bdecks/2027/",
    ]
    assert c._jtwc_year_urls(datetime(2026, 4, 1, tzinfo=timezone.utc)) == [
        "https://jtwc.example/bdecks/2026/"
    ]
    assert c._jtwc_year_urls(datetime(2027, 1, 2, tzinfo=timezone.utc)) == [
        "https://jtwc.example/bdecks/2027/",
        "https://jtwc.example/bdecks/2026/",
    ]


def test_jtwc_year_urls_empty_when_unconfigured():
    from datetime import datetime, timezone

    assert make_collector()._jtwc_year_urls(datetime.now(timezone.utc)) == []
