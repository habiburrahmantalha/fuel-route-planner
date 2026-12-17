"""Turn a user's start/finish input into coordinates, without the network when possible.

Resolution order:
  1. "lat,lon"                 -> parsed directly                 (0 API calls)
  2. "City, ST" / "City, State" -> bundled Census gazetteer lookup (0 API calls)
  3. anything else (addresses)  -> Nominatim, US only, cached      (1 API call, first time only)
"""

import bisect
import csv
import hashlib
import heapq
import logging
import re
import threading
from dataclasses import asdict, dataclass

import requests
from django.conf import settings
from django.core.cache import cache

from .exceptions import LocationNotFound, LocationOutsideUSA, UpstreamServiceError
from .geo import COORDINATE_TOLERANCE_MILES, in_usa_bounds
from .http import get_session, nominatim_gate
from .names import US_STATES, display_name, lookup_keys, name_key, parse_state

logger = logging.getLogger(__name__)

_COORD_RE = re.compile(r"^\s*(-?\d{1,3}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
_COUNTRY_SUFFIX_RE = re.compile(r"(?:^|,|\s)\s*(usa|u\.s\.a\.|us|united states(?: of america)?)\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class Location:
    query: str
    label: str
    lat: float
    lon: float
    source: str  # "coordinates" | "gazetteer" | "nominatim"

    def as_dict(self) -> dict:
        return asdict(self)


class PlacesIndex:
    """(state, name key) -> (display name, lat, lon), loaded lazily from data/us_places.csv."""

    _lock = threading.Lock()
    _index: dict | None = None

    @classmethod
    def get(cls) -> dict:
        if cls._index is None:
            with cls._lock:
                if cls._index is None:
                    index = {}
                    with open(settings.FUEL_PLANNER["PLACES_CSV"], newline="", encoding="utf-8") as fh:
                        for row in csv.DictReader(fh):
                            index[(row["state"], row["key"])] = (row["name"], float(row["lat"]), float(row["lon"]))
                    cls._index = index
        return cls._index


class PlaceSuggester:
    """Type-ahead over ~32k US places: prefix search on a sorted key list (bisect), no network.

    Ranking: exact name match, then incorporated places before CDPs before county
    subdivisions, then larger land area (a decent offline proxy for city size).
    """

    _lock = threading.Lock()
    _instance: "PlaceSuggester | None" = None

    def __init__(self, rows):
        entries, ids, keys = [], {}, []
        for row in rows:
            ident = (row["state"], row["name"])
            if ident not in ids:
                ids[ident] = len(entries)
                entries.append({
                    "name": display_name(row["name"]),
                    "state": row["state"],
                    "rank": int(row["kind"]),
                    "area": float(row["area_sqmi"]),
                    "lat": float(row["lat"]),
                    "lon": float(row["lon"]),
                })
            keys.append((row["key"], ids[ident]))
        keys.sort()
        self.entries = entries
        self.keys = keys
        self.key_strings = [k for k, _ in keys]

    @classmethod
    def get(cls) -> "PlaceSuggester":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    with open(settings.FUEL_PLANNER["PLACES_CSV"], newline="", encoding="utf-8") as fh:
                        cls._instance = cls(csv.DictReader(fh))
        return cls._instance

    def suggest(self, query: str, limit: int = 8) -> list[dict]:
        text = _COUNTRY_SUFFIX_RE.sub("", query or "").strip()
        if not text or _COORD_RE.match(text):
            return []
        city, _, state_part = text.partition(",")
        key = name_key(city)
        if len(key) < 2:
            return []
        states = _matching_states(state_part.strip())

        lo = bisect.bisect_left(self.key_strings, key)
        found: dict[int, bool] = {}  # entry index -> exact key match
        for k, idx in self.keys[lo:lo + 20000]:
            if not k.startswith(key):
                break
            if states is None or self.entries[idx]["state"] in states:
                found[idx] = found.get(idx, False) or k == key

        typed = city.strip().lower()

        def score(idx):
            e = self.entries[idx]
            literal = e["name"].lower().startswith(typed)  # "san f" -> San Francisco before Sanford
            size = e["area"] * (4 if found[idx] else 1)  # exact names get a boost, not a trump card
            return (not literal, e["rank"], -size)

        return [
            {
                "label": f"{e['name']}, {e['state']}",
                "name": e["name"],
                "state": e["state"],
                "state_name": US_STATES[e["state"]],
                "lat": e["lat"],
                "lon": e["lon"],
            }
            for e in (self.entries[i] for i in heapq.nsmallest(limit, found, key=score))
        ]


def _matching_states(fragment: str) -> set[str] | None:
    """'il' -> {IL}, 'new' -> {NH, NJ, NM, NY}, '' -> None (no filter)."""
    if not fragment:
        return None
    frag = fragment.lower().rstrip(".")
    return {code for code, name in US_STATES.items() if code.lower() == frag or name.lower().startswith(frag)}


@dataclass
class GeocodeStats:
    api_calls: int = 0


def resolve_location(query: str, stats: GeocodeStats) -> Location:
    query = (query or "").strip()
    if not query:
        raise LocationNotFound("Location is empty.")

    if m := _COORD_RE.match(query):
        lat, lon = float(m.group(1)), float(m.group(2))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise LocationNotFound(f"'{query}' is not a valid 'lat,lon' pair.")
        _ensure_usa(query, lat, lon)
        return Location(query, f"{lat:.5f}, {lon:.5f}", lat, lon, "coordinates")

    if (loc := _lookup_gazetteer(query)) is not None:
        return loc
    _reject_foreign_region(query)

    return _lookup_nominatim(query, stats)


# Nominatim is already restricted to the US (countrycodes=us) and its state is checked,
# so its results only need to be near an outline, not inside the generalised one.
NOMINATIM_TOLERANCE_MILES = 1.0


def _ensure_usa(query: str, lat: float, lon: float, tolerance_miles: float = COORDINATE_TOLERANCE_MILES) -> None:
    if not in_usa_bounds(lat, lon, tolerance_miles):
        raise LocationOutsideUSA(f"'{query}' is outside the USA; both locations must be in the USA.")


_TRAILING_CODE_RE = re.compile(r",\s*([A-Za-z]{2})\.?\s*$")


def _reject_foreign_region(query: str) -> None:
    """'Toronto, ON' must not be fuzzy-matched to 'Toronto Court, Indianapolis'."""
    text = _COUNTRY_SUFFIX_RE.sub("", query).strip()
    if (m := _TRAILING_CODE_RE.search(text)) and parse_state(m.group(1)) is None:
        raise LocationOutsideUSA(f"'{m.group(1).upper()}' in '{query}' is not a US state; both locations must be in the USA.")


def _lookup_gazetteer(query: str) -> Location | None:
    text = _COUNTRY_SUFFIX_RE.sub("", query).strip().strip(",")
    if "," not in text:
        return None
    city, state_token = (p.strip() for p in text.rsplit(",", 1))
    state = parse_state(state_token)
    if not state or not city:
        return None
    index = PlacesIndex.get()
    for key in lookup_keys(city):
        if (hit := index.get((state, key))) is not None:
            name, lat, lon = hit
            return Location(query, f"{display_name(name)}, {state}", lat, lon, "gazetteer")
    return None


def _lookup_nominatim(query: str, stats: GeocodeStats) -> Location:
    cache_key = "geocode:" + hashlib.blake2b(query.lower().encode(), digest_size=16).hexdigest()
    if (cached := cache.get(cache_key)) is not None:
        return Location(**{**cached, "query": query})

    cfg = settings.FUEL_PLANNER
    params = {"q": query, "countrycodes": "us", "format": "jsonv2", "limit": 1, "addressdetails": 1}
    try:
        stats.api_calls += 1
        nominatim_gate.wait()
        resp = get_session().get(f"{cfg['NOMINATIM_BASE_URL']}/search", params=params, timeout=cfg["HTTP_TIMEOUT_SECONDS"])
        resp.raise_for_status()
        results = resp.json()
    except requests.RequestException as exc:
        logger.warning("Nominatim lookup failed for %r: %s", query, exc)
        raise UpstreamServiceError("The geocoding service is unavailable; try 'City, ST' or 'lat,lon'.") from exc

    if not results:
        raise LocationNotFound(f"Could not find '{query}' in the USA. Try 'City, ST' or 'lat,lon'.")
    hit = results[0]
    lat, lon = float(hit["lat"]), float(hit["lon"])
    _ensure_usa(query, lat, lon, NOMINATIM_TOLERANCE_MILES)
    state_name = (hit.get("address") or {}).get("state", "")
    if state_name and state_name not in US_STATES.values():
        raise LocationOutsideUSA(f"'{query}' resolved outside the 50 states and DC.")
    loc = Location(query, hit.get("display_name", query), lat, lon, "nominatim")
    cache.set(cache_key, loc.as_dict(), timeout=60 * 60 * 24 * 30)
    return loc
