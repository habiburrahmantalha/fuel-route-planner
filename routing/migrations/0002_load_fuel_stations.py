from django.conf import settings
from django.db import migrations

from routing.loader import load_stations


def forwards(apps, schema_editor):
    load_stations(apps.get_model("routing", "FuelStation"), settings.FUEL_PLANNER["STATIONS_CSV"])


def backwards(apps, schema_editor):
    apps.get_model("routing", "FuelStation").objects.all().delete()


class Migration(migrations.Migration):
    """Seed the station table from the pre-geocoded CSV so `migrate` is the only setup step."""

    dependencies = [("routing", "0001_fuel_station")]

    operations = [migrations.RunPython(forwards, backwards)]
