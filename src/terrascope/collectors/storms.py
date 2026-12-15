#!/usr/bin/env python3
"""NHC / JTWC tropical-cyclone feeds -> database.

Pure data (no render): scrapes ATCF b-deck/a-deck files, builds tracks + forecast cones,
and upserts storms. The frontend reads them via the /api/storms route.

Sources: NHC's own ATCF server (Atlantic/East+Central Pacific b-decks and official
forecasts) and the UCAR RAL Tropical Cyclone Guidance Project's open b-deck mirror, used
for the JTWC basins (WP/SH/IO) now that the old NOAA SSD JTWC mirror is gone. The RAL mirror
carries JTWC best-track b-decks only -- its a-decks hold model guidance, not JTWC's official
forecast -- so JTWC-basin storms have a track but no forecast cone.

HEAD check: we HEAD both directory URLs and skip the scrape if neither reports a changed
ETag/Last-Modified. A server that sends neither (e.g. Apache autoindex) always counts as
changed.
"""
import logging
import math
from datetime import datetime, timedelta, timezone

from bs4 import BeautifulSoup

from terrascope.collectors.base import CollectorBase
from terrascope.db.storm_adapter import StormAdapter

logger = logging.getLogger(__name__)

# ATCF basin prefixes served by the "jtwc" datasource (UCAR RAL mirror). RAL's b-deck
# directories also hold AL/EP/CP files that NHC already provides -- skip those duplicates.
JTWC_BASINS = ("wp", "sh", "io")


class StormsCollector(CollectorBase):
    section = "storms"
    channel_key = "storms"

    def __init__(self, config):
        super().__init__(config)
        self.storm_adapter = StormAdapter()

    def source_url(self) -> str | None:
        """Storms' two ATCF mirrors live in data_collector.datasources under two keys
        (jtwc/nhc), not the single datasource_key CollectorBase.source_url() looks up --
        overridden here to try both, JTWC first as the primary source shown."""
        return self.datasource_url("jtwc") or self.datasource_url("nhc") or None

    def _jtwc_year_urls(self, now_utc):
        """The "jtwc" datasource is the RAL b-deck root, which holds one sub-directory per
        year. Besides the current year: the previous one in early January (so a storm
        straddling New Year keeps updating), and the NEXT one from July, because the
        Southern Hemisphere season starting then is filed under the year it ends in
        (e.g. Dec 2026's cyclone Yani is bsh072027). Next year's folder doesn't exist
        before July, so it isn't requested earlier (a 404 each cycle would be noise)."""
        base = self.datasource_url("jtwc")
        if not base:
            return []
        years = [now_utc.year]
        if now_utc.month == 1:
            years.append(now_utc.year - 1)
        if now_utc.month >= 7:
            years.append(now_utc.year + 1)
        return [f"{base.rstrip('/')}/{y}/" for y in years]

    def has_new_data(self) -> bool:
        """HEAD both ATCF directory URLs; skip if neither has changed."""
        jtwc = self._jtwc_year_urls(datetime.now(timezone.utc))
        nhc = self.datasource_url("nhc")
        changed = False
        for url in filter(None, [*jtwc, nhc]):
            result = self._head_changed(url)
            if result is None or result:
                changed = True  # failed or changed → be conservative
        if not changed:
            logger.debug("Storms: ATCF directories unchanged; skipping collect.")
        return changed

    def _get_file_list(self, directory_url):
        r = self._get(directory_url, timeout=10)
        if r is None:
            logger.debug(f"Storms: failed to list {directory_url}.")
            return []
        try:
            soup = BeautifulSoup(r.text, "html.parser")
            return [
                link["href"]
                for link in soup.find_all("a", href=True)
                if link["href"].endswith((".dat", ".fst"))
            ]
        except Exception as e:
            logger.debug(f"Storms: failed to list {directory_url}: {e}")
            return []

    def _parse_latlon(self, lat_str, lon_str):
        lat_val = float(lat_str[:-1]) * 0.1
        if lat_str.endswith("S"):
            lat_val = -lat_val
        lon_val = float(lon_str[:-1]) * 0.1
        if lon_str.endswith("W"):
            lon_val = -lon_val
        return lat_val, lon_val

    def _parse_intensity(self, parts):
        """ATCF fields 8/9/10 -- VMAX (max sustained wind, knots), MSLP (min sea-level
        pressure, hPa), TY (storm-type/category code, e.g. "TD"/"TS"/"HU") -- present on
        every b-deck/a-deck line already being parsed for LAT/LON/TIME, at the same
        fixed positions in both deck types. Blank/non-numeric fields (common on early
        genesis-stage lines) become None rather than raising."""
        def _int_or_none(s):
            try:
                return int(s)
            except (TypeError, ValueError):
                return None

        wind_kt = _int_or_none(parts[8]) if len(parts) > 8 else None
        pressure_hpa = _int_or_none(parts[9]) if len(parts) > 9 else None
        category = parts[10] if len(parts) > 10 and parts[10] else None
        return wind_kt, pressure_hpa, category

    def _parse_b_deck(self, url, now_utc, expiry_days):
        try:
            r = self._get(url, timeout=10)
            text = r.text if r is not None else ""
            lines = text.splitlines()
            pts = []
            storm_name = None
            filename = url.split("/")[-1]
            sid = filename[1:9].upper()

            for line in lines:
                parts = [p.strip() for p in line.split(",")]
                if len(parts) < 10:
                    continue
                if parts[4] == "BEST":
                    dt_str = parts[2]
                    dt = datetime.strptime(dt_str, "%Y%m%d%H").replace(
                        tzinfo=timezone.utc
                    )
                    lat, lon = self._parse_latlon(parts[6], parts[7])
                    if len(parts) > 27 and parts[27]:
                        name = parts[27]
                        if name not in ["NONAME", "INVEST", "DB", "LO", "EX"]:
                            storm_name = name
                    wind_kt, pressure_hpa, category = self._parse_intensity(parts)
                    pts.append(
                        {
                            "SID": sid,
                            "NAME": storm_name or sid,
                            "LAT": lat,
                            "LON": lon,
                            "TIME": dt,
                            "TYPE": "PAST",
                            "TAU": 0,
                            "WIND_KT": wind_kt,
                            "PRESSURE_HPA": pressure_hpa,
                            "CATEGORY": category,
                        }
                    )

            if not pts:
                return []

            final_name = storm_name or sid
            for p in pts:
                p["NAME"] = final_name

            latest_time = pts[-1]["TIME"]
            if (now_utc - latest_time) > timedelta(days=expiry_days):
                return []

            pts[-1]["TYPE"] = "CURRENT"
            return pts
        except Exception as e:
            logger.debug(f"Storms: failed to parse B-deck {url}: {e}")
            return []

    def _parse_a_deck(self, url, sid):
        try:
            r = self._get(url, timeout=10)
            if r is None:
                return []
            lines = r.text.splitlines()
            valid_lines = [
                [p.strip() for p in line.split(",")]
                for line in lines
                if len(line.split(",")) >= 10
                and line.split(",")[4].strip() in ["OFCL", "JTWC"]
            ]
            if not valid_lines:
                return []

            latest_run = max(valid_lines, key=lambda x: x[2])[2]
            pts = []
            seen_taus = set()
            for parts in valid_lines:
                if parts[2] != latest_run:
                    continue
                tau = int(parts[5])
                if tau == 0 or tau in seen_taus:
                    continue
                seen_taus.add(tau)
                lat, lon = self._parse_latlon(parts[6], parts[7])
                run_dt = datetime.strptime(latest_run, "%Y%m%d%H").replace(
                    tzinfo=timezone.utc
                )
                wind_kt, pressure_hpa, category = self._parse_intensity(parts)
                pts.append(
                    {
                        "SID": sid,
                        "LAT": lat,
                        "LON": lon,
                        "TIME": run_dt + timedelta(hours=tau),
                        "TYPE": "FORECAST",
                        "TAU": tau,
                        "WIND_KT": wind_kt,
                        "PRESSURE_HPA": pressure_hpa,
                        "CATEGORY": category,
                    }
                )
            return pts
        except Exception as e:
            logger.debug(f"Storms: failed to parse A-deck {url}: {e}")
            return []

    def _build_cone_polygons(self, future_track):
        if len(future_track) < 2:
            return []

        left_points = []
        right_points = []

        for idx, row in enumerate(future_track):
            lat, lon = row["LAT"], row["LON"]
            tau = int(row.get("TAU", 0) or 0)
            r_degrees = max(0.05, tau * 0.045)
            r_lon = r_degrees / math.cos(math.radians(lat))
            r_lat = r_degrees

            if idx < len(future_track) - 1:
                next_row = future_track[idx + 1]
                dlat = next_row["LAT"] - lat
                dlon = (next_row["LON"] - lon) * math.cos(math.radians(lat))
            else:
                prev_row = future_track[idx - 1]
                dlat = lat - prev_row["LAT"]
                dlon = (lon - prev_row["LON"]) * math.cos(math.radians(lat))

            heading = math.atan2(dlat, dlon)
            left_points.append(
                (
                    lon + r_lon * math.cos(heading + math.pi / 2),
                    lat + r_lat * math.sin(heading + math.pi / 2),
                )
            )
            right_points.append(
                (
                    lon + r_lon * math.cos(heading - math.pi / 2),
                    lat + r_lat * math.sin(heading - math.pi / 2),
                )
            )

        return left_points + right_points[::-1] + [left_points[0]]

    def collect(self) -> None:
        now_utc = datetime.now(timezone.utc)
        nhc_fst = self.datasource_url("nhc")
        nhc_btk = nhc_fst.replace("fst", "btk")
        expiry_days = self.settings.get("expiry_days", 4)

        self.storm_adapter.prune_expired_storms(expiry_days)

        sources = [(url, JTWC_BASINS) for url in self._jtwc_year_urls(now_utc)]
        sources.append((nhc_btk, None))
        b_decks = []
        for url, basins in sources:
            for f in self._get_file_list(url):
                name = f.lower()
                if not (name.startswith("b") and name.endswith(".dat")):
                    continue
                if basins and name[1:3] not in basins:
                    continue
                b_decks.append(url.rstrip("/") + "/" + f)

        active_storms = []

        for b_url in b_decks:
            filename = b_url.split("/")[-1]
            try:
                storm_num = int(filename[3:5])
                if 80 <= storm_num <= 89:
                    continue
            except ValueError:
                pass

            track_pts = self._parse_b_deck(b_url, now_utc, expiry_days)
            if track_pts:
                sid = track_pts[0]["SID"]
                active_storms.append(
                    {
                        "sid": sid,
                        "name": track_pts[-1].get("NAME", sid),
                        "b_url": b_url,
                        "track": track_pts,
                    }
                )

        if not active_storms:
            logger.info("Storms: no active storms within expiry window.")
            return

        for storm in active_storms:
            sid = storm["sid"]
            filename = storm["b_url"].split("/")[-1]
            core_id = filename[1:].replace(".dat", "")

            # Only NHC publishes an official forecast we can read (see module docstring).
            fcst_pts = []
            if storm["b_url"].startswith(nhc_btk):
                fcst_pts = self._parse_a_deck(nhc_fst.rstrip("/") + "/" + core_id + ".fst", sid)
            if fcst_pts:
                logger.info(f"Storms: matched official forecast for {sid}.")

            full_track = storm["track"] + fcst_pts
            current_pt = [p for p in full_track if p.get("TYPE") == "CURRENT"]
            cone_input = current_pt + fcst_pts if fcst_pts else []
            cone_vertices = self._build_cone_polygons(cone_input) if cone_input else []

            self.storm_adapter.update_storm(
                sid=sid,
                name=storm["name"],
                cone_vertices=cone_vertices,
                track_points=full_track,
            )
            logger.debug(
                f"Storms: upserted {sid} ({storm['name']}) with "
                f"{len(full_track)} track points."
            )
