"""End-to-end API tests with the routing provider stubbed (real station data from the migration)."""

from unittest import mock

import numpy as np
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from routing.services.stations import reset_station_index

# Interstate-ish waypoints Chicago -> Denver (I-80 / I-76), densified into a polyline.
WAYPOINTS = [
    (41.8781, -87.6298), (41.5236, -90.5776), (41.6611, -91.5302), (41.5868, -93.6250),
    (41.2565, -95.9345), (40.8136, -96.7026), (40.6994, -99.0815), (41.1239, -100.7654),
    (41.1400, -102.9800), (40.9800, -102.2600), (40.2500, -103.8000), (39.7392, -104.9903),
]


def encode_polyline(points, precision=6):
    factor, out, prev = 10**precision, [], (0, 0)
    for lat, lon in points:
        cur = (round(lat * factor), round(lon * factor))
        for v in (cur[0] - prev[0], cur[1] - prev[1]):
            v = ~(v << 1) if v < 0 else v << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        prev = cur
    return "".join(out)


def densify(points, per_segment=60):
    pts = []
    for (a, b) in zip(points, points[1:], strict=False):
        for t in np.linspace(0, 1, per_segment, endpoint=False):
            pts.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    pts.append(points[-1])
    return pts


FAKE_ROUTE = {"geometry": encode_polyline(densify(WAYPOINTS), precision=5), "distance_m": 1_620_000.0, "duration_s": 54_000.0}


class FuelRouteApiTests(TestCase):
    url = reverse("fuel-route")

    def setUp(self):
        cache.clear()
        reset_station_index()
        patcher = mock.patch("routing.services.routing._fetch_osrm", return_value=FAKE_ROUTE)
        self.fetch = patcher.start()
        self.addCleanup(patcher.stop)

    def test_plan_is_consistent(self):
        resp = self.client.get(self.url, {"start": "Chicago, IL", "finish": "Denver, CO"})
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()

        self.assertEqual(data["meta"]["routing_api_calls"], 1)
        self.assertEqual(data["meta"]["geocoding_api_calls"], 0)
        self.assertEqual(data["route"]["geometry"]["type"], "LineString")
        self.assertGreaterEqual(data["summary"]["number_of_stops"], 2)
        self.assertIn("/map/?", data["map_url"])

        # Fuel accounting: start + bought - left == used, and cost == sum of stops.
        s, v = data["summary"], data["vehicle"]
        self.assertAlmostEqual(v["starting_fuel_gallons"] + s["total_gallons_purchased"]
                               - s["fuel_left_at_finish_gallons"], s["fuel_used_gallons"], delta=0.05)
        self.assertAlmostEqual(sum(x["cost"] for x in data["fuel_stops"]), s["total_fuel_cost_usd"], delta=0.05)

        # No leg between consecutive stops is longer than the 500-mile range.
        marks = [0.0] + [x["mile_marker"] for x in data["fuel_stops"]] + [data["route"]["distance_miles"]]
        self.assertTrue(all(b - a <= 500.5 for a, b in zip(marks, marks[1:], strict=False)), marks)

    def test_second_call_uses_cache_and_post_works(self):
        self.client.get(self.url, {"start": "Chicago, IL", "finish": "Denver, CO"})
        resp = self.client.post(self.url, {"start": "Chicago, IL", "finish": "Denver, CO"}, content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["meta"]["routing_api_calls"], 0)
        self.assertTrue(resp.json()["meta"]["plan_cache_hit"])
        self.assertEqual(self.fetch.call_count, 1)

    def test_full_tank_buys_less(self):
        empty = self.client.get(self.url, {"start": "Chicago, IL", "finish": "Denver, CO"}).json()
        full = self.client.get(self.url, {"start": "Chicago, IL", "finish": "Denver, CO", "start_fuel_gallons": 50}).json()
        self.assertLess(full["summary"]["total_gallons_purchased"], empty["summary"]["total_gallons_purchased"])

    def test_validation_errors(self):
        resp = self.client.get(self.url, {"start": "Chicago, IL"})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"]["code"], "invalid_request")
        resp = self.client.get(self.url, {"start": "Chicago, IL", "finish": "Denver, CO", "start_fuel_gallons": 80})
        self.assertEqual(resp.status_code, 400)

    def test_outside_usa(self):
        resp = self.client.get(self.url, {"start": "48.8566,2.3522", "finish": "Denver, CO"})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"]["code"], "location_outside_usa")
        self.fetch.assert_not_called()

    def test_map_page_renders(self):
        resp = self.client.get(reverse("route-map"), {"start": "Chicago, IL", "finish": "Denver, CO"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="plan-data"')
        self.assertContains(resp, "Fuel purchases")

    def test_health(self):
        self.assertEqual(self.client.get(reverse("health")).json()["fuel_stations"], 6621)


class PlaceSuggestTests(TestCase):
    url = reverse("place-suggest")

    def test_suggests_cities_offline(self):
        data = self.client.get(self.url, {"q": "chi"}).json()["results"]
        self.assertEqual(data[0]["label"], "Chicago, IL")
        self.assertEqual(data[0]["state_name"], "Illinois")

    def test_state_filter_and_ranking(self):
        labels = [r["label"] for r in self.client.get(self.url, {"q": "springfield, il"}).json()["results"]]
        self.assertEqual(labels[0], "Springfield, IL")
        self.assertTrue(all(lbl.endswith(", IL") for lbl in labels))
        self.assertEqual(self.client.get(self.url, {"q": "kansas"}).json()["results"][0]["label"], "Kansas City, MO")
        self.assertEqual(self.client.get(self.url, {"q": "aus"}).json()["results"][0]["label"], "Austin, TX")

    def test_short_or_coordinate_queries_return_nothing(self):
        for q in ["", "c", "41.8,-87.6"]:
            self.assertEqual(self.client.get(self.url, {"q": q}).json()["results"], [])

    def test_limit(self):
        self.assertEqual(len(self.client.get(self.url, {"q": "spr", "limit": 3}).json()["results"]), 3)


class MapPageTests(TestCase):
    def setUp(self):
        cache.clear()
        patcher = mock.patch("routing.services.routing._fetch_osrm", return_value=FAKE_ROUTE)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_blank_optional_field_is_ignored(self):
        resp = self.client.get(reverse("route-map"), {"start": "Chicago, IL", "finish": "Denver, CO", "start_fuel_gallons": ""})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Fuel purchases")
        self.assertContains(resp, 'role="combobox"', count=2)

    def test_friendly_error(self):
        resp = self.client.get(reverse("route-map"), {"start": "Toronto, ON", "finish": "Denver, CO"})
        self.assertEqual(resp.status_code, 400)
        self.assertContains(resp, "That location is outside the USA", status_code=400)

    def test_empty_state_shows_examples(self):
        self.assertContains(self.client.get(reverse("route-map")), "Try a route")


class EdgeCaseTests(TestCase):
    url = reverse("fuel-route")

    def setUp(self):
        cache.clear()
        patcher = mock.patch("routing.services.routing._fetch_osrm", return_value=FAKE_ROUTE)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_starting_fuel_value_is_reported(self):
        s = self.client.get(self.url, {"start": "Chicago, IL", "finish": "Denver, CO", "start_fuel_gallons": 50}).json()
        self.assertAlmostEqual(s["summary"]["starting_fuel_value_usd"],
                               50 * s["summary"]["average_price_per_gallon"], delta=0.05)

    def test_empty_tank_keeps_stop_merging(self):
        # 1 gal reaches only the station at mile ~3, which 50-mile thinning drops. The planner must
        # narrow the window rather than fall back to every station (which brings back micro-stops).
        strict = self.client.get(self.url, {"start": "Chicago, IL", "finish": "Denver, CO", "stop_merge_miles": 0,
                                            "start_fuel_gallons": 1}).json()
        low = self.client.get(self.url, {"stop_merge_miles": 50, "start": "Chicago, IL", "finish": "Denver, CO", "start_fuel_gallons": 1}).json()
        self.assertLessEqual(low["fuel_stops"][0]["mile_marker"], 10)
        self.assertLessEqual(low["summary"]["number_of_stops"], strict["summary"]["number_of_stops"])

    def test_not_enough_starting_fuel_message(self):
        with mock.patch("routing.services.stations.StationIndex.along_route",
                        return_value=[{"pk": 1, "mile": 120.0, "off_route_miles": 1.0, "price": 3.0}]):
            resp = self.client.get(self.url, {"start": "Chicago, IL", "finish": "Denver, CO", "start_fuel_gallons": 5})
        self.assertEqual(resp.status_code, 422)
        self.assertIn("Not enough starting fuel", resp.json()["error"]["message"])

    def test_gap_in_station_data_message(self):
        with mock.patch("routing.services.stations.StationIndex.along_route", return_value=[]):
            resp = self.client.get(self.url, {"start": "Chicago, IL", "finish": "Denver, CO"})
        self.assertEqual(resp.status_code, 422)
        self.assertIn("no station between mile 0", resp.json()["error"]["message"])


class VehicleRangeTests(TestCase):
    url = reverse("fuel-route")
    trip = {"start": "Chicago, IL", "finish": "Denver, CO", "include_geometry": "false"}

    def setUp(self):
        cache.clear()
        patcher = mock.patch("routing.services.routing._fetch_osrm", return_value=FAKE_ROUTE)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_shorter_range_means_shorter_legs_and_smaller_tank(self):
        data = self.client.get(self.url, self.trip | {"range_miles": 300}).json()
        self.assertEqual(data["vehicle"]["range_miles"], 300)
        self.assertEqual(data["vehicle"]["tank_capacity_gallons"], 30)
        marks = [0.0] + [x["mile_marker"] for x in data["fuel_stops"]] + [data["route"]["distance_miles"]]
        self.assertTrue(all(b - a <= 300.5 for a, b in zip(marks, marks[1:], strict=False)), marks)
        self.assertTrue(all(x["fuel_on_arrival_gallons"] + x["gallons_purchased"] <= 30.01 for x in data["fuel_stops"]))
        default = self.client.get(self.url, self.trip).json()
        self.assertGreater(data["summary"]["number_of_stops"], default["summary"]["number_of_stops"])

    def test_start_fuel_is_checked_against_the_requested_tank(self):
        resp = self.client.get(self.url, self.trip | {"range_miles": 300, "start_fuel_gallons": 50})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("30 gallons", resp.json()["error"]["details"]["start_fuel_gallons"][0])
        ok = self.client.get(self.url, self.trip | {"range_miles": 800, "start_fuel_gallons": 80})
        self.assertEqual(ok.status_code, 200)

    def test_range_bounds(self):
        for bad in (50, 5000, "abc"):
            resp = self.client.get(self.url, self.trip | {"range_miles": bad})
            self.assertEqual(resp.status_code, 400, bad)
            self.assertIn("range_miles", resp.json()["error"]["details"])

    def test_fuel_left_at_finish_when_start_fuel_covers_the_trip(self):
        data = self.client.get(self.url, self.trip | {"range_miles": 2000, "start_fuel_gallons": 200}).json()
        used = data["route"]["distance_miles"] / 10
        self.assertEqual(data["fuel_stops"], [])
        self.assertAlmostEqual(data["summary"]["fuel_left_at_finish_gallons"], 200 - used, delta=0.05)

    def test_map_page_tank_presets_follow_the_range(self):
        page = self.client.get(reverse("route-map"), self.trip | {"range_miles": 300})
        self.assertContains(page, "300 mi range")
        for gallons in ("7.5", "15", "30"):
            self.assertContains(page, f'value="{gallons}"')

    def test_default_considers_all_stations_and_charges_access_on_both_sides(self):
        data = self.client.get(self.url, self.trip).json()
        summary, route = data["summary"], data["route"]
        self.assertEqual(summary["stations_considered"], summary["stations_on_route"])
        self.assertEqual(summary["stop_merge_miles"], 0)
        self.assertEqual(round(sum(s["cost"] for s in data["fuel_stops"]), 2), summary["total_fuel_cost_usd"])
        detours = sum(s["distance_from_route_miles"] for s in data["fuel_stops"])
        self.assertGreater(detours, 0)
        self.assertAlmostEqual(route["estimated_trip_miles"], route["distance_miles"] + 2 * detours)
        self.assertAlmostEqual(summary["fuel_used_gallons"], route["estimated_trip_miles"] / 10, delta=.01)
        fuel = data["vehicle"]["starting_fuel_gallons"]
        for s in data["fuel_stops"]:
            self.assertAlmostEqual(fuel - s["leg_miles"] / 10, s["fuel_on_arrival_gallons"], delta=.011)
            fuel = s["fuel_on_arrival_gallons"] + s["gallons_purchased"]
        self.assertAlmostEqual(fuel - route["final_leg_miles"] / 10, summary["fuel_left_at_finish_gallons"], delta=.011)
        merged = self.client.get(self.url, self.trip | {"stop_merge_miles": 50}).json()
        self.assertEqual(merged["vehicle"], data["vehicle"])

    def test_no_purchase_has_no_average_or_estimated_dollar_value(self):
        params = self.trip | {"range_miles": 2000, "start_fuel_gallons": 200}
        summary = self.client.get(self.url, params).json()["summary"]
        self.assertIsNone(summary["estimated_trip_fuel_cost_usd"])
        self.assertIsNone(summary["average_price_per_gallon"])
        page = self.client.get(reverse("route-map"), params)
        self.assertContains(page, "Your starting fuel covers this trip.")
        self.assertNotContains(page, "$/gal")

    def test_invalid_coordinates_and_nonfinite_fuel(self):
        for params in ({"finish": "43.6532,-79.3832"}, {"start_fuel_gallons": "NaN"}):
            self.assertEqual(self.client.get(self.url, self.trip | params).status_code, 400)

    def test_map_edit_preserves_custom_api_options(self):
        params = self.trip | {"start_fuel_gallons": 31.25, "corridor_miles": 8, "stop_merge_miles": 25}
        data = self.client.get(self.url, params).json()
        page = self.client.get(data["map_url"])
        self.assertContains(page, 'name="corridor_miles" value="8"')
        self.assertContains(page, 'name="stop_merge_miles" value="25"')
        self.assertContains(page, 'value="31.25" data-fraction="" data-hint="31.25 gal from trip link" checked')
        self.assertContains(page, 'aria-controls="plan-form"')
        self.assertContains(page, 'aria-controls="stops"')
        self.assertContains(page, 'aria-controls="map-panel"')
        self.assertContains(page, 'class="stop-card"', count=data["summary"]["number_of_stops"])

    @mock.patch("routing.services.stations.StationIndex.along_route", return_value=[])
    def test_partial_trip_splits_geometry_and_map_reuses_route(self, _stations):
        params = {"start": "Chicago, IL", "finish": "Denver, CO", "start_fuel_gallons": 12.5}
        with mock.patch("routing.services.routing._fetch_osrm", return_value=FAKE_ROUTE) as route:
            response = self.client.get(self.url, params)
            self.assertEqual(response.status_code, 422)
            details = response.json()["error"]["details"]
            partial = details["partial_plan"]
            progress = partial["progress"]
            self.assertEqual(progress["reachable_miles"], 125)
            self.assertAlmostEqual(progress["remaining_miles"] + 125, partial["route"]["distance_miles"])
            point = partial["route"]["geometry"]["coordinates"][progress["limit_index"]]
            self.assertEqual(point, [progress["longitude"], progress["latitude"]])
            page = self.client.get(details["map_url"])
            self.assertContains(page, "Destination out of range")
            self.assertContains(page, "125.0 mi")
            self.assertNotContains(page, "Your starting fuel covers this trip.")
            self.assertEqual(route.call_count, 1)

    @mock.patch("routing.services.stations.StationIndex.along_route", return_value=[])
    def test_zero_fuel_draws_whole_route_as_remaining(self, _stations):
        response = self.client.get(self.url, self.trip | {"start_fuel_gallons": 0})
        partial = response.json()["error"]["details"]["partial_plan"]
        self.assertIsNone(partial["route"]["geometry"])
        self.assertEqual(partial["progress"]["reachable_miles"], 0)
        self.assertEqual(partial["progress"]["remaining_miles"], partial["route"]["distance_miles"])
        self.assertNotIn("limit_index", partial["progress"])

    def test_partial_range_includes_refueling_and_round_trip_detours(self):
        from routing.models import FuelStation
        pk = FuelStation.objects.first().pk
        station = {"pk": pk, "mile": 90, "off_route_miles": 5, "price": 3}
        unreachable = {"pk": pk, "mile": 580, "off_route_miles": 6, "price": 2}
        with mock.patch("routing.services.stations.StationIndex.along_route", return_value=[station, unreachable]):
            response = self.client.get(self.url, self.trip | {"start_fuel_gallons": 10})
        self.assertEqual(response.status_code, 422)
        partial = response.json()["error"]["details"]["partial_plan"]
        self.assertEqual(partial["progress"]["reachable_miles"], 585)
        self.assertEqual(partial["route"]["estimated_trip_miles"], 595)
        self.assertEqual(partial["summary"]["number_of_stops"], 1)
        self.assertEqual(partial["summary"]["total_fuel_cost_usd"], 148.5)
        self.assertIsNone(partial["summary"]["fuel_left_at_finish_gallons"])


class InfeasibleMessageTests(TestCase):
    url = reverse("fuel-route")
    trip = {"start": "Chicago, IL", "finish": "Denver, CO", "include_geometry": "false"}

    def setUp(self):
        cache.clear()
        patcher = mock.patch("routing.services.routing._fetch_osrm", return_value=FAKE_ROUTE)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _message(self, stations, **params):
        with mock.patch("routing.services.stations.StationIndex.along_route", return_value=stations):
            resp = self.client.get(self.url, self.trip | params)
        self.assertEqual(resp.status_code, 422)
        return resp.json()["error"]["message"]

    def test_names_the_uncovered_stretch_from_the_start(self):
        from routing.models import FuelStation
        far = {"pk": FuelStation.objects.first().pk, "mile": 550.5, "off_route_miles": 1, "price": 3}
        message = self._message([far])
        self.assertIn("after the start", message)
        self.assertIn("the next station in the price data is at mile 550", message)
        self.assertIn("more than the 500-mile range", message)

    def test_names_the_destination_when_it_is_the_unreachable_point(self):
        from routing.models import FuelStation
        pk = FuelStation.objects.first().pk
        message = self._message([{"pk": pk, "mile": 100, "off_route_miles": 0, "price": 3}])
        self.assertIn("after route mile 100", message)
        self.assertIn("the destination is at mile", message)

    def test_detours_can_be_the_reason(self):
        from routing.models import FuelStation
        pk = FuelStation.objects.first().pk
        stations = [{"pk": pk, "mile": 300, "off_route_miles": 0, "price": 3},
                    {"pk": pk, "mile": 798, "off_route_miles": 5, "price": 3}]
        message = self._message(stations, range_miles=500)
        self.assertIn("once the detours to the stations are included", message)
