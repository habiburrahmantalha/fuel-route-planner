"""Django settings for the fuel route planner."""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"


def env_bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


# Local development works out of the box (DEBUG on, throwaway key). Production sets
# DJANGO_DEBUG=false, and then a real DJANGO_SECRET_KEY is mandatory.
DEBUG = env_bool("DJANGO_DEBUG", True)
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("Set DJANGO_SECRET_KEY when DJANGO_DEBUG is false.")
    SECRET_KEY = "django-insecure-dev-only-key"  # noqa: S105 - DEBUG only; production must set its own
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,0.0.0.0")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

if not DEBUG:
    # HTTPS hardening (python manage.py check --deploy is clean with these).
    SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", True)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_HSTS_SECONDS", 60 * 60 * 24 * 30))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool("DJANGO_HSTS_INCLUDE_SUBDOMAINS", True)
    SECURE_HSTS_PRELOAD = env_bool("DJANGO_HSTS_PRELOAD", False)
    if not SECURE_HSTS_PRELOAD:
        # Preload-list submission is a deliberate, hard-to-undo opt-in, so it is not on by default.
        SILENCED_SYSTEM_CHECKS = ["security.W021"]
    if env_bool("DJANGO_BEHIND_PROXY", False):
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "rest_framework",
    "drf_spectacular",
    "routing",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # Serves the map page's CSS/JS (and the admin's) when DEBUG is off, without nginx.
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

# Routes and geocodes are cached so repeated trips cost zero external calls.
# Swap for Redis/Memcached in production to share the cache across workers.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "fuel-route-planner",
        "TIMEOUT": 60 * 60 * 24,
        "OPTIONS": {"MAX_ENTRIES": 2000},
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"  # collectstatic target, for long-lived cached files in production
# Also serve straight from the app folders, so the app works with DEBUG off even
# before `collectstatic` has been run.
WHITENOISE_USE_FINDERS = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    # The browsable HTML API is a development aid only.
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"]
    + (["rest_framework.renderers.BrowsableAPIRenderer"] if DEBUG else []),
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "UNAUTHENTICATED_USER": None,
    "EXCEPTION_HANDLER": "routing.api_errors.api_exception_handler",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # Per client IP. Planning can call the free public OSRM server; type-ahead is offline.
    "DEFAULT_THROTTLE_RATES": {
        "planner": os.environ.get("THROTTLE_PLANNER", "60/min"),
        "places": os.environ.get("THROTTLE_PLACES", "600/min"),
    },
    # Number of trusted reverse proxies in front of the app. 0 = use REMOTE_ADDR and
    # ignore X-Forwarded-For, so clients can't dodge the rate limit by spoofing it.
    "NUM_PROXIES": int(os.environ.get("DJANGO_NUM_PROXIES", 0)),
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Fuel Route Planner API",
    "DESCRIPTION": (
        "Cheapest fuel stops between two US locations for a truck with a 500-mile range at 10 mpg. "
        "Every error uses the same envelope: {\"error\": {\"code\", \"message\", \"details\"}}."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
}

# --- Fuel planner ---------------------------------------------------------
FUEL_PLANNER = {
    "VEHICLE_RANGE_MILES": float(os.environ.get("VEHICLE_RANGE_MILES", 500)),
    "VEHICLE_MPG": float(os.environ.get("VEHICLE_MPG", 10)),
    # How far (straight line) a station may sit from the route and still be used.
    # Stations are geocoded to their city's centre, so this also absorbs that error.
    "CORRIDOR_MILES": float(os.environ.get("CORRIDOR_MILES", 10)),
    # Among stations closer than this along the route, only the cheapest is a
    # candidate stop: avoids strictly-optimal-but-silly 0.1 gallon stops. 0 = off.
    "STOP_MERGE_MILES": float(os.environ.get("STOP_MERGE_MILES", 0)),
    # Free routing API: the public OSRM server (no key). Point this at your own
    # OSRM instance for production traffic.
    "OSRM_BASE_URL": os.environ.get("OSRM_BASE_URL", "https://router.project-osrm.org"),
    # Free geocoder, only used for free-text addresses not found in the bundled
    # US places gazetteer ("City, ST" and "lat,lon" never hit the network).
    "NOMINATIM_BASE_URL": os.environ.get("NOMINATIM_BASE_URL", "https://nominatim.openstreetmap.org"),
    "HTTP_USER_AGENT": os.environ.get("HTTP_USER_AGENT", "fuel-route-planner/1.0 (django assessment)"),
    "HTTP_TIMEOUT_SECONDS": float(os.environ.get("HTTP_TIMEOUT_SECONDS", 15)),
    # Usage policies of the public OSRM and Nominatim servers: at most 1 request/second.
    # Set to 0 for a self-hosted OSRM.
    "OSRM_MIN_INTERVAL_SECONDS": float(os.environ.get("OSRM_MIN_INTERVAL_SECONDS", 1)),
    "NOMINATIM_MIN_INTERVAL_SECONDS": float(os.environ.get("NOMINATIM_MIN_INTERVAL_SECONDS", 1)),
    "PRICES_CSV": DATA_DIR / "fuel-prices-for-be-assessment.csv",
    "STATIONS_CSV": DATA_DIR / "fuel_stations.csv",
    "PLACES_CSV": DATA_DIR / "us_places.csv",
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"routing": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")}},
}
