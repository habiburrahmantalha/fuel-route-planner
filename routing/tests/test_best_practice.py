"""Error envelope, rate limiting, OpenAPI schema, response contract and settings hardening."""

import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from routing.serializers import FuelRoutePlanSerializer
from routing.services.http import RateGate
from routing.tests.test_api import FAKE_ROUTE
from routing.throttles import PlannerRateThrottle

BASE_DIR = Path(__file__).resolve().parents[2]


class StubbedRoutingTestCase(TestCase):
    url = reverse("fuel-route")

    def setUp(self):
        cache.clear()
        patcher = mock.patch("routing.services.routing._fetch_osrm", return_value=FAKE_ROUTE)
        patcher.start()
        self.addCleanup(patcher.stop)


class ErrorEnvelopeTests(StubbedRoutingTestCase):
    def assertError(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.content)
        body = resp.json()
        self.assertEqual(set(body), {"error"})
        self.assertEqual(body["error"]["code"], code)
        self.assertTrue(body["error"]["message"])

    def test_malformed_json(self):
        resp = self.client.post(self.url, "{bad json", content_type="application/json")
        self.assertError(resp, 400, "malformed_request")

    def test_json_array_body(self):
        resp = self.client.post(self.url, "[1, 2]", content_type="application/json")
        self.assertError(resp, 400, "malformed_request")

    def test_method_not_allowed(self):
        self.assertError(self.client.delete(self.url), 405, "method_not_allowed")

    def test_validation_error(self):
        resp = self.client.post(self.url, {}, content_type="application/json")
        self.assertError(resp, 400, "invalid_request")
        self.assertIn("start", resp.json()["error"]["details"])

    def test_unexpected_error_is_logged_not_leaked(self):
        with mock.patch("routing.views.plan_trip", side_effect=RuntimeError("secret internals")), \
                self.assertLogs("routing", "ERROR"):
            resp = self.client.get(self.url, {"start": "Chicago, IL", "finish": "Denver, CO"})
        self.assertError(resp, 500, "internal_error")
        self.assertNotIn("secret internals", resp.content.decode())


class RateLimitTests(StubbedRoutingTestCase):
    def test_planner_is_rate_limited_per_client(self):
        params = {"start": "Chicago, IL", "finish": "Denver, CO", "include_geometry": "false"}
        with mock.patch.object(PlannerRateThrottle, "rate", "2/min", create=True):
            codes = [self.client.get(self.url, params).status_code for _ in range(3)]
            resp = self.client.get(self.url, params)
            page = self.client.get(reverse("route-map"), params)
        self.assertEqual(codes, [200, 200, 429])
        self.assertEqual(resp.json()["error"]["code"], "rate_limited")
        self.assertIn("Retry-After", resp.headers)
        self.assertEqual(page.status_code, 429)  # the map page shares the planner's budget
        self.assertContains(page, "Too many routes", status_code=429)

    def test_spoofed_forwarded_for_does_not_reset_the_limit(self):
        params = {"start": "Chicago, IL", "finish": "Denver, CO", "include_geometry": "false"}
        with mock.patch.object(PlannerRateThrottle, "rate", "1/min", create=True):
            self.client.get(self.url, params)
            resp = self.client.get(self.url, params, HTTP_X_FORWARDED_FOR="203.0.113.9")
        self.assertEqual(resp.status_code, 429)

    def test_upstream_rate_gate_spaces_calls(self):
        gate = RateGate(0.05)
        t0 = time.monotonic()
        for _ in range(3):
            gate.wait()
        self.assertGreaterEqual(time.monotonic() - t0, 0.1)


class SchemaTests(StubbedRoutingTestCase):
    def test_schema_is_valid_without_warnings(self):
        call_command("spectacular", "--validate", "--fail-on-warn", "--file", os.devnull)

    def test_docs_and_schema_are_served(self):
        self.assertEqual(self.client.get(reverse("api-docs")).status_code, 200)
        schema = self.client.get(reverse("schema"), HTTP_ACCEPT="application/json").json()
        self.assertIn("/api/v1/fuel-route/", schema["paths"])

    def test_swagger_trip_examples(self):
        schema = self.client.get(reverse("schema"), HTTP_ACCEPT="application/json").json()
        body = schema["paths"]["/api/v1/fuel-route/"]["post"]["requestBody"]
        examples = body["content"]["application/json"]["examples"]
        self.assertEqual([example["value"] for example in examples.values()], [
            {"start": "Chicago, IL", "finish": "Denver, CO", "include_geometry": False},
            {"start": "San Francisco, CA", "finish": "Portland, OR",
             "start_fuel_gallons": 50, "include_geometry": False},
        ])

    def test_response_matches_documented_contract(self):
        data = self.client.get(self.url, {"start": "Chicago, IL", "finish": "Denver, CO"}, HTTP_HOST="localhost").json()
        serializer = FuelRoutePlanSerializer(data=data)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        documented = set(FuelRoutePlanSerializer().fields)
        self.assertEqual(set(data), documented)
        for section in ("summary", "meta", "vehicle", "route"):
            self.assertEqual(set(data[section]), set(FuelRoutePlanSerializer().fields[section].fields), section)


class SettingsHardeningTests(TestCase):
    def _settings_with(self, **env):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("DJANGO_")}
        code = "import django, os; os.environ['DJANGO_SETTINGS_MODULE']='config.settings'; django.setup()"
        return subprocess.run([sys.executable, "-c", code], cwd=BASE_DIR, env=clean | env,  # noqa: S603
                              capture_output=True, text=True, timeout=60)

    def test_production_requires_secret_key(self):
        result = self._settings_with(DJANGO_DEBUG="false")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DJANGO_SECRET_KEY", result.stderr)

    def test_production_deploy_check_is_clean(self):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("DJANGO_")}
        env = clean | {"DJANGO_DEBUG": "false", "DJANGO_SECRET_KEY": "x" * 60 + "-not-a-real-key-$%^&*()"}
        result = subprocess.run([sys.executable, "manage.py", "check", "--deploy", "--fail-level", "WARNING"],
                                cwd=BASE_DIR, env=env, capture_output=True, text=True, timeout=60)  # noqa: S603
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class StaticFilesTests(TestCase):
    """Tests run with DEBUG off, like production: the map page's assets must still be served."""

    def test_map_assets_are_served_without_debug(self):
        for name in ("planner.css", "planner.js", "map.js"):
            resp = self.client.get(f"/static/routing/{name}")
            self.assertEqual(resp.status_code, 200, name)
            resp.close()


class ShorelineToleranceTests(TestCase):
    def test_piers_and_harbours_are_in_the_usa(self):
        from routing.services.geo import COORDINATE_TOLERANCE_MILES, in_usa_bounds

        for name, (lat, lon) in {"SF Ferry Building": (37.7955, -122.3937), "Santa Monica Pier": (34.0094, -118.4973),
                                 "Navy Pier": (41.8917, -87.6086)}.items():
            self.assertFalse(in_usa_bounds(lat, lon), f"{name} should be off the generalised outline")
            self.assertTrue(in_usa_bounds(lat, lon, COORDINATE_TOLERANCE_MILES), name)

    def test_border_cities_stay_outside(self):
        from routing.services.geo import COORDINATE_TOLERANCE_MILES, in_usa_bounds

        for name, (lat, lon) in {"Windsor riverfront": (42.3205, -83.0412), "Point Edward": (42.9990, -82.4180),
                                 "Ciudad Juarez": (31.7400, -106.4850), "Tijuana": (32.5149, -117.0382)}.items():
            self.assertFalse(in_usa_bounds(lat, lon, COORDINATE_TOLERANCE_MILES), name)
