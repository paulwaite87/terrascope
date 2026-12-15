#!/usr/bin/env python3
"""A storms pass must FAIL (so the Data Status dot isn't green forever) when a required
ATCF source can't be listed, yet still work through the sources that did respond, and
must stay a success for a healthy-but-empty listing ("no active storms")."""
from unittest.mock import MagicMock, patch

import pytest

from terrascope.collectors.storms import StormsCollector

JTWC = "https://jtwc.example/bdecks/"
NHC = "https://nhc.example/atcf/fst"
NHC_BTK = "https://nhc.example/atcf/btk"


def make_collector():
    c = StormsCollector.__new__(StormsCollector)
    c.config = MagicMock()
    c.config.get_setting.return_value = {"jtwc": JTWC, "nhc": NHC}
    c.settings = {"expiry_days": 4}
    c.storm_adapter = MagicMock()
    return c


def listings(mapping):
    return lambda url: mapping.get(url)


def run(c, mapping):
    with patch.object(StormsCollector, "_get_file_list", side_effect=listings(mapping)), \
         patch.object(StormsCollector, "_parse_b_deck", return_value=[]):
        c.collect()


def current_jtwc_url(c):
    from datetime import datetime, timezone

    return c._jtwc_year_urls(datetime.now(timezone.utc))[0]


def test_empty_but_reachable_sources_are_a_success():
    c = make_collector()

    run(c, {current_jtwc_url(c): [], NHC_BTK: []})  # no exception


def test_unreachable_jtwc_folder_fails_the_pass():
    c = make_collector()

    with pytest.raises(RuntimeError, match="unreachable"):
        run(c, {NHC_BTK: []})  # JTWC listing -> None


def test_unreachable_nhc_fails_the_pass():
    c = make_collector()

    with pytest.raises(RuntimeError, match=NHC_BTK):
        run(c, {current_jtwc_url(c): []})


def test_working_sources_are_still_processed_before_failing():
    c = make_collector()
    url = current_jtwc_url(c)
    track = [{"SID": "SH072027", "NAME": "YANI", "LAT": -11.0, "LON": -165.0, "TYPE": "CURRENT", "TIME": None}]
    mapping = {url: ["bsh072027.dat"]}  # NHC unreachable
    with patch.object(StormsCollector, "_get_file_list", side_effect=listings(mapping)), \
         patch.object(StormsCollector, "_parse_b_deck", return_value=track), \
         patch.object(StormsCollector, "gdacs_forecast_for", return_value=([], [])), \
         patch.object(StormsCollector, "_gdacs_events", return_value=[]):
        with pytest.raises(RuntimeError):
            c.collect()

    assert c.storm_adapter.update_storm.call_args.kwargs["sid"] == "SH072027"


def test_missing_optional_extra_year_folder_is_not_a_failure():
    from datetime import datetime, timezone

    c = make_collector()
    urls = c._jtwc_year_urls(datetime(2026, 12, 15, tzinfo=timezone.utc))
    assert len(urls) == 2  # current year + next (southern season)

    with patch.object(StormsCollector, "_jtwc_year_urls", return_value=urls):
        run(c, {urls[0]: [], NHC_BTK: []})  # urls[1] missing -> None, but optional
