"""Shared HTTP session (connection pooling + keep-alive) for upstream APIs."""

import threading
import time

import requests
from django.conf import settings
from requests.adapters import HTTPAdapter

_local = threading.local()


def get_session() -> requests.Session:
    """One pooled session per thread: requests.Session is not guaranteed thread-safe."""
    session = getattr(_local, "session", None)
    if session is None:
        session = requests.Session()
        session.headers["User-Agent"] = settings.FUEL_PLANNER["HTTP_USER_AGENT"]
        session.mount("https://", HTTPAdapter(pool_connections=4, pool_maxsize=8, max_retries=1))
        _local.session = session
    return session


class RateGate:
    """Spaces calls to one upstream at least `min_interval` seconds apart, process-wide.

    The public OSRM and Nominatim servers both ask for at most 1 request per second.
    Cached trips never reach this, so it only slows bursts of brand-new requests.
    """

    def __init__(self, min_interval: float):
        self.min_interval = min_interval
        self._lock = threading.Lock()
        self._last = float("-inf")

    def wait(self) -> None:
        with self._lock:
            delay = self._last + self.min_interval - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._last = time.monotonic()


osrm_gate = RateGate(settings.FUEL_PLANNER["OSRM_MIN_INTERVAL_SECONDS"])
nominatim_gate = RateGate(settings.FUEL_PLANNER["NOMINATIM_MIN_INTERVAL_SECONDS"])
