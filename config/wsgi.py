"""WSGI entry point (also used by `runserver`)."""

import logging
import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

application = get_wsgi_application()


def _warm_up() -> None:
    """Build the in-memory station KD-tree and city type-ahead index before the first request.

    Done here rather than in AppConfig.ready() because it reads the database.
    A missing table (e.g. before `migrate`) must not stop the server from starting.
    """
    try:
        from routing.services.geocoding import PlaceSuggester
        from routing.services.stations import get_station_index

        get_station_index()
        PlaceSuggester.get()
    except Exception:  # noqa: BLE001 - warm-up is best effort; requests build lazily anyway
        logging.getLogger("routing").warning("Index warm-up skipped", exc_info=True)


_warm_up()
