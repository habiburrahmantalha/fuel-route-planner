"""In-memory spatial index of all fuel stations (built once per process from the DB).

Finding the stations along a 2,800-mile route is two KD-tree queries:
  1. sample the route every half mile and ask the station tree which stations
     lie within the corridor of any sample;
  2. for those candidates, ask a tree of the route samples for the nearest
     sample, which gives the station's mile marker and its distance off-route.
"""

import threading
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from .geo import chord_to_miles, miles_to_chord, resample_polyline, to_unit_vectors

SAMPLE_STEP_MILES = 0.5


@dataclass
class StationIndex:
    ids: np.ndarray  # FuelStation primary keys
    lat: np.ndarray
    lon: np.ndarray
    price: np.ndarray
    tree: cKDTree
    records: dict  # pk -> dict of display fields

    @classmethod
    def build(cls, rows: list[dict]) -> "StationIndex":
        lat = np.array([r["latitude"] for r in rows], dtype=float)
        lon = np.array([r["longitude"] for r in rows], dtype=float)
        return cls(
            ids=np.array([r["id"] for r in rows], dtype=np.int64),
            lat=lat,
            lon=lon,
            price=np.array([float(r["price"]) for r in rows], dtype=float),
            tree=cKDTree(to_unit_vectors(lat, lon)) if rows else None,
            records={r["id"]: r for r in rows},
        )

    def along_route(self, coords: np.ndarray, cum_miles: np.ndarray, corridor_miles: float) -> list[dict]:
        """Stations within `corridor_miles` of the route, sorted by mile marker."""
        if self.tree is None or len(coords) == 0:
            return []
        samples, marks = resample_polyline(coords, cum_miles, SAMPLE_STEP_MILES)
        sample_vecs = to_unit_vectors(samples[:, 0], samples[:, 1])

        # Pass 1: union of stations near any sample (slack covers the gap between samples).
        radius = miles_to_chord(corridor_miles + SAMPLE_STEP_MILES)
        hits = self.tree.query_ball_point(sample_vecs, r=radius, return_sorted=False)
        candidate_idx = np.unique(np.fromiter((i for group in hits for i in group), dtype=np.int64))
        if candidate_idx.size == 0:
            return []

        # Pass 2: project each candidate onto its nearest route sample.
        cand_vecs = self.tree.data[candidate_idx]
        chord, nearest = cKDTree(sample_vecs).query(cand_vecs, k=1)
        off_route = chord_to_miles(chord)
        keep = off_route <= corridor_miles

        out = []
        for idx, sample_i, off in zip(candidate_idx[keep], nearest[keep], off_route[keep], strict=True):
            pk = int(self.ids[idx])
            out.append({
                "pk": pk,
                "mile": float(marks[sample_i]),
                "off_route_miles": float(off),
                "price": float(self.price[idx]),
            })
        out.sort(key=lambda s: (s["mile"], s["price"]))
        return out


def keep_local_cheapest(on_route: list[dict], window_miles: float) -> list[dict]:
    """Keep a station only if no cheaper one sits within `window_miles` along the route.

    The strict optimum happily stops for 0.1 gal to save a cent before a station
    10 miles on; a driver wouldn't. Thinning clusters to their cheapest member
    removes those micro-stops while keeping the stations that matter on price.
    `on_route` must be sorted by mile.
    """
    if window_miles <= 0:
        return on_route
    kept, lo, hi, n = [], 0, 0, len(on_route)
    for s in on_route:
        while on_route[lo]["mile"] < s["mile"] - window_miles:
            lo += 1
        while hi < n and on_route[hi]["mile"] <= s["mile"] + window_miles:
            hi += 1
        cheapest = min(on_route[k]["price"] for k in range(lo, hi))
        if s["price"] <= cheapest:
            kept.append(s)
    return kept


_lock = threading.Lock()
_index: StationIndex | None = None


def get_station_index() -> StationIndex:
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                from routing.models import FuelStation

                rows = list(FuelStation.objects.values(
                    "id", "opis_id", "name", "address", "city", "state", "price", "latitude", "longitude"
                ))
                _index = StationIndex.build(rows)
    return _index


def reset_station_index() -> None:
    """Drop the cached index (after reloading stations)."""
    global _index
    with _lock:
        _index = None
