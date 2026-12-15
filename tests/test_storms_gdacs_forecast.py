#!/usr/bin/env python3
"""Tests for the GDACS-sourced forecast track + cone StormsCollector uses for JTWC-basin
storms (the UCAR RAL b-decks carry no JTWC official forecast)."""
import math
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from terrascope.collectors.base import CollectorBase
from terrascope.collectors.storms import (
    StormsCollector,
    gdacs_storm_name,
    parse_gdacs_forecast,
)

ADVISORY = "2026-12-14T18:00:00"


def circle(lon, lat, r=0.5, n=12):
    ring = [[lon + r * math.cos(2 * math.pi * i / n), lat + r * math.sin(2 * math.pi * i / n)] for i in range(n)]
    return {"type": "Polygon", "coordinates": [[*ring, ring[0]]]}


def point_feature(index, key, lon, lat):
    return {
        "properties": {"Class": f"Point_Polygon_Point_{index}", "key": key, "polygondate": ADVISORY},
        "geometry": circle(lon, lat),
    }


CONE = [[-167.0, -13.0], [-164.0, -13.0], [-165.0, -10.0], [-167.0, -13.0]]


def geometry(extra=()):
    return {
        "features": [
            {"properties": {"Class": "Point_Centroid", "polygondate": ADVISORY}, "geometry": {"type": "Point", "coordinates": [-165, -11]}},
            point_feature(0, "12141800", -165.4, -10.5),  # the advisory itself: tau 0
            point_feature(1, "12150600", -165.7, -11.4),
            point_feature(2, "12151800", -165.7, -11.8),
            {"properties": {"Class": "Poly_Cones", "polygondate": ADVISORY}, "geometry": {"type": "Polygon", "coordinates": [CONE]}},
            *extra,
        ]
    }


def test_gdacs_storm_name_strips_prefix_and_year_suffix():
    assert gdacs_storm_name("Tropical Cyclone YANI-26") == "YANI"
    assert gdacs_storm_name("Tropical Cyclone SEVEN-26") == "SEVEN"
    assert gdacs_storm_name("Tropical Cyclone IN-FA-26") == "IN-FA"
    assert gdacs_storm_name("Drought in Belize") is None
    assert gdacs_storm_name(None) is None


def test_parse_forecast_uses_circle_centres_and_advisory_relative_tau():
    pts, cone = parse_gdacs_forecast(geometry(), "SH072027")

    assert [p["TAU"] for p in pts] == [12, 24]  # the tau-0 advisory point is dropped
    assert pts[0]["TIME"] == datetime(2026, 12, 15, 6, tzinfo=timezone.utc)
    assert round(pts[0]["LON"], 3) == -165.7 and round(pts[0]["LAT"], 3) == -11.4
    assert all(p["TYPE"] == "FORECAST" and p["SID"] == "SH072027" for p in pts)
    assert pts[0]["WIND_KT"] is None
    assert cone == [tuple(c) for c in CONE]


def test_parse_forecast_rolls_the_year_over_in_january():
    geo = geometry()
    for f in geo["features"]:
        if f["properties"].get("polygondate"):
            f["properties"]["polygondate"] = "2026-12-30T18:00:00"
    geo["features"].append(point_feature(9, "01020600", -165.0, -12.0))

    pts, _ = parse_gdacs_forecast(geo, "SH012027")

    assert any(p["TIME"] == datetime(2027, 1, 2, 6, tzinfo=timezone.utc) for p in pts)


def test_parse_forecast_without_geometry_is_empty():
    assert parse_gdacs_forecast({"features": []}, "X") == ([], [])


def make_collector():
    c = StormsCollector.__new__(StormsCollector)
    c.config = MagicMock()
    return c


def storm(name="YANI", lat=-11.1, lon=-165.8, when=datetime(2026, 12, 15, 0, tzinfo=timezone.utc)):
    return {
        "sid": "SH072027",
        "name": name,
        "track": [{"LAT": lat, "LON": lon, "TIME": when, "TYPE": "CURRENT"}],
    }


def gdacs_event(name="Tropical Cyclone YANI-26", lon=-165.7, lat=-11.0):
    return {
        "properties": {"name": name, "url": {"geometry": "http://gdacs.example/geom"}},
        "geometry": {"coordinates": [lon, lat]},
    }


def test_forecast_matches_by_name_and_returns_only_points_after_the_latest_observation():
    c = make_collector()
    resp = MagicMock()
    resp.json.return_value = geometry()
    with patch.object(CollectorBase, "_get", return_value=resp):
        # the b-deck is already at 12-15 06Z, so the 06Z forecast point is now history
        pts, cone = c.gdacs_forecast_for(
            storm(when=datetime(2026, 12, 15, 6, tzinfo=timezone.utc)), [gdacs_event()]
        )

    assert [p["TAU"] for p in pts] == [24]
    assert cone


def test_forecast_ignores_other_names_and_far_away_namesakes():
    c = make_collector()
    with patch.object(CollectorBase, "_get") as get:
        assert c.gdacs_forecast_for(storm(), [gdacs_event(name="Tropical Cyclone BERTRAND-27")]) == ([], [])
        assert c.gdacs_forecast_for(storm(), [gdacs_event(lon=40.0, lat=-15.0)]) == ([], [])
        get.assert_not_called()


def test_forecast_is_empty_when_the_geometry_fetch_fails():
    c = make_collector()
    with patch.object(CollectorBase, "_get", return_value=None):
        assert c.gdacs_forecast_for(storm(), [gdacs_event()]) == ([], [])


def test_gdacs_events_empty_when_no_gdacs_url_configured():
    c = make_collector()
    c.config.get_setting.return_value = {}

    with patch.object(CollectorBase, "_get") as get:
        assert c._gdacs_events(4) == []
        get.assert_not_called()
