# Fuel Route Planner (Django 6.1)

An API that takes a start and a finish location in the USA and returns:

- the driving route (GeoJSON) plus a link to an interactive map of it,
- the **cheapest set of fuel stops** along the route, for a vehicle with a **500-mile range** at **10 mpg** (50-gallon tank; the range is adjustable per request),
- how many gallons to buy at each stop, and the **total money spent on fuel**.

Fuel prices come from the supplied `fuel-prices-for-be-assessment.csv`. Routing uses the free [OSRM](https://project-osrm.org/) API: **one call per new trip**, and zero for a trip it has already seen.

Sample runs using city inputs with automatic starting fuel. Actual routes and timings depend on OSRM. Distances include estimated station access.

| Trip | Estimated miles | Stops | Purchases |
|---|---:|---:|---:|
| Chicago, IL → Denver, CO | 1,017.3 | 5 | $297.86 |
| New York, NY → Los Angeles, CA | 2,838.9 | 10 | $863.55 |

---

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate        # creates the DB and loads the 6,621 geocoded truck stops
python manage.py runserver
```

Then try:

```bash
curl "http://localhost:8000/api/v1/fuel-route/?start=Chicago,%20IL&finish=Denver,%20CO"
```

Or open **http://localhost:8000/map/?start=New York, NY&finish=Los Angeles, CA** in a browser.

Run the tests (routing is stubbed for offline testing):

```bash
python manage.py test routing
```

Interactive API docs (Swagger UI) are at **http://localhost:8000/api/docs/**, generated from the code by drf-spectacular. The raw OpenAPI 3 schema is at `/api/schema/`. A Postman collection is in [`docs/fuel-route-planner.postman_collection.json`](docs/fuel-route-planner.postman_collection.json).

---

## API

### `GET | POST /api/v1/fuel-route/`

| Parameter | Required | Description |
|---|---|---|
| `start` | yes | `"City, ST"` (e.g. `Chicago, IL`, `St. Louis, Missouri`), a US street address, or `"lat,lon"` |
| `finish` | yes | same formats |
| `range_miles` | no | Vehicle range on a full tank, 100–2000 miles. Default `500` (the assignment's truck). The tank holds `range_miles / 10` gallons |
| `start_fuel_gallons` | no | Fuel in the tank at the start (0 to the tank size, 50 by default). Omit to start with the minimum fuel needed for a feasible trip |
| `stop_merge_miles` | no | Default `0` considers every eligible station. Positive values enable optional local price filtering |
| `corridor_miles` | no | Default `10`. Maximum distance of a station from the route |
| `include_geometry` | no | Default `true`. Set `false` for a smaller response |

GET takes query parameters and POST takes a JSON body with the same fields.

**Response (abridged):**

```jsonc
{
  "start":  { "query": "Chicago, IL", "label": "Chicago, IL", "lat": 41.83705, "lon": -87.68494, "source": "gazetteer" },
  "finish": { "query": "Denver, CO",  "label": "Denver, CO",  "lat": 39.76185, "lon": -104.88111, "source": "gazetteer" },
  "vehicle": { "range_miles": 500, "miles_per_gallon": 10, "tank_capacity_gallons": 50, "starting_fuel_gallons": 0.01, ... },
  "route": {
    "distance_miles": 1002.7, "estimated_trip_miles": 1017.3, "final_leg_miles": 448.4,
    "duration_hours": 17.76,
    "geometry": { "type": "LineString", "coordinates": [[-87.68489, 41.83706], ...] }   // GeoJSON, ~1 point per mile
  },
  "fuel_stops": [
    {
      "stop_number": 1, "station_id": 73127, "name": "Gas N Wash", "address": "I-55, EXIT 285",
      "city": "Chicago", "state": "IL", "latitude": 41.83705, "longitude": -87.68494,
      "price_per_gallon": 3.399, "mile_marker": 0, "distance_from_route_miles": 0.1,
      "leg_miles": 0.1, "fuel_on_arrival_gallons": 0, "gallons_purchased": 1.4, "cost": 4.76
    },
    ...
  ],
  "summary": {
    "total_fuel_cost_usd": 297.86,
    "estimated_trip_fuel_cost_usd": 297.89,
    "total_gallons_purchased": 101.72,
    "fuel_used_gallons": 101.73,
    "number_of_stops": 5,
    "starting_fuel_value_usd": 0.03,
    "stations_on_route": 202,
    "stations_considered": 202,
    ...
  },
  "meta": { "routing_provider": "OSRM", "routing_api_calls": 1, "geocoding_api_calls": 0, "plan_cache_hit": false, "elapsed_ms": 983.8 },
  "map_url": "http://localhost:8000/map/?start=Chicago%2C+IL&finish=Denver%2C+CO"
}
```

`meta` reports exactly how many external calls the request made, so you can check the API-call budget.

**Errors.** Every failure uses the same shape, `{"error": {"code", "message", "details?"}}`. That includes DRF's own errors (bad JSON, wrong method, throttling) and unexpected ones, through a custom exception handler in `routing/api_errors.py`:

| HTTP | `code` | When |
|---|---|---|
| 400 | `invalid_request` | missing or invalid parameters (`details` lists them per field) |
| 400 | `malformed_request` | the body is not valid JSON, or not a JSON object |
| 400 | `location_outside_usa` | e.g. `Toronto, ON`, or coordinates outside the US |
| 404 | `location_not_found` | the geocoder could not find the address |
| 422 | `route_not_found` | no drivable route (e.g. Honolulu → Denver) |
| 422 | `trip_infeasible` | insufficient starting fuel or no reachable chain of stations |
| 405 | `method_not_allowed` | e.g. `DELETE` |
| 429 | `rate_limited` | more than 60 plans a minute from one IP (`Retry-After` header and `details.retry_after_seconds`) |
| 500 | `internal_error` | a bug: logged server-side, internals never sent to the client |
| 502 | `upstream_unavailable` | OSRM or Nominatim is down |

### When the destination is out of range

The API keeps HTTP 422 and `trip_infeasible`. Open `error.details.map_url` to see the entire route. The map page returns HTTP 200. Blue shows reachable road miles and dashed red shows the remaining route. The marker at the split indicates where fuel runs out in the model.

`error.details.partial_plan.progress` contains `reachable_miles`, `remaining_miles`, `latitude`, `longitude` and, when geometry is included, the zero-based `limit_index` on the full GeoJSON line. The planner first maximizes reach using the supplied starting fuel (a full tank if Auto cannot complete the trip), then minimizes spending to that point. Purchases and estimated driving miles cover only that prefix including detours. Fuel at the destination is null. Try San Francisco, CA → Portland, OR with a full tank or half a tank.

### `GET /api/v1/places/?q=chi`

Type-ahead for US cities, which powers the searchable dropdowns. It searches the bundled Census gazetteer (about 47k places) with a binary search over sorted name keys, so it needs no network and answers in under 1 ms. `"springfield, il"` filters by state. Results are ranked by exact or literal match, then incorporated city before CDP, then land area.

```json
{"results": [{"label": "Chicago, IL", "name": "Chicago", "state": "IL", "state_name": "Illinois", "lat": 41.83705, "lon": -87.68494}, ...]}
```

### `GET /map/?start=…&finish=…`

An HTML planner page that uses the same planner and cache, so opening it right after an API call makes no extra routing call.

- **Searchable dropdowns** for start and finish: an ARIA combobox with arrow keys, Enter and Esc. You can still type a free-text address or `lat,lon`.
- A swap button, a **vehicle range** field (default 500 mi), and a tank selector (Auto / ¼ / ½ / Full) whose gallons follow the range.
- A **full-route button** under the zoom controls (or the `0` key) zooms back out to the whole trip after you zoom in on a stop.
- The Finish row says why the tank is empty on arrival: the plan only buys what it needs, so no fuel is paid for and left unused. Fuel is left over only when the starting fuel alone covers the trip.
- The map follows the form: picking a city pins it on the map right away. Once both ends are set, changing either city, swapping them, or changing the range or the tank re-plans the route with no button press.
- A **cost summary**, and a **stop timeline** showing for each stop the leg distance, the tank level before and after, and *why* it buys that amount (e.g. "Just enough to reach a cheaper station").
- Choose **Edit trip** to change the route or fuel settings. Select a stop card to zoom to the station. Nearby numbered pins are separated with lines back to their estimated positions. Use **View stop** in a popup to return to the selected card.
- **Light and dark themes** with separate route and fuel-stop colors. The toggle is Light / System / Dark, it is remembered, and it has no flash on load. Esri light-gray and dark-gray canvas basemaps switch with the theme.
- On phones, **Route map** and **Fuel plan** switch between the map and the stop list below the summary.

### `GET /api/v1/health/`

Returns the station count.

---

## How it works

```
start, finish ──► geocode (offline when possible) ──► OSRM route (1 call, cached)
                                                           │
             in-memory KD-tree of 6,621 stations ◄─────────┘
                           │  stations within 10 mi of the route, with mile markers
                           ▼
             estimate access miles ──► minimum-cost fuel plan ──► JSON + map
```

### 1. Station data is preprocessed once, not at request time

The price file has no coordinates. `python manage.py build_fuel_dataset` geocodes it once, offline:

- Drops the Canadian rows, then de-duplicates by OPIS ID (the file repeats stops for each rack) and keeps the lowest price. 8,151 rows become 6,626 US stops.
- Matches each stop's city against the **US Census 2024 Gazetteer** (places and county subdivisions) with a normalised name key (`St.` = `Saint`, `Mc Calla` = `McCalla`, `Oklahoma City city` = `Oklahoma City`). This matches 97% of stops.
- Geocodes the remaining ~130 small unincorporated towns through Nominatim, once, at 1 request per second.

The result is committed as `data/fuel_stations.csv` (6,621 stops; 5 could not be placed). Migration `0002_load_fuel_stations` seeds the locations. Migration `0003_original_retail_prices` reads the original assessment CSV directly and matches the lowest US retail price per OPIS ID at up to eight decimal places. Run `python manage.py migrate` for setup. The reload command also reads the original prices without writing to the CSV files. The same gazetteer is shipped as `data/us_places.csv`, which is used to geocode user input.

### 2. External API budget: 1 call per new trip

| Input | Geocoding calls | Routing calls |
|---|---|---|
| `"City, ST"` or `"lat,lon"` | 0 (bundled gazetteer) | 1 |
| free-text street address | 1 per address (Nominatim, cached for 30 days) | 1 |
| a repeat of any trip | 0 | 0 (plan and route cache) |

So a request makes at most 3 calls, and 1 in the common case. The route is fetched with `overview=full&geometries=polyline`, a compact encoding of ~35k points for a coast-to-coast route, decoded with numpy. 5-decimal precision (about 1 m) is 30% smaller than `polyline6` and about 0.15 s faster from OSRM. OSRM's `simplified` overview would be faster still, but it is 55 points that stray up to 5.6 miles from the road, too coarse for the map and the station corridor.

### 3. Finding the stations along the route: two KD-tree queries

At startup the stations go into a `scipy.spatial.cKDTree` as 3-D unit vectors, so distances are exact on the sphere with no lat/lon distortion. For each route:

1. Resample the route every 0.5 miles. A single `query_ball_point` call returns every station within the corridor of any sample point.
2. Query a KD-tree of the route samples once for each candidate station. The nearest sample gives the station's **mile marker** and its **distance from the route**.

This takes about 8 ms for a 2,800-mile route.

### 4. The optimizer

[`optimizer.py`](routing/services/optimizer.py) uses dynamic programming over possible sequences of purchases on the fixed OSRM route. An edge from one station to the next includes the return from the first station, the distance along the main route and access to the next station. A skipped station adds no miles.

For consecutive purchases, the cheaper seller should supply as much as possible. Leave full if the next purchase is more expensive, otherwise buy just enough to arrive empty. The planner compares all feasible next purchases, retaining the cost and remaining fuel for each arrival. Prefix minima over fuel levels make each transition a binary search. With n candidates the worst-case time is O(n² log n). Tests compare spending with exhaustive solutions on 300 direct-route and 500 detour cases.

Automatic starting fuel is computed backwards from the destination before filtering. Optional `stop_merge_miles` can reduce stops at the expense of optimality. The planner narrows the requested window if needed for feasibility and reports the window actually used.

### 5. Speed

- The station KD-tree (~50 ms) and the city type-ahead index (~190 ms) are built once at startup in `config/wsgi.py` and kept in memory, so the first request doesn't pay for them.
- A connection-pooled HTTP session is reused for OSRM and Nominatim.
- Two cache layers use Django's cache framework (local memory by default; set Redis in `CACHES` for multiple workers):
  - **route cache**: the raw OSRM response, 24 h
  - **plan cache**: the final response, 1 h, so a repeat request is served in under 1 ms

### 6. Protecting the free upstream services

- **Per-client rate limits** (DRF throttling): 60 plans and 600 place lookups per minute per IP. The map page shares the planner's budget. `X-Forwarded-For` is ignored unless `DJANGO_NUM_PROXIES` says a trusted proxy sets it, so a client can't dodge the limit by spoofing the header.
- **Process-wide pacing** of upstream calls: at most 1 request per second each to OSRM and Nominatim, the published usage policy of both public servers. Cached trips never reach them. Set `OSRM_MIN_INTERVAL_SECONDS=0` for a self-hosted OSRM.

---

## Assumptions and limitations

- **Locations.** Explicit coordinates and address results are checked against the 50 states and DC using bundled [2024 Census cartographic boundaries](https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_state_500k.zip). The 1:500,000 outlines are generalised, so piers and harbour fronts can fall just "offshore". Coordinates are therefore accepted within 0.15 mile of an outline, and Nominatim results (already limited to the US) within 1 mile. In measurements, US shoreline misses such as the SF Ferry Building, Santa Monica Pier and Navy Pier were within 0.1 mile, while Canadian and Mexican cities near the border were 0.22 mile or more away. To regenerate `data/us_boundaries.npz`, install pyshp 2.3.1 in a build environment with NumPy and run `python scripts/build_boundaries.py /path/to/cb_2024_us_state_500k.zip`.
- **Station access.** The CSV lacks GPS positions. Each station uses its town centre. One-way access is the straight-line distance to the nearest route sample, rounded up to a tenth of a mile. Fuel, leg distances and `estimated_trip_miles` include access in both directions for selected stops. Geometry, `distance_miles`, mile markers and duration describe the base route. Actual road access and pump locations are unverified.
- **Cost.** The optimizer compares unrounded purchases. `total_fuel_cost_usd` sums individual charges rounded to cents. `estimated_trip_fuel_cost_usd` values all fuel consumed at the average paid price. With no purchases, spending is zero and the average and estimated value are null. Pass `start_fuel_gallons=50` for a full default tank.
- **Station coverage.** Gaps in the supplied data may cause a 422 even for a drivable route. The largest gap is California: the CSV has only 16 California rows (8 stations once geocoded), all in the Imperial and Coachella valleys near the Mexican border, so there are none on I-5 or anywhere in central or northern California. Trips such as Seattle, WA → San Francisco, CA (575 route miles from the last Oregon station to San Francisco) or San Francisco, CA → Portland, OR therefore exceed a 500-mile range, and the error names the uncovered stretch. Routes leaving California eastward, such as San Francisco, CA → Denver, CO or Los Angeles, CA → Las Vegas, NV, plan normally.
- **Price per station** is the lowest of its rack prices in the file.
- **OSRM's public server** is a demo service with no SLA. `OSRM_BASE_URL` points the API at a self-hosted OSRM, or one with an API key, without code changes.
- Hawaii has no road connection, so those trips return `route_not_found`. Routes to Alaska run through Canada, where this API has no stations (Canadian rows are dropped), so long Canadian stretches can return `trip_infeasible`.

## Configuration (environment variables)

| Variable | Default |
|---|---|
| `VEHICLE_RANGE_MILES` / `VEHICLE_MPG` | `500` / `10` |
| `CORRIDOR_MILES` / `STOP_MERGE_MILES` | `10` / `0` (every station considered) |
| `OSRM_BASE_URL` | `https://router.project-osrm.org` |
| `NOMINATIM_BASE_URL` | `https://nominatim.openstreetmap.org` |
| `THROTTLE_PLANNER` / `THROTTLE_PLACES` | `60/min` / `600/min` per client IP |
| `OSRM_MIN_INTERVAL_SECONDS` / `NOMINATIM_MIN_INTERVAL_SECONDS` | `1` / `1` |
| `DJANGO_DEBUG` | `true` (local development) |
| `DJANGO_SECRET_KEY` | throwaway key in development; **required** when `DJANGO_DEBUG=false` |
| `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS` | `localhost,127.0.0.1,0.0.0.0` / none |
| `DJANGO_NUM_PROXIES`, `DJANGO_BEHIND_PROXY` | `0` / `false`: set when running behind a load balancer |
| `DJANGO_HSTS_SECONDS`, `DJANGO_SECURE_SSL_REDIRECT` | 30 days / `true` (production only) |

**Production.** With `DJANGO_DEBUG=false` the app refuses to start without `DJANGO_SECRET_KEY`. HTTPS redirect, HSTS and secure cookies switch on, the browsable API is turned off, and `python manage.py check --deploy` reports no issues. A test checks this. WhiteNoise serves the map page's CSS and JS with DEBUG off. It reads them straight from the app, so no web-server setup is needed; run `collectstatic` for long-lived caching. For several workers, also set a shared cache (Redis) so the rate limits and caches are shared too.

## Project layout

```
config/                         settings, urls
routing/
  models.py                     FuelStation
  views.py                      DRF API views (+ OpenAPI annotations) and the map page
  serializers.py                input validation + documented response shapes
  api_errors.py                 one error envelope for every API failure
  throttles.py                  per-IP rate limits
  services/
    geocoding.py                "City, ST" / lat,lon / address -> coordinates
    routing.py                  OSRM client (1 call, cached)
    stations.py                 KD-tree index, stations along route, cluster thinning
    optimizer.py                cost-optimal refuelling (pure Python, no Django)
    planner.py                  orchestration + response shape
    geo.py, names.py            geometry and place-name helpers
  management/commands/
    build_fuel_dataset.py       one-off geocoding of the price file
    load_fuel_stations.py       reload the CSV into the DB
  migrations/0002_…             seeds stations on `migrate`
  templates/routing/            map page and form, summary and stop partials
  static/routing/               planner styles, interactions and Leaflet map
  tests/                        optimizer (incl. DP cross-check), geocoding, API, errors/limits/schema/settings
data/
  fuel-prices-for-be-assessment.csv   supplied input
  fuel_stations.csv                   geocoded stations (generated)
  us_places.csv                       US Census gazetteer for offline geocoding (generated)
```
