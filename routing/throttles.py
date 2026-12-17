"""Per-client rate limits (rates in settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]).

Planning a new trip calls the free public OSRM server (and sometimes Nominatim), so
it is limited per client IP. The map page shares the planner's budget.
"""

from rest_framework.throttling import SimpleRateThrottle


class _PerIPThrottle(SimpleRateThrottle):
    def get_cache_key(self, request, view):
        # get_ident honours REST_FRAMEWORK["NUM_PROXIES"], so X-Forwarded-For is
        # only trusted when the app is configured to sit behind a proxy.
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class PlannerRateThrottle(_PerIPThrottle):
    scope = "planner"


class PlacesRateThrottle(_PerIPThrottle):
    scope = "places"
