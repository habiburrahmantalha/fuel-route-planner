"""Join original retail prices to precomputed station coordinates by OPIS ID."""

import csv
from decimal import Decimal
from pathlib import Path

from routing.services.names import US_STATES


def read_prices(path):
    prices = {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            if row["State"].strip().upper() not in US_STATES:
                continue
            key = int(row["OPIS Truckstop ID"])
            price = Decimal(row["Retail Price"])
            if key not in prices or price < prices[key][0]:
                prices[key] = (price, row["Rack ID"].strip())
    return prices


def load_stations(model, csv_path: Path, prices_path=None) -> int:
    # Migration 0002 predates full precision and uses the legacy two-argument form.
    prices = read_prices(prices_path) if prices_path is not None else None
    with open(csv_path, newline="", encoding="utf-8") as fh:
        objs = [
            model(
                opis_id=int(r["opis_id"]),
                name=r["name"],
                address=r["address"],
                city=r["city"],
                state=r["state"],
                rack_id=prices[int(r["opis_id"])][1] if prices is not None else r["rack_id"],
                price=prices[int(r["opis_id"])][0] if prices is not None else Decimal(r["price"]),
                latitude=float(r["lat"]),
                longitude=float(r["lon"]),
                geo_source=r["geo_source"],
            )
            for r in csv.DictReader(fh)
        ]
    model.objects.all().delete()
    model.objects.bulk_create(objs, batch_size=1000)
    return len(objs)
