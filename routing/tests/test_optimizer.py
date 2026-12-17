import random

from django.test import SimpleTestCase

from routing.services.optimizer import InfeasibleRoute, StopCandidate, plan_fuel_stops


def stops(*pairs):
    return [StopCandidate(mile=m, price=p) for m, p in pairs]


class GreedyPlanTests(SimpleTestCase):
    def test_buys_just_enough_to_reach_cheaper_station_then_fills_up(self):
        plan = plan_fuel_stops(stops((0, 3.0), (300, 2.0), (600, 4.0)), 900, 500, 10)
        bought = [(p.candidate.mile, round(p.gallons, 6)) for p in plan.purchases]
        self.assertEqual(bought, [(0, 30), (300, 50), (600, 10)])
        self.assertAlmostEqual(plan.total_cost, 30 * 3 + 50 * 2 + 10 * 4)
        self.assertAlmostEqual(plan.total_gallons, 90)
        self.assertAlmostEqual(plan.end_fuel_gallons, 0)

    def test_skips_expensive_stations_when_a_cheap_one_is_in_range(self):
        plan = plan_fuel_stops(stops((0, 3.0), (100, 5.0), (200, 5.0), (450, 2.5), (700, 9.0)), 800, 500, 10)
        self.assertEqual([p.candidate.mile for p in plan.purchases], [0, 450])
        self.assertAlmostEqual(plan.total_cost, 45 * 3.0 + 35 * 2.5)

    def test_full_tank_short_trip_needs_no_stop(self):
        plan = plan_fuel_stops(stops((100, 3.0)), 400, 500, 10, start_fuel_gallons=50)
        self.assertEqual(plan.purchases, [])
        self.assertAlmostEqual(plan.end_fuel_gallons, 10)

    def test_default_start_fuel_reaches_first_station(self):
        plan = plan_fuel_stops(stops((12, 3.0), (400, 3.5)), 600, 500, 10)
        self.assertAlmostEqual(plan.start_fuel_gallons, 1.2)
        self.assertAlmostEqual(plan.total_gallons, (600 - 12) / 10)

    def test_gap_longer_than_range_is_infeasible(self):
        with self.assertRaises(InfeasibleRoute) as ctx:
            plan_fuel_stops(stops((0, 3.0), (200, 3.0), (800, 3.0)), 1000, 500, 10)
        self.assertEqual(ctx.exception.gap_start_mile, 200)

    def test_no_reachable_first_station_is_infeasible(self):
        with self.assertRaises(InfeasibleRoute):
            plan_fuel_stops(stops((300, 3.0)), 900, 500, 10, start_fuel_gallons=10)

    def test_never_runs_dry_and_legs_fit_in_tank(self):
        rng = random.Random(7)  # noqa: S311 - reproducible test data
        for _ in range(200):
            cands = stops(*sorted((rng.uniform(0, 3000), rng.uniform(2.5, 5.5)) for _ in range(60)))
            cands.append(StopCandidate(0, 4.0))
            try:
                plan = plan_fuel_stops(cands, 3000, 500, 10)
            except InfeasibleRoute:
                continue
            fuel, pos = plan.start_fuel_gallons, 0.0
            for p in plan.purchases:
                fuel -= (p.candidate.mile - pos) / 10
                self.assertGreaterEqual(fuel, -1e-6)
                fuel += p.gallons
                self.assertLessEqual(fuel, 50 + 1e-6)
                pos = p.candidate.mile
            self.assertGreaterEqual(fuel - (3000 - pos) / 10, -1e-6)


class OptimalityTests(SimpleTestCase):
    """Greedy must match an exhaustive dynamic programme on small integer instances."""

    def brute_force(self, cands, total, capacity):
        # mpg = 1, so miles == gallons. dp[fuel] = cheapest cost to be at the current station with `fuel`.
        INF = float("inf")
        pts = sorted(cands, key=lambda c: c.mile)
        dp = {0: 0.0}  # at mile 0 (a station) with an empty tank
        pos = 0
        for st in pts:
            dist = st.mile - pos
            dp = {f - dist: c for f, c in dp.items() if f - dist >= 0}
            # buy any integer amount here
            best = {}
            for f, c in dp.items():
                for buy in range(0, capacity - f + 1):
                    nf, nc = f + buy, c + buy * st.price
                    if nc < best.get(nf, INF):
                        best[nf] = nc
            dp, pos = best, st.mile
        return min((c for f, c in dp.items() if f >= total - pos), default=INF)

    def test_matches_dynamic_programming(self):
        rng = random.Random(42)  # noqa: S311 - reproducible test data
        checked = 0
        for _ in range(300):
            total, capacity = rng.randint(15, 40), rng.randint(5, 12)
            miles = sorted({0, *rng.sample(range(1, total), rng.randint(2, 8))})
            cands = [StopCandidate(m, rng.randint(1, 9)) for m in miles]
            expected = self.brute_force(cands, total, capacity)
            try:
                plan = plan_fuel_stops(cands, total, capacity, 1, start_fuel_gallons=0)
            except InfeasibleRoute:
                self.assertEqual(expected, float("inf"))
                continue
            self.assertAlmostEqual(plan.total_cost, expected, places=6)
            checked += 1
        self.assertGreater(checked, 50)


class KeepLocalCheapestTests(SimpleTestCase):
    def test_thins_clusters_to_cheapest(self):
        from routing.services.stations import keep_local_cheapest

        on_route = [{"mile": m, "price": p} for m, p in [(0, 3.2), (5, 3.0), (12, 3.1), (100, 3.5), (300, 2.9), (310, 2.9)]]
        kept = [(s["mile"], s["price"]) for s in keep_local_cheapest(on_route, 25)]
        self.assertEqual(kept, [(5, 3.0), (100, 3.5), (300, 2.9), (310, 2.9)])


class DetourTests(SimpleTestCase):
    def test_crossing_range_boundary_requires_an_alternative(self):
        expensive = StopCandidate(250, 4, detour=1)
        cheap = StopCandidate(498, 2, detour=4)
        with self.assertRaises(InfeasibleRoute):
            plan_fuel_stops([cheap], 750, 500, 10, 50)
        plan = plan_fuel_stops([expensive, cheap], 750, 500, 10, 50)
        self.assertEqual([p.candidate for p in plan.purchases], [expensive, cheap])
        self.assertAlmostEqual(plan.fuel_used_gallons, 76)
        self.assertAlmostEqual(plan.total_gallons, 26)

    def test_cost_of_detour_outweighs_discount(self):
        direct = StopCandidate(0, 3)
        plan = plan_fuel_stops([direct, StopCandidate(80, 2.9, detour=5)], 100, 500, 10)
        self.assertEqual([p.candidate for p in plan.purchases], [direct])
        self.assertAlmostEqual(plan.total_cost, 30)

    def test_random_detours_against_exhaustive_purchases(self):
        # Independent oracle. At each junction either skip the station or
        # travel both spurs and try every possible integer purchase.
        rng = random.Random(17)  # noqa: S311 - reproducible test data
        for _ in range(500):
            capacity = rng.randint(5, 15)
            start = rng.randint(0, capacity)
            stops = [StopCandidate(m, rng.randint(1, 6), detour=rng.randint(0, 3))
                     for m in sorted(rng.sample(range(20), 9))]
            costs = {start: 0}
            pos = 0
            for s in stops:
                junction = {f - (s.mile - pos): c for f, c in costs.items() if f >= s.mile - pos}
                costs = junction.copy()
                for fuel, paid in junction.items():
                    arrival = fuel - s.detour
                    if arrival < 0:
                        continue
                    for departure in range(max(s.detour, arrival), capacity + 1):
                        left = departure - s.detour
                        costs[left] = min(costs.get(left, float("inf")), paid + (departure - arrival) * s.price)
                pos = s.mile
            expected = min((c for f, c in costs.items() if f >= 20 - pos), default=float("inf"))
            try:
                plan = plan_fuel_stops(stops, 20, capacity, 1, start)
            except InfeasibleRoute:
                self.assertEqual(expected, float("inf"))
                continue
            self.assertEqual(plan.total_cost, expected)
            fuel, pos = start, 0
            for purchase in plan.purchases:
                s = purchase.candidate
                fuel -= s.mile - pos + s.detour
                self.assertGreaterEqual(fuel, 0)
                self.assertEqual(purchase.fuel_on_arrival, fuel)
                fuel += purchase.gallons
                self.assertLessEqual(fuel, capacity)
                pos = s.mile - s.detour
            self.assertEqual(fuel - (20 - pos), plan.end_fuel_gallons)


class InfeasibleBoundaryTests(SimpleTestCase):
    def test_error_names_the_first_unreachable_point(self):
        with self.assertRaises(InfeasibleRoute) as ctx:
            plan_fuel_stops([StopCandidate(900, 3)], 900, 500, 10, 10)
        self.assertEqual(ctx.exception.gap_end_mile, 900)
