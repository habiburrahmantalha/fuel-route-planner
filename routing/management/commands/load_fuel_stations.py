from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from routing.loader import load_stations
from routing.models import FuelStation
from routing.services.stations import reset_station_index


class Command(BaseCommand):
    help = "Load original retail prices and join them to station coordinates."

    def add_arguments(self, parser):
        parser.add_argument("--prices", default=str(settings.FUEL_PLANNER["PRICES_CSV"]))
        parser.add_argument("--csv", default=str(settings.FUEL_PLANNER["STATIONS_CSV"]))

    def handle(self, *args, **opts):
        with transaction.atomic():
            count = load_stations(FuelStation, opts["csv"], opts["prices"])
        reset_station_index()
        self.stdout.write(self.style.SUCCESS(f"Loaded {count} fuel stations."))
