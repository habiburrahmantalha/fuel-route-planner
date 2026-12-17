import math
from collections.abc import Mapping
from urllib.parse import urlencode

from django.conf import settings
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, extend_schema
from rest_framework.exceptions import ParseError
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import FuelStation
from .serializers import (
    ErrorSerializer,
    FuelRoutePlanSerializer,
    HealthSerializer,
    PlaceResultsSerializer,
    TripRequestSerializer,
)
from .services.exceptions import PlannerError, TripInfeasible
from .services.geocoding import PlaceSuggester
from .services.planner import TripRequest, plan_trip
from .throttles import PlacesRateThrottle, PlannerRateThrottle

MAP_PARAMS = ("start", "finish", "start_fuel_gallons", "range_miles", "corridor_miles", "stop_merge_miles")

# Friendly headings for the map page; the API keeps the stable machine codes.
ERROR_TITLES = {
    "invalid_request": "Some details need fixing",
    "location_not_found": "We couldn't find that place",
    "location_outside_usa": "That location is outside the USA",
    "route_not_found": "There's no drivable route between these places",
    "trip_infeasible": "No fuel stations in range on part of this route",
    "upstream_unavailable": "The routing service is busy",
    "rate_limited": "Too many routes in a short time",
}

PLAN_ERRORS = {
    400: ErrorSerializer, 404: ErrorSerializer, 422: ErrorSerializer, 429: ErrorSerializer, 502: ErrorSerializer,
}


def _without_blanks(data) -> dict:
    """Empty optional fields (e.g. an untouched form input) mean 'not provided', not 'invalid'."""
    return {k: v for k, v in data.items() if v not in (None, "")}


def _validated_trip(data) -> TripRequest:
    if not isinstance(data, Mapping):
        raise ParseError("Expected a JSON object.")
    serializer = TripRequestSerializer(data=_without_blanks(data))
    serializer.is_valid(raise_exception=True)
    return TripRequest(**serializer.validated_data)


class FuelRouteView(APIView):
    """Plan the cheapest fuel stops between two US locations.

    GET  /api/v1/fuel-route/?start=Chicago, IL&finish=Denver, CO
    POST /api/v1/fuel-route/  {"start": "Chicago, IL", "finish": "Denver, CO"}

    Errors (validation, planner, rate limit) are rendered by routing.api_errors.
    """

    throttle_classes = [PlannerRateThrottle]

    @extend_schema(
        summary="Plan the cheapest fuel stops (query string)",
        parameters=[TripRequestSerializer],
        responses={200: FuelRoutePlanSerializer, **PLAN_ERRORS},
        tags=["fuel-route"],
    )
    def get(self, request):
        return self._respond(request, request.query_params)

    @extend_schema(
        summary="Plan the cheapest fuel stops (JSON body)",
        request=TripRequestSerializer,
        responses={200: FuelRoutePlanSerializer, **PLAN_ERRORS},
        examples=[
            OpenApiExample(
                "Chicago to Denver",
                value={"start": "Chicago, IL", "finish": "Denver, CO", "include_geometry": False},
                request_only=True,
            ),
            OpenApiExample(
                "San Francisco to Portland",
                value={
                    "start": "San Francisco, CA",
                    "finish": "Portland, OR",
                    "start_fuel_gallons": 50,
                    "include_geometry": False,
                },
                request_only=True,
            ),
        ],
        tags=["fuel-route"],
    )
    def post(self, request):
        return self._respond(request, request.data)

    def _respond(self, request, data):
        trip = _validated_trip(data)
        map_params = {k: data[k] for k in MAP_PARAMS if data.get(k) not in (None, "")}
        map_url = request.build_absolute_uri(reverse("route-map")) + "?" + urlencode(map_params)
        try:
            result = plan_trip(trip)
        except TripInfeasible as exc:
            exc.details["map_url"] = map_url
            raise
        result["map_url"] = map_url
        return Response(result)


class PlaceSuggestView(APIView):
    """Type-ahead for the start/finish fields (offline, sub-millisecond)."""

    throttle_classes = [PlacesRateThrottle]

    @extend_schema(
        summary="Suggest US cities for a start/finish field",
        parameters=[
            OpenApiParameter("q", OpenApiTypes.STR, description="What the user typed, e.g. 'chi' or 'springfield, il'."),
            OpenApiParameter("limit", OpenApiTypes.INT, description="1-15, default 8."),
        ],
        responses={200: PlaceResultsSerializer, 429: ErrorSerializer},
        tags=["places"],
    )
    def get(self, request):
        try:
            limit = max(1, min(int(request.query_params.get("limit", 8)), 15))
        except ValueError:
            limit = 8
        results = PlaceSuggester.get().suggest(request.query_params.get("q", ""), limit)
        return Response({"results": results}, headers={"Cache-Control": "public, max-age=86400"})


class HealthView(APIView):
    @extend_schema(summary="Liveness and data check", responses={200: HealthSerializer}, tags=["ops"])
    def get(self, request):
        return Response({"status": "ok", "fuel_stations": FuelStation.objects.count()})


def _plan_for_page(request, data) -> tuple[dict | None, dict | None, int]:
    """Planner call for the HTML page: same validation and rate limit as the API. Returns (result, error, status)."""
    throttle = PlannerRateThrottle()
    if not throttle.allow_request(request, None):
        wait = math.ceil(throttle.wait() or 1)
        return None, {"code": "rate_limited", "message": f"Please wait {wait} seconds before planning another route.",
                      "details": {"retry_after_seconds": wait}}, 429
    serializer = TripRequestSerializer(data=data)
    if not serializer.is_valid():
        return None, {"code": "invalid_request", "message": "Invalid parameters.", "details": serializer.errors}, 400
    try:
        return plan_trip(TripRequest(**serializer.validated_data)), None, 200
    except TripInfeasible as exc:
        # A route exists, even though there is no complete fuel plan.
        return exc.details["partial_plan"], None, 200
    except PlannerError as exc:
        return None, exc.as_dict(), exc.status_code


@require_GET
def route_map(request):
    """HTML map (Leaflet) of the route and the chosen fuel stops.

    Re-uses the planner, so it is served from the cache when the API was just called.
    """
    query = _without_blanks(request.GET.dict())
    cfg = settings.FUEL_PLANNER
    range_miles = _as_float(query.get("range_miles")) or cfg["VEHICLE_RANGE_MILES"]
    context = {
        "query": query,
        "mpg": cfg["VEHICLE_MPG"],
        "default_range": cfg["VEHICLE_RANGE_MILES"],
        "range_miles": range_miles,
        "tank_options": _tank_options(query.get("start_fuel_gallons"), range_miles / cfg["VEHICLE_MPG"]),
    }
    if not (query.get("start") and query.get("finish")):
        return render(request, "routing/map.html", context)

    result, error, http_status = _plan_for_page(request, query | {"include_geometry": True})
    if error:
        error["title"] = ERROR_TITLES.get(error["code"], "Something went wrong")
        error["fields"] = error.get("details", {}) if error["code"] == "invalid_request" else {}
    api_params = {k: query[k] for k in MAP_PARAMS if k in query} | {"include_geometry": "false"}
    context.update(
        plan=result,
        view=_view_model(result) if result else None,
        error=error,
        api_url=reverse("fuel-route") + "?" + urlencode(api_params),
    )
    return render(request, "routing/map.html", context, status=http_status)


def _as_float(value) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _tank_options(selected, capacity: float) -> list[dict]:
    """Auto / ¼ / ½ / Full, in gallons of the current tank (which depends on the range)."""
    chosen = _as_float(selected)
    options = [{"fraction": "", "label": "Auto", "value": "", "hint": "Minimum fuel needed to start",
                "checked": chosen is None}]
    for fraction, label in ((0.25, "¼"), (0.5, "½"), (1.0, "Full")):
        gallons = round(capacity * fraction, 2)
        options.append({"fraction": fraction, "label": label, "value": f"{gallons:g}", "hint": f"{gallons:g} gal",
                        "checked": chosen is not None and chosen == gallons})
    if chosen is not None and not any(o["checked"] for o in options):  # e.g. an API link with 30 gal
        options.append({"fraction": "", "label": "Custom", "value": str(chosen),
                        "hint": f"{chosen:g} gal from trip link", "checked": True})
    return options


def _view_model(plan: dict) -> dict:
    """Presentation-only extras for the template: leg distances and why each purchase was made."""
    capacity = plan["vehicle"]["tank_capacity_gallons"]
    stops = plan["fuel_stops"]
    cheapest = min((s["price_per_gallon"] for s in stops), default=None)
    rows = []
    for i, s in enumerate(stops):
        after = s["fuel_on_arrival_gallons"] + s["gallons_purchased"]
        nxt = stops[i + 1] if i + 1 < len(stops) else None
        if after >= capacity - 0.05:
            reason = "Fill the tank for the remaining fuel plan"
        elif nxt is None:
            reason = "Just enough to reach the fuel limit" if plan.get("progress") else "Just enough to reach the finish"
        elif nxt["price_per_gallon"] < s["price_per_gallon"]:
            reason = f"Just enough to reach a cheaper station ({nxt['city']}, ${nxt['price_per_gallon']:.3f})"
        else:
            reason = "Just enough to reach the next stop"
        rows.append(s | {
            "arrival_pct": round(100 * s["fuel_on_arrival_gallons"] / capacity, 1),
            "bought_pct": round(100 * s["gallons_purchased"] / capacity, 1),
            "fuel_after": after,
            "reason": reason,
            "is_cheapest": s["price_per_gallon"] == cheapest,
        })
    hours = plan["route"]["duration_hours"]
    return {
        "stops": rows,
        "final_leg_miles": plan["route"]["final_leg_miles"],
        "duration": f"{int(hours)}h {round((hours % 1) * 60):02d}m",
    }
