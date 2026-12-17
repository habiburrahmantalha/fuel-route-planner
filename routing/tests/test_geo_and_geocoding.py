from unittest import mock

import numpy as np
from django.test import SimpleTestCase

from routing.services.exceptions import LocationNotFound, LocationOutsideUSA
from routing.services.geo import cumulative_miles, decode_polyline, haversine_miles
from routing.services.geocoding import GeocodeStats, resolve_location


class GeoTests(SimpleTestCase):
    def test_decode_polyline_reference_example(self):
        # Example from Google's polyline algorithm docs (precision 5).
        pts = decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@", precision=5)
        np.testing.assert_allclose(pts, [[38.5, -120.2], [40.7, -120.95], [43.252, -126.453]])

    def test_haversine_chicago_denver(self):
        self.assertAlmostEqual(float(haversine_miles(41.8781, -87.6298, 39.7392, -104.9903)), 920, delta=5)

    def test_cumulative_miles(self):
        cum = cumulative_miles(np.array([[0.0, 0.0], [0.0, 1.0], [0.0, 2.0]]))
        self.assertAlmostEqual(cum[-1], 2 * 69.09, delta=0.2)


class GeocodingTests(SimpleTestCase):
    def resolve(self, q):
        stats = GeocodeStats()
        return resolve_location(q, stats), stats

    def test_city_state_resolves_offline(self):
        with mock.patch("routing.services.geocoding.get_session") as session:
            for query in ["Chicago, IL", "chicago, illinois", "New York City, NY", "St. Louis, MO", "Denver, CO, USA"]:
                loc, stats = self.resolve(query)
                self.assertEqual(loc.source, "gazetteer", query)
                self.assertEqual(stats.api_calls, 0)
            session.assert_not_called()

    def test_gazetteer_label_drops_census_suffix(self):
        loc, _ = self.resolve("New York City, NY")
        self.assertEqual(loc.label, "New York, NY")

    def test_foreign_region_code_rejected_without_network(self):
        with mock.patch("routing.services.geocoding.get_session") as session:
            with self.assertRaises(LocationOutsideUSA):
                self.resolve("Toronto, ON")
            session.assert_not_called()

    def test_coordinates(self):
        loc, stats = self.resolve("41.8781, -87.6298")
        self.assertEqual((loc.lat, loc.lon, loc.source, stats.api_calls), (41.8781, -87.6298, "coordinates", 0))

    def test_coordinates_outside_usa_rejected(self):
        with self.assertRaises(LocationOutsideUSA):
            self.resolve("51.5072, -0.1276")  # London

    def test_free_text_falls_back_to_nominatim_once_then_cache(self):
        fake = mock.Mock()
        fake.json.return_value = [{"lat": "36.1147", "lon": "-115.1728", "display_name": "Las Vegas Strip",
                                   "address": {"state": "Nevada"}}]
        with mock.patch("routing.services.geocoding.get_session") as session:
            session.return_value.get.return_value = fake
            loc, stats = self.resolve("3600 S Las Vegas Blvd, Las Vegas")
            self.assertEqual((loc.source, stats.api_calls), ("nominatim", 1))
            _, stats2 = self.resolve("3600 S Las Vegas Blvd, Las Vegas")
            self.assertEqual(stats2.api_calls, 0)
            self.assertEqual(session.return_value.get.call_count, 1)

    def test_unknown_place(self):
        fake = mock.Mock()
        fake.json.return_value = []
        with mock.patch("routing.services.geocoding.get_session") as session:
            session.return_value.get.return_value = fake
            with self.assertRaises(LocationNotFound):
                self.resolve("Nowhereville Zzzq")

    def test_boundaries_without_remote_geocoding(self):
        with mock.patch("routing.services.geocoding.get_session") as session:
            for point in ("43.6532,-79.3832", "49.2827,-123.1207", "19.4326,-99.1332", "32.5149,-117.0382"):
                with self.subTest(point=point), self.assertRaises(LocationOutsideUSA):
                    self.resolve(point)
            for point in ("61.2181,-149.9003", "21.3069,-157.8583", "38.9072,-77.0369", "32.7157,-117.1611"):
                self.assertEqual(self.resolve(point)[0].source, "coordinates")
            session.assert_not_called()
