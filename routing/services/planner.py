"""Orchestrates one request: geocode -> route (1 API call) -> stations on route -> optimal stops."""

import hashlib
import json
import math
import time
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

import numpy as np
from django.conf import settings
from django.core.cache import cache

from .exceptions import TripInfeasible
from .geocoding import GeocodeStats, resolve_location
from .optimizer import InfeasibleRoute, StopCandidate, furthest_mile, initial_gallons, plan_fuel_stops
from .routing import get_route
from .stations import get_station_index, keep_local_cheapest

PLAN_CACHE_SECONDS = 60 * 60
GEOMETRY_STEP_MILES = 1.0  # resolution of the route line returned to clients


@dataclass(frozen=True)
class TripRequest:
    start: str
    finish: str
    start_fuel_gallons: float | None = None
    range_miles: float | None = None
    corridor_miles: float | None = None
    stop_merge_miles: float | None = None
    include_geometry: bool = True


def plan_trip(req: TripRequest) -> dict:
    t0 = time.perf_counter()
    cfg = settings.FUEL_PLANNER
    range_miles = req.range_miles if req.range_miles is not None else cfg["VEHICLE_RANGE_MILES"]
    mpg = cfg["VEHICLE_MPG"]
    corridor = req.corridor_miles if req.corridor_miles is not None else cfg["CORRIDOR_MILES"]
    merge = req.stop_merge_miles if req.stop_merge_miles is not None else cfg["STOP_MERGE_MILES"]

    stats = GeocodeStats()
    start = resolve_location(req.start, stats)
    finish = resolve_location(req.finish, stats)

    plan_key = _plan_cache_key(start, finish, req.start_fuel_gallons, range_miles, mpg, corridor, merge, req.include_geometry)
    if (cached := cache.get(plan_key)) is not None:
        cached["meta"] = {
            **cached["meta"],
            "plan_cache_hit": True,
            "routing_api_calls": 0,
            "geocoding_api_calls": stats.api_calls,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }
        cached["start"], cached["finish"] = start.as_dict(), finish.as_dict()
        return cached

    route, routing_calls = get_route(start.lat, start.lon, finish.lat, finish.lon)
    index = get_station_index()
    on_route = index.along_route(route.coords, route.cum_miles, corridor)

    # Round estimated one-way miles up to the precision shown to drivers.
    def candidate(s):
        return StopCandidate(s["mile"], s["price"], s, math.ceil(s["off_route_miles"] * 10) / 10)

    start_fuel = req.start_fuel_gallons
    if start_fuel is None:
        start_fuel = initial_gallons([candidate(s) for s in on_route], route.distance_miles, range_miles, mpg)

    # If thinning removed a station the trip depends on (e.g. the only one reachable on a
    # nearly empty tank), retry with progressively narrower windows before using them all.
    plan, shortlist, last_error = None, on_route, None
    for window in dict.fromkeys([merge, merge / 2, merge / 5, 0]):
        shortlist = keep_local_cheapest(on_route, window)
        try:
            plan = plan_fuel_stops([candidate(s) for s in shortlist], route.distance_miles, range_miles, mpg, start_fuel)
            break
        except InfeasibleRoute as exc:
            last_error = exc
    end_mile = route.distance_miles
    partial = plan is None
    if partial:
        # The last attempt used all stations. Maximize progress first, then
        # minimize the cost of getting to that point with those same stations.
        candidates = [candidate(s) for s in on_route]
        end_mile = min(route.distance_miles, furthest_mile(candidates, start_fuel * mpg, range_miles))
        plan = plan_fuel_stops(candidates, end_mile, range_miles, mpg, start_fuel)

    stops = []
    spent = Decimal(0)
    previous_exit = 0.0
    for n, purchase in enumerate(plan.purchases, 1):
        s = purchase.candidate.ref
        rec = index.records[s["pk"]]
        charge = (Decimal(str(round(purchase.gallons, 12))) * Decimal(str(s["price"]))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        spent += charge
        detour = purchase.candidate.detour
        leg = s["mile"] + detour - previous_exit
        previous_exit = s["mile"] - detour
        stops.append({
            "stop_number": n,
            "station_id": rec["opis_id"],
            "name": rec["name"],
            "address": rec["address"],
            "city": rec["city"],
            "state": rec["state"],
            "latitude": rec["latitude"],
            "longitude": rec["longitude"],
            "price_per_gallon": s["price"],
            "mile_marker": round(s["mile"], 1),
            "distance_from_route_miles": detour,
            "leg_miles": round(leg, 1),
            "fuel_on_arrival_gallons": round(purchase.fuel_on_arrival, 2),
            "gallons_purchased": round(purchase.gallons, 2),
            "cost": float(charge),
        })

    total_cost = float(spent)
    total_gallons = plan.total_gallons
    avg_price = total_cost / total_gallons if total_gallons else None
    result = {
        "start": start.as_dict(),
        "finish": finish.as_dict(),
        "vehicle": {
            "range_miles": range_miles,
            "miles_per_gallon": mpg,
            "tank_capacity_gallons": round(range_miles / mpg, 2),
            "starting_fuel_gallons": round(plan.start_fuel_gallons, 2),
            "starting_fuel_assumption": (
                "provided" if req.start_fuel_gallons is not None
                else "full tank for maximum reach" if partial
                else "minimum fuel for a feasible trip before optional stop merging"
            ),
        },
        "route": {
            "distance_miles": round(route.distance_miles, 1),
            "estimated_trip_miles": round(plan.fuel_used_gallons * mpg, 1),
            "final_leg_miles": round(end_mile - previous_exit, 1),
            "duration_hours": round(route.duration_seconds / 3600, 2),
            "geometry": _geometry(route) if req.include_geometry else None,
        },
        "fuel_stops": stops,
        "summary": {
            "total_fuel_cost_usd": round(total_cost, 2),
            "total_gallons_purchased": round(total_gallons, 2),
            "fuel_used_gallons": round(plan.fuel_used_gallons, 2),
            "fuel_left_at_finish_gallons": round(plan.end_fuel_gallons, 2),
            "number_of_stops": len(stops),
            "average_price_per_gallon": round(avg_price, 4) if avg_price is not None else None,
            # Fuel already in the tank isn't bought on the route; valued at the average price paid,
            # so total_fuel_cost_usd + this ~= the cost of all fuel the trip burns.
            "starting_fuel_value_usd": round(plan.start_fuel_gallons * avg_price, 2) if avg_price is not None else None,
            "estimated_trip_fuel_cost_usd": round(plan.fuel_used_gallons * avg_price, 2) if avg_price is not None else None,
            "stations_on_route": len(on_route),
            "stations_considered": len(shortlist),
            "corridor_miles": corridor,
            "stop_merge_miles": window,
        },
        "meta": {
            "routing_provider": "OSRM",
            "routing_api_calls": routing_calls,
            "geocoding_api_calls": stats.api_calls,
            "route_cache_hit": route.from_cache,
            "plan_cache_hit": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        },
    }
    if partial:
        error = _infeasible_error(last_error, on_route, req.start_fuel_gallons, range_miles, mpg, route.distance_miles)
        progress = _route_progress(route, end_mile, result["route"]["geometry"])
        result["progress"] = progress
        result["summary"]["fuel_left_at_finish_gallons"] = None
        error.details["partial_plan"] = result
        raise error from last_error
    cache.set(plan_key, result, PLAN_CACHE_SECONDS)
    return result


def _infeasible_error(exc, on_route, start_fuel, range_miles, mpg, total_miles) -> TripInfeasible:
    details = {"gap_start_mile": round(exc.gap_start_mile, 1), "gap_end_mile": round(exc.gap_end_mile, 1)}
    nearest = min((s["mile"] + math.ceil(s["off_route_miles"] * 10) / 10 for s in on_route),
                  default=exc.gap_end_mile)
    if exc.gap_start_mile == 0 and start_fuel is not None and start_fuel * mpg < nearest <= range_miles:
        return TripInfeasible(
            f"Not enough starting fuel. {start_fuel:g} gal covers {start_fuel * mpg:.1f} miles. "
            f"The nearest station or finish requires {nearest:.1f} miles including access.",
            **details,
        )
    if not on_route:
        return TripInfeasible(
            f"The fuel price data has no station between mile 0 and mile {exc.gap_end_mile:.0f} (the destination), "
            f"and the trip is longer than the {range_miles:g}-mile range.",
            **details,
        )
    # gap_start is the last point the truck can reach a pump from; gap_end is the next
    # station (or the destination), which no plan can reach from there.
    # Round once, so the gap shown always equals the difference of the miles shown.
    start, end = round(exc.gap_start_mile), round(exc.gap_end_mile)
    where = "the start" if start == 0 else f"route mile {start}"
    what = "the destination" if exc.gap_end_mile >= total_miles - 0.05 else "the next station in the price data"
    why = (f"more than the {range_miles:g}-mile range" if exc.gap_end_mile - exc.gap_start_mile > range_miles
           else f"beyond the {range_miles:g}-mile range once the detours to the stations are included")
    return TripInfeasible(
        f"No fuel stop is within reach after {where}: {what} is at mile {end}, "
        f"{end - start} route miles away, {why}.",
        **details,
    )


def _route_progress(route, limit, geometry):
    """Insert the exact fuel limit before splitting the simplified map line."""
    lat, lon = (float(np.interp(limit, route.cum_miles, axis)) for axis in route.coords.T)
    progress = {
        "reachable_miles": round(limit, 1),
        "remaining_miles": round(route.distance_miles - limit, 1),
        "latitude": round(lat, 6),
        "longitude": round(lon, 6),
    }
    if geometry is not None:
        marks = route.cum_miles[_geometry_indices(route)]
        i = int(np.searchsorted(marks, limit))
        if marks[i] != limit:
            geometry["coordinates"].insert(i, [progress["longitude"], progress["latitude"]])
        progress["limit_index"] = i
    return progress


def _geometry_indices(route):
    cum = route.cum_miles
    buckets = np.floor(cum / GEOMETRY_STEP_MILES)
    keep = np.flatnonzero(np.diff(buckets, prepend=-1) > 0)
    if keep[-1] != len(cum) - 1:
        keep = np.append(keep, len(cum) - 1)
    return keep


def _geometry(route) -> dict:
    """GeoJSON LineString (lon, lat order), simplified to the original vertices ~1 mile apart."""
    pts = route.coords[_geometry_indices(route)]
    return {"type": "LineString", "coordinates": [[round(lon, 5), round(lat, 5)] for lat, lon in pts.tolist()]}


def _plan_cache_key(start, finish, *options) -> str:
    raw = json.dumps([round(start.lat, 5), round(start.lon, 5), round(finish.lat, 5), round(finish.lon, 5), *options])
    return "plan:v3:" + hashlib.blake2b(raw.encode(), digest_size=16).hexdigest()
