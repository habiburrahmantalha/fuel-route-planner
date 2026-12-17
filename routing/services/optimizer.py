"""Minimum spending on a fixed route with optional out-and-back station detours."""

from bisect import bisect_right
from dataclasses import dataclass, field


@dataclass(frozen=True)
class StopCandidate:
    mile: float
    price: float
    ref: object = None  # caller's handle (e.g. the station record)
    detour: float = 0.0  # one way, in miles


@dataclass
class Purchase:
    candidate: StopCandidate
    gallons: float
    fuel_on_arrival: float

    @property
    def cost(self) -> float:
        return self.gallons * self.candidate.price


@dataclass
class FuelPlan:
    purchases: list[Purchase] = field(default_factory=list)
    start_fuel_gallons: float = 0.0
    end_fuel_gallons: float = 0.0
    fuel_used_gallons: float = 0.0

    @property
    def total_cost(self) -> float:
        return sum(p.cost for p in self.purchases)

    @property
    def total_gallons(self) -> float:
        return sum(p.gallons for p in self.purchases)


class InfeasibleRoute(Exception):
    def __init__(self, gap_start_mile: float, gap_end_mile: float):
        super().__init__(f"No fuel station reachable between mile {gap_start_mile:.0f} and {gap_end_mile:.0f}.")
        self.gap_start_mile = gap_start_mile
        self.gap_end_mile = gap_end_mile


@dataclass(slots=True)
class Arrival:
    cost: float
    remaining: float  # fuel expressed as miles of range
    previous: "Arrival | None" = None
    purchase: Purchase | None = None


def initial_gallons(stops, total_miles, range_miles, mpg):
    """Minimum departure fuel for a viable trip, computed before optional thinning."""
    nearest = total_miles
    for s in reversed(stops):
        if nearest - s.mile + s.detour <= range_miles:
            nearest = min(nearest, s.mile + s.detour)
    return min(nearest, range_miles) / mpg


def furthest_mile(stops: list[StopCandidate], available_miles: float, range_miles: float) -> float:
    """Extend the reachable route prefix at each accessible pump in mile order."""
    limit = available_miles
    for stop in stops:
        if stop.mile > limit + 1e-9:
            break
        if stop.mile + stop.detour <= limit + 1e-9:
            limit = max(limit, stop.mile + range_miles - stop.detour)
    return limit


def plan_fuel_stops(
    candidates: list[StopCandidate],
    total_miles: float,
    range_miles: float,
    mpg: float,
    start_fuel_gallons: float | None = None,
) -> FuelPlan:
    """Dynamic programme over successive purchases in route order.

    Between two purchases, either leave full (next price higher), or arrive
    empty (next price lower or equal). Otherwise shifting fuel to the cheaper
    purchase saves money. A zero purchase is bypassed by a direct edge.
    Thus each incoming edge contributes at most one arrival state per stop.
    """
    stops = sorted((s for s in candidates if 0 <= s.mile <= total_miles),
                   key=lambda s: (s.mile, s.price))
    if start_fuel_gallons is None:
        start_fuel_gallons = initial_gallons(stops, total_miles, range_miles, mpg)
    available = start_fuel_gallons * mpg
    if available >= total_miles - 1e-9:
        return FuelPlan([], start_fuel_gallons, max(0, available - total_miles) / mpg, total_miles / mpg)

    finish = StopCandidate(total_miles, 0)
    stops.append(finish)
    arrivals = [[] for _ in stops]
    last_reachable = 0.0
    for i, station in enumerate(stops[:-1]):
        states = arrivals[i]
        left = available - station.mile - station.detour
        if left >= -1e-9:
            states.append(Arrival(0, max(0, left)))
        if not states:
            continue
        last_reachable = station.mile
        # For a departure with D miles, cost = paid - remaining * rate + D * rate.
        # Keep prefix minima so each outgoing edge can find its best predecessor.
        rate = station.price / mpg
        limits, best = [], []
        minimum = float("inf")
        for state in sorted(states, key=lambda a: a.remaining):
            adjusted = state.cost - state.remaining * rate
            if adjusted < minimum:
                minimum = adjusted
                limits.append(state.remaining)
                best.append(state)
        arrivals[i] = []
        for j in range(i + 1, len(stops)):
            nxt = stops[j]
            base = nxt.mile - station.mile + station.detour
            if base > range_miles + 1e-9:
                break
            leg = base + nxt.detour
            if leg > range_miles + 1e-9:
                continue
            departure = range_miles if nxt.price > station.price else min(leg, range_miles)
            k = bisect_right(limits, departure) - 1
            if k < 0:
                continue
            prev = best[k]
            gallons = (departure - prev.remaining) / mpg
            if gallons <= 1e-10:
                continue
            purchase = Purchase(station, gallons, prev.remaining / mpg)
            arrivals[j].append(Arrival(prev.cost + purchase.cost, max(0, departure - leg), prev, purchase))

    if not arrivals[-1]:
        # The finish is always in `stops`, so a default is only a guard against float edge cases.
        next_mile = next((s.mile for s in stops if s.mile > last_reachable), total_miles)
        raise InfeasibleRoute(last_reachable, next_mile)

    node = min(arrivals[-1], key=lambda a: a.cost)
    plan = FuelPlan(start_fuel_gallons=start_fuel_gallons, fuel_used_gallons=total_miles / mpg)
    while node.purchase is not None:
        plan.purchases.append(node.purchase)
        plan.fuel_used_gallons += 2 * node.purchase.candidate.detour / mpg
        node = node.previous
    plan.purchases.reverse()
    return plan
