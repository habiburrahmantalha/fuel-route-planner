from django.db import models


class FuelStation(models.Model):
    """A truck stop from the supplied price file, geocoded to its city centre."""

    opis_id = models.PositiveIntegerField(unique=True)
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=128)
    state = models.CharField(max_length=2, db_index=True)
    rack_id = models.CharField(max_length=32, blank=True)
    price = models.DecimalField(max_digits=11, decimal_places=8, help_text="Retail price, USD per gallon")
    latitude = models.FloatField()
    longitude = models.FloatField()
    geo_source = models.CharField(max_length=32, blank=True)

    class Meta:
        ordering = ["opis_id"]

    def __str__(self) -> str:
        return f"{self.name} ({self.city}, {self.state}) ${self.price}"
