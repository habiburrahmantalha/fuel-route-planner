"""Vectorised spherical geometry helpers (numpy)."""

from functools import cache
from pathlib import Path

import numpy as np

EARTH_RADIUS_MILES = 3958.7613


@cache
def _state_edges():
    path = Path(__file__).resolve().parents[2] / "data" / "us_boundaries.npz"
    with np.load(path, allow_pickle=False) as states:
        return [(edges.min(axis=0)[:2], edges.max(axis=0)[:2], edges.T)
                for edges in states.values()]


# The 1:500,000 Census outlines are generalised: piers, harbour fronts and some beach
# towns fall a few hundred feet "offshore". Measured on real points, US shoreline misses
# sit within 0.1 mile of an outline (SF Ferry Building 0.00, Santa Monica Pier 0.07,
# Navy Pier 0.05), while Canadian and Mexican cities sit 0.22 mile or more outside it.
COORDINATE_TOLERANCE_MILES = 0.15


def in_usa_bounds(lat: float, lon: float, tolerance_miles: float = 0.0) -> bool:
    """Inside the 50 states and DC, or within `tolerance_miles` of their outline."""
    if _inside_state(lat, lon):
        return True
    return tolerance_miles > 0 and _miles_to_outline(lat, lon, tolerance_miles) <= tolerance_miles


def _miles_to_outline(lat: float, lon: float, limit_miles: float) -> float:
    """Distance to the nearest state edge (local flat-earth approximation, fine below a few miles)."""
    pad = limit_miles / 50 * 1e6  # generous: a degree is at least ~50 miles of longitude in the US
    kx, ky = 69.172 * np.cos(np.radians(lat)) / 1e6, 69.0 / 1e6  # miles per microdegree
    x, y = lon * 1e6, lat * 1e6
    best = np.inf
    for (west, south), (east, north), (x1, y1, x2, y2) in _state_edges():
        if not (west - pad <= x <= east + pad and south - pad <= y <= north + pad):
            continue
        ax, ay = (x1 - x) * kx, (y1 - y) * ky
        dx, dy = (x2 - x1) * kx, (y2 - y1) * ky
        length2 = np.maximum(dx * dx + dy * dy, 1e-18)
        t = np.clip(-(ax * dx + ay * dy) / length2, 0, 1)
        best = min(best, float(np.hypot(ax + t * dx, ay + t * dy).min()))
    return best


def _inside_state(lat: float, lon: float) -> bool:
    """Even-odd crossing test on Census rings for the 50 states and DC."""
    x, y = lon * 1e6, lat * 1e6
    for (west, south), (east, north), (x1, y1, x2, y2) in _state_edges():
        if not (west <= x <= east and south <= y <= north):
            continue
        # Select edges intersecting this latitude, including horizontal boundaries.
        hit = ((y1 <= y) & (y <= y2)) | ((y2 <= y) & (y <= y1))
        a, b, c, d = (v[hit] for v in (x1, y1, x2, y2))
        cross = (c - a) * (y - b) - (d - b) * (x - a)
        if np.any((cross == 0) & (np.minimum(a, c) <= x) & (x <= np.maximum(a, c))):
            return True
        if np.count_nonzero(((b > y) != (d > y)) & ((cross > 0) == (d > b))) % 2:
            return True
    return False


def to_unit_vectors(lat_deg, lon_deg) -> np.ndarray:
    """(N,) lat/lon in degrees -> (N, 3) points on the unit sphere, for KD-tree queries."""
    lat = np.radians(np.asarray(lat_deg, dtype=float))
    lon = np.radians(np.asarray(lon_deg, dtype=float))
    cos_lat = np.cos(lat)
    return np.column_stack((cos_lat * np.cos(lon), cos_lat * np.sin(lon), np.sin(lat)))


def miles_to_chord(miles: float) -> float:
    """Great-circle distance in miles -> straight-line chord on the unit sphere."""
    return 2.0 * np.sin(miles / EARTH_RADIUS_MILES / 2.0)


def chord_to_miles(chord):
    return 2.0 * EARTH_RADIUS_MILES * np.arcsin(np.clip(np.asarray(chord) / 2.0, 0.0, 1.0))


def haversine_miles(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(a))


def cumulative_miles(coords: np.ndarray) -> np.ndarray:
    """(N, 2) [lat, lon] polyline -> (N,) distance from the first vertex in miles."""
    if len(coords) < 2:
        return np.zeros(len(coords))
    seg = haversine_miles(coords[:-1, 0], coords[:-1, 1], coords[1:, 0], coords[1:, 1])
    return np.concatenate(([0.0], np.cumsum(seg)))


def resample_polyline(coords: np.ndarray, cum: np.ndarray, step_miles: float) -> tuple[np.ndarray, np.ndarray]:
    """Points every `step_miles` along the polyline (by linear interpolation)."""
    total = float(cum[-1]) if len(cum) else 0.0
    if total <= 0:
        return coords[:1].copy(), np.zeros(1)
    marks = np.append(np.arange(0.0, total, step_miles), total)
    lat = np.interp(marks, cum, coords[:, 0])
    lon = np.interp(marks, cum, coords[:, 1])
    return np.column_stack((lat, lon)), marks


def decode_polyline(encoded: str, precision: int = 6) -> np.ndarray:
    """Decode a Google encoded polyline (OSRM `polyline6`) into an (N, 2) [lat, lon] array."""
    values = []
    index, length = 0, len(encoded)
    while index < length:
        result, shift = 0, 0
        while True:
            b = ord(encoded[index]) - 63
            index += 1
            result |= (b & 0x1F) << shift
            shift += 5
            if b < 0x20:
                break
        values.append(~(result >> 1) if result & 1 else result >> 1)
    deltas = np.asarray(values, dtype=np.int64).reshape(-1, 2)
    return np.cumsum(deltas, axis=0) / float(10**precision)
