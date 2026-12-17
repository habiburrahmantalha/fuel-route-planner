"""Driving route from the free OSRM API: exactly one HTTP call per new trip, cached afterwards."""

import logging
from dataclasses import dataclass

import numpy as np
import requests
from django.conf import settings
from django.core.cache import cache

from .exceptions import RouteNotFound, UpstreamServiceError
from .geo import cumulative_miles, decode_polyline
from .http import get_session, osrm_gate

logger = logging.getLogger(__name__)

METERS_PER_MILE = 1609.344
ROUTE_CACHE_SECONDS = 60 * 60 * 24


@dataclass
class Route:
    coords: np.ndarray  # (N, 2) [lat, lon]
    cum_miles: np.ndarray  # (N,) distance along the route
    distance_miles: float
    duration_seconds: float
    from_cache: bool


def get_route(start_lat: float, start_lon: float, end_lat: float, end_lon: float) -> tuple[Route, int]:
    """Return (route, number_of_api_calls_made)."""
    key = f"route:osrm:p5:{start_lat:.5f},{start_lon:.5f}:{end_lat:.5f},{end_lon:.5f}"
    payload = cache.get(key)
    api_calls = 0
    if payload is None:
        payload = _fetch_osrm(start_lat, start_lon, end_lat, end_lon)
        api_calls = 1
        cache.set(key, payload, ROUTE_CACHE_SECONDS)

    coords = decode_polyline(payload["geometry"], precision=5)
    cum = cumulative_miles(coords)
    route = Route(
        coords=coords,
        cum_miles=cum,
        # OSRM's own distance is authoritative; our polyline sum is within a fraction of a percent.
        distance_miles=payload["distance_m"] / METERS_PER_MILE,
        duration_seconds=payload["duration_s"],
        from_cache=api_calls == 0,
    )
    # Scale cumulative miles so mile markers agree with the reported total distance.
    if cum[-1] > 0:
        route.cum_miles = cum * (route.distance_miles / cum[-1])
    return route, api_calls


def _fetch_osrm(start_lat, start_lon, end_lat, end_lon) -> dict:
    cfg = settings.FUEL_PLANNER
    url = f"{cfg['OSRM_BASE_URL']}/route/v1/driving/{start_lon:.6f},{start_lat:.6f};{end_lon:.6f},{end_lat:.6f}"
    # polyline (5 decimals, ~1 m) is ~30% smaller than polyline6 and measurably faster from OSRM.
    params = {"overview": "full", "geometries": "polyline", "steps": "false", "alternatives": "false"}
    osrm_gate.wait()
    try:
        resp = get_session().get(url, params=params, timeout=cfg["HTTP_TIMEOUT_SECONDS"])
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("OSRM request failed: %s", exc)
        raise UpstreamServiceError("The routing service is unavailable, please retry.") from exc

    if data.get("code") != "Ok" or not data.get("routes"):
        if data.get("code") in {"NoRoute", "NoSegment"}:
            raise RouteNotFound("No drivable route was found between these locations.", upstream=data.get("code"))
        logger.warning("OSRM error %s: %s", resp.status_code, data)
        raise UpstreamServiceError("The routing service returned an error.", upstream=data.get("code"))

    best = data["routes"][0]
    return {"geometry": best["geometry"], "distance_m": best["distance"], "duration_s": best["duration"]}
