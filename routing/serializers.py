import math

from django.conf import settings
from rest_framework import serializers


class TripRequestSerializer(serializers.Serializer):
    start = serializers.CharField(
        max_length=200,
        help_text="'City, ST', a US street address, or 'lat,lon'. Example: 'Chicago, IL'.",
    )
    finish = serializers.CharField(max_length=200, help_text="Same formats as start.")
    start_fuel_gallons = serializers.FloatField(
        required=False,
        allow_null=True,
        min_value=0,
        help_text="Fuel in the tank at the start. Omit for the minimum feasible starting fuel.",
    )
    range_miles = serializers.FloatField(
        required=False,
        allow_null=True,
        min_value=100,
        max_value=2000,
        help_text="Vehicle range on a full tank, in miles. Default 500. The tank holds range / 10 mpg gallons.",
    )
    corridor_miles = serializers.FloatField(
        required=False,
        allow_null=True,
        min_value=1,
        max_value=50,
        help_text="Max straight-line distance of a station from the route.",
    )
    stop_merge_miles = serializers.FloatField(
        required=False,
        allow_null=True,
        min_value=0,
        max_value=200,
        help_text="Only the cheapest station within this many route miles is a candidate stop. 0 = strict optimum.",
    )
    include_geometry = serializers.BooleanField(required=False, default=True)

    def validate(self, attrs):
        for field, value in attrs.items():
            if isinstance(value, float) and not math.isfinite(value):
                raise serializers.ValidationError({field: "Enter a finite number."})
        cfg = settings.FUEL_PLANNER
        range_miles = attrs.get("range_miles") or cfg["VEHICLE_RANGE_MILES"]
        capacity = range_miles / cfg["VEHICLE_MPG"]
        fuel = attrs.get("start_fuel_gallons")
        if fuel is not None and fuel > capacity:
            raise serializers.ValidationError(
                {"start_fuel_gallons": f"Cannot exceed the tank capacity of {capacity:g} gallons."}
            )
        return attrs


# --- Response shapes ---------------------------------------------------------
# The planner builds plain dicts (fast, cacheable); these serializers document that
# contract in the OpenAPI schema, and a test checks real responses against them.


class LocationSerializer(serializers.Serializer):
    query = serializers.CharField(help_text="The text that was sent.")
    label = serializers.CharField(help_text="Resolved place name.")
    lat = serializers.FloatField()
    lon = serializers.FloatField()
    source = serializers.ChoiceField(choices=["coordinates", "gazetteer", "nominatim"])


class VehicleSerializer(serializers.Serializer):
    range_miles = serializers.FloatField()
    miles_per_gallon = serializers.FloatField()
    tank_capacity_gallons = serializers.FloatField()
    starting_fuel_gallons = serializers.FloatField()
    starting_fuel_assumption = serializers.CharField()


class GeometrySerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=["LineString"])
    coordinates = serializers.ListField(
        child=serializers.ListField(child=serializers.FloatField(), min_length=2, max_length=2),
        help_text="[lon, lat] pairs, about one per mile.",
    )


class RouteSerializer(serializers.Serializer):
    distance_miles = serializers.FloatField()
    estimated_trip_miles = serializers.FloatField(help_text="Base route plus estimated round-trip station access.")
    final_leg_miles = serializers.FloatField()
    duration_hours = serializers.FloatField()
    geometry = GeometrySerializer(allow_null=True, help_text="GeoJSON LineString; null when include_geometry=false.")


class FuelStopSerializer(serializers.Serializer):
    stop_number = serializers.IntegerField()
    station_id = serializers.IntegerField(help_text="OPIS truckstop id from the price file.")
    name = serializers.CharField()
    address = serializers.CharField()
    city = serializers.CharField()
    state = serializers.CharField()
    latitude = serializers.FloatField()
    longitude = serializers.FloatField()
    price_per_gallon = serializers.FloatField()
    mile_marker = serializers.FloatField(help_text="Miles from the start along the route.")
    distance_from_route_miles = serializers.FloatField(help_text="Estimated one-way access to the station town centre.")
    leg_miles = serializers.FloatField(help_text="Miles since the last purchase or start, including access.")
    fuel_on_arrival_gallons = serializers.FloatField()
    gallons_purchased = serializers.FloatField()
    cost = serializers.FloatField()


class SummarySerializer(serializers.Serializer):
    total_fuel_cost_usd = serializers.FloatField(help_text="Money spent at the fuel stops.")
    total_gallons_purchased = serializers.FloatField()
    fuel_used_gallons = serializers.FloatField()
    fuel_left_at_finish_gallons = serializers.FloatField()
    number_of_stops = serializers.IntegerField()
    average_price_per_gallon = serializers.FloatField(allow_null=True)
    starting_fuel_value_usd = serializers.FloatField(
        allow_null=True, help_text="Fuel already in the tank, valued at the average price paid."
    )
    estimated_trip_fuel_cost_usd = serializers.FloatField(allow_null=True, help_text="Fuel consumed at the average purchase price.")
    stations_on_route = serializers.IntegerField()
    stations_considered = serializers.IntegerField()
    corridor_miles = serializers.FloatField()
    stop_merge_miles = serializers.FloatField()


class MetaSerializer(serializers.Serializer):
    routing_provider = serializers.CharField()
    routing_api_calls = serializers.IntegerField(help_text="0 when the route came from the cache, else 1.")
    geocoding_api_calls = serializers.IntegerField()
    route_cache_hit = serializers.BooleanField()
    plan_cache_hit = serializers.BooleanField()
    elapsed_ms = serializers.FloatField()


class FuelRoutePlanSerializer(serializers.Serializer):
    start = LocationSerializer()
    finish = LocationSerializer()
    vehicle = VehicleSerializer()
    route = RouteSerializer()
    fuel_stops = FuelStopSerializer(many=True)
    summary = SummarySerializer()
    meta = MetaSerializer()
    map_url = serializers.URLField(help_text="The same trip on the interactive map page.")


class PlaceSerializer(serializers.Serializer):
    label = serializers.CharField(help_text="'City, ST', ready to send as start or finish.")
    name = serializers.CharField()
    state = serializers.CharField()
    state_name = serializers.CharField()
    lat = serializers.FloatField()
    lon = serializers.FloatField()


class PlaceResultsSerializer(serializers.Serializer):
    results = PlaceSerializer(many=True)


class HealthSerializer(serializers.Serializer):
    status = serializers.CharField()
    fuel_stations = serializers.IntegerField()


class ErrorBodySerializer(serializers.Serializer):
    code = serializers.CharField(help_text="Stable machine-readable code, e.g. trip_infeasible.")
    message = serializers.CharField()
    details = serializers.DictField(required=False)


class ErrorSerializer(serializers.Serializer):
    error = ErrorBodySerializer()
