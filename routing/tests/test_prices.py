import csv
from decimal import Decimal

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from routing.models import FuelStation


class OriginalPriceTests(TestCase):
    def test_migration_and_reload_use_original_prices(self):
        lowest = {}
        with settings.FUEL_PLANNER["PRICES_CSV"].open(newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                key = int(row["OPIS Truckstop ID"])
                lowest[key] = min(lowest.get(key, Decimal("Infinity")), Decimal(row["Retail Price"]))

        def check_prices():
            saved = dict(FuelStation.objects.values_list("opis_id", "price"))
            self.assertEqual(len(saved), 6621)
            self.assertEqual(saved[7], Decimal("3.00733333"))
            self.assertEqual(saved, {key: lowest[key] for key in saved})

        check_prices()
        call_command("load_fuel_stations", stdout=None)
        check_prices()
