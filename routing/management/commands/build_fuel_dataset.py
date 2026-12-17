"""One-off offline preprocessing: geocode every truck stop in the price file.

The price file has no coordinates, so each stop is placed at the centre of its
city using the US Census Gazetteer (places + county subdivisions). The ~2% of
stops in unincorporated communities the gazetteer doesn't list are geocoded
once through Nominatim (1 request/second, per its usage policy).

Outputs (both committed to the repo, so the API never geocodes stations):
  data/fuel_stations.csv  one row per unique US truck stop, with lat/lon
  data/us_places.csv      compact US gazetteer used to geocode "City, ST" inputs offline
"""

import csv
import io
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand

from routing.services.names import US_STATES, gazetteer_keys, lookup_keys

GAZETTEER_URL = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer/2024_Gaz_{kind}_national.zip"
GAZETTEER_KINDS = ("place", "cousubs")  # places take priority over county subdivisions


class Command(BaseCommand):
    help = "Geocode the raw fuel price CSV into data/fuel_stations.csv and build data/us_places.csv."

    def add_arguments(self, parser):
        parser.add_argument("--prices", default=str(settings.DATA_DIR / "fuel-prices-for-be-assessment.csv"))
        parser.add_argument("--gazetteer-dir", help="Directory holding the unzipped 2024 gazetteer .txt files.")
        parser.add_argument("--no-network-fallback", action="store_true", help="Skip Nominatim for unmatched cities.")
        parser.add_argument("--places-only", action="store_true", help="Only rebuild data/us_places.csv.")

    def handle(self, *args, **opts):
        cfg = settings.FUEL_PLANNER
        rows = self._load_gazetteer(opts["gazetteer_dir"])
        places = {}  # (state, key) -> (display name, kind, area, lat, lon)
        for state, name, kind, area, lat, lon in rows:
            for key in gazetteer_keys(name):
                places.setdefault((state, key), (name, kind, area, lat, lon))
        self._write_places(places, cfg["PLACES_CSV"])
        if opts["places_only"]:
            self.stdout.write(self.style.SUCCESS(f"Wrote {len(places)} place keys."))
            return

        stations = self._read_prices(Path(opts["prices"]))
        unmatched = {}
        for st in stations:
            hit = next((places[(st["state"], k)] for k in lookup_keys(st["city"]) if (st["state"], k) in places), None)
            if hit:
                st["lat"], st["lon"], st["geo_source"] = hit[3], hit[4], "census_gazetteer"
            else:
                unmatched.setdefault((st["city"], st["state"]), []).append(st)
        self.stdout.write(f"{len(stations)} US stations, {len(unmatched)} cities not in gazetteer")

        if unmatched and not opts["no_network_fallback"]:
            self._nominatim_fallback(unmatched, cfg)

        located = [s for s in stations if "lat" in s]
        self._write_stations(located, cfg["STATIONS_CSV"])
        self.stdout.write(self.style.SUCCESS(
            f"Wrote {len(located)} stations ({len(stations) - len(located)} dropped, ungeocodable) "
            f"and {len(places)} place keys."
        ))

    # -- inputs ---------------------------------------------------------------
    def _load_gazetteer(self, gaz_dir):
        out = []
        for kind in GAZETTEER_KINDS:
            text = self._gazetteer_text(kind, gaz_dir)
            reader = csv.reader(io.StringIO(text), delimiter="\t")
            header = [h.strip() for h in next(reader)]
            i_state, i_name = header.index("USPS"), header.index("NAME")
            i_lat, i_lon = header.index("INTPTLAT"), header.index("INTPTLONG")
            i_area = header.index("ALAND_SQMI")
            for row in reader:
                if row[i_state].strip() in US_STATES:
                    name = row[i_name].strip()
                    # Suggestion ranking: incorporated places, then CDPs, then county subdivisions.
                    rank = 2 if kind == "cousubs" else (1 if name.endswith(" CDP") else 0)
                    out.append((row[i_state].strip(), name, rank, float(row[i_area]),
                                float(row[i_lat]), float(row[i_lon])))
        return out

    def _gazetteer_text(self, kind, gaz_dir):
        if gaz_dir:
            return Path(gaz_dir, f"2024_Gaz_{kind}_national.txt").read_text(encoding="utf-8")
        url = GAZETTEER_URL.format(kind=kind)
        self.stdout.write(f"Downloading {url}")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, f"{kind}.zip")
            urllib.request.urlretrieve(url, path)  # noqa: S310 - fixed https Census URL
            with zipfile.ZipFile(path) as zf:
                return zf.read(zf.namelist()[0]).decode("utf-8")

    def _read_prices(self, path):
        """One row per OPIS id (the file repeats stops per rack); keep the lowest price."""
        by_id = {}
        with path.open(newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                state = row["State"].strip().upper()
                if state not in US_STATES:  # drop Canadian provinces
                    continue
                station = {
                    "opis_id": int(row["OPIS Truckstop ID"]),
                    "name": row["Truckstop Name"].strip(),
                    "address": row["Address"].strip(),
                    "city": row["City"].strip(),
                    "state": state,
                    "rack_id": row["Rack ID"].strip(),
                    "price": round(float(row["Retail Price"]), 4),
                }
                current = by_id.get(station["opis_id"])
                if current is None or station["price"] < current["price"]:
                    by_id[station["opis_id"]] = station
        return list(by_id.values())

    # -- fallback ---------------------------------------------------------------
    def _nominatim_fallback(self, unmatched, cfg):
        session = requests.Session()
        session.headers["User-Agent"] = cfg["HTTP_USER_AGENT"]
        for n, ((city, state), group) in enumerate(sorted(unmatched.items()), 1):
            params = {"city": city, "state": US_STATES[state], "countrycodes": "us", "format": "jsonv2", "limit": 1}
            try:
                resp = session.get(f"{cfg['NOMINATIM_BASE_URL']}/search", params=params, timeout=cfg["HTTP_TIMEOUT_SECONDS"])
                resp.raise_for_status()
                results = resp.json()
            except requests.RequestException as exc:
                self.stderr.write(f"  {city}, {state}: {exc}")
                results = []
            if results:
                for st in group:
                    st["lat"], st["lon"] = float(results[0]["lat"]), float(results[0]["lon"])
                    st["geo_source"] = "nominatim"
            else:
                self.stderr.write(f"  not found: {city}, {state} ({len(group)} stations)")
            if n % 25 == 0:
                self.stdout.write(f"  geocoded {n}/{len(unmatched)}")
            time.sleep(1.05)  # Nominatim usage policy: max 1 request per second

    # -- outputs --------------------------------------------------------------
    def _write_places(self, places, path):
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["state", "key", "name", "kind", "area_sqmi", "lat", "lon"])
            for (state, key), (name, kind, area, lat, lon) in sorted(places.items()):
                w.writerow([state, key, name, kind, f"{area:.1f}", f"{lat:.5f}", f"{lon:.5f}"])

    def _write_stations(self, stations, path):
        fields = ["opis_id", "name", "address", "city", "state", "rack_id", "price", "lat", "lon", "geo_source"]
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=fields)
            w.writeheader()
            for st in sorted(stations, key=lambda s: s["opis_id"]):
                w.writerow({**st, "lat": f"{st['lat']:.5f}", "lon": f"{st['lon']:.5f}"})
