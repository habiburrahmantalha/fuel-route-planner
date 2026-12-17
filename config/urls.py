from django.contrib import admin
from django.urls import path
from django.views.generic import RedirectView
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from routing.views import FuelRouteView, HealthView, PlaceSuggestView, route_map

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="route-map", permanent=False)),
    path("api/v1/fuel-route/", FuelRouteView.as_view(), name="fuel-route"),
    path("api/v1/places/", PlaceSuggestView.as_view(), name="place-suggest"),
    path("api/v1/health/", HealthView.as_view(), name="health"),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="api-docs"),
    path("map/", route_map, name="route-map"),
    path("admin/", admin.site.urls),
]
