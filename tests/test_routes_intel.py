import json
import math
import tempfile
import unittest

from deadlock_timers.intel import Api, IntelService, score_items, INTEL_POLICY
from deadlock_timers.navgrid import load_grid, _png_alpha, IMG
import statistics
import time

from deadlock_timers.routes import (ROUTE_POLICY, Metric, RouteTracker, Stop, bearing, load_gamedata,
                                    plan_route, plan_trips, tour_len, two_opt)

GD = load_gamedata()
GRID = load_grid()


class NavGridTests(unittest.TestCase):
    def test_png_decoder_matches_known_pixels(self):
        w, h, a = _png_alpha(IMG)
        self.assertEqual((w, h), (1024, 1024))
        self.assertEqual(a[100][100], 0)          # off-map corner is transparent
        self.assertGreater(a[900][512], 120)      # lane street near HK base is walkable

    def test_walking_never_shorter_than_straight_line(self):
        pts = [(b["x"], b["y"]) for b in GD["breakables"][::25]]
        src = (0.0, -2000.0)
        d = GRID.distances(src, pts, 1e9)
        for p, dw in zip(pts, d):
            if dw < math.inf:
                # one cell of slack for snapping to the grid
                self.assertGreaterEqual(dw + 2 * GRID.unit, math.hypot(p[0] - src[0], p[1] - src[1]))

    def test_limit_cuts_search(self):
        d = GRID.distances((0, 0), [(9000, 0)], 1000)
        self.assertEqual(d, [math.inf])


class RouteTests(unittest.TestCase):
    def test_every_lane_and_side_plans_valid_trips(self):
        for lane in ("York", "Broadway", "Greenwich"):
            for team in (0, 1):
                r = plan_route(GD, lane, team, grid=GRID)
                self.assertGreaterEqual(len(r.trips), 3, (lane, team))
                seen = set()
                for t in r.trips:
                    self.assertLessEqual(tour_len(r.anchor, t, r.dist), ROUTE_POLICY["trip_budget"] + 1e-6)
                    self.assertLessEqual(len(t), ROUTE_POLICY["max_stops_per_trip"])
                    for s in t:
                        self.assertNotIn(s.id, seen)  # no stop visited twice
                        seen.add(s.id)
                # every stop is on the team's own half (with the allowed slack)
                for s in r.stops:
                    depth = -s.y if team == 0 else s.y
                    self.assertGreaterEqual(depth, ROUTE_POLICY["own_half_min_depth"])

    def test_two_opt_never_worse(self):
        dist = Metric(1.5)
        anchor = (0.0, 0.0, 0.0)
        stops = [Stop(i, x, y, 0.0, 1.0, {"crate": 1}) for i, (x, y) in
                 enumerate([(1000, 0), (0, 1000), (1000, 1000), (500, -300), (-400, 800)])]
        bad = [stops[0], stops[1], stops[2], stops[3], stops[4]]
        self.assertLessEqual(tour_len(anchor, two_opt(anchor, bad, dist), dist), tour_len(anchor, bad, dist))

    def test_far_stops_excluded(self):
        far = Stop(0, 99999, 0, 0, 100, {"statue": 1})
        self.assertEqual(plan_trips([far], (0.0, 0.0, 0.0)), [])

    def test_nothing_before_boxes_spawn(self):
        tr = RouteTracker(plan_route(GD, "Broadway", 0, grid=GRID))
        self.assertEqual(tr.next(170), [])
        self.assertIsNone(tr.took(170))
        self.assertTrue(tr.next(180))

    def test_tracker_take_skip_undo_respawn(self):
        r = plan_route(GD, "Broadway", 0, grid=GRID)
        tr = RouteTracker(r)
        first = tr.next(200)[0]
        took = tr.took(210)
        self.assertEqual(took.id, first.id)
        self.assertNotIn(first.id, [s.id for s in tr.next(211, 50)])
        self.assertEqual(tr.respawns(211)[0][1], 210 + took.respawn_s)
        skipped = tr.skip(212)
        self.assertNotIn(skipped.id, [s.id for s in tr.next(213, 50)])
        self.assertEqual(tr.undo().id, skipped.id)      # undo skip
        self.assertEqual(tr.next(214)[0].id, skipped.id)
        self.assertEqual(tr.undo().id, took.id)         # undo take -> available again
        self.assertNotIn(took.id, [s.id for s, _ in tr.respawns(214)])

    def test_tracker_cycles_after_everything_taken(self):
        r = plan_route(GD, "York", 0, grid=GRID)
        tr = RouteTracker(r)
        t = 300.0                                       # tunnels are up too by now
        while tr.next(t):
            self.assertIsNotNone(tr.took(t))
            t += 2
        later = tr.next(t + 300 + 1)                    # everything respawned -> new cycle
        self.assertTrue(later)
        self.assertTrue(all(tr.available(s, t + 301) for s in later))

    # ---- spawn mechanics from the game files (map spawn groups; tools/map_breakables.py)
    # from the map file of the packaged build (6895 cut the 3:00-family respawn 180 -> 165): the test pins
    # that every box carries ITS group's timing, not one patch's numbers
    GROUP_TIMING = {i: (d["first_s"], d["respawn_s"])
                    for i, d in enumerate(GD["breakable_groups"]["spawn_time_desc"])}

    def test_gamedata_breakables_carry_their_spawn_group(self):
        self.assertEqual(GD["breakable_groups"]["unmatched"], 0)
        self.assertEqual([d["first_s"] for d in GD["breakable_groups"]["spawn_time_desc"]],   # first spawns: stable
                         [180.0, 300.0, 600.0, 300.0])
        self.assertEqual([(d["first_s"], d["respawn_s"]) for d in GD["breakable_groups"]["spawn_time_desc"]],
                         [self.GROUP_TIMING[g] for g in range(4)])
        n = {}
        for b in GD["breakables"]:
            self.assertEqual((b["first_s"], b["respawn_s"]), self.GROUP_TIMING[b["group"]], b)
            n[b["group"]] = n.get(b["group"], 0) + 1
        self.assertEqual(n, {0: 552, 1: 81, 2: 16, 3: 20})        # build 6883
        # the old height heuristic (z < -500 = 5:00) could not see most of the late boxes
        late = [b for b in GD["breakables"] if b["group"] != 0]
        self.assertGreater(sum(1 for b in late if b["z"] >= ROUTE_POLICY["tunnel_z"]), 80)
        # mid room = group 2 (was a hand-drawn zone): centre of the map, 10:00
        for b in GD["breakables"]:
            if b["group"] == 2:
                self.assertLess(math.hypot(b["x"], b["y"]), 820)

    def test_stops_take_timing_from_their_boxes_never_from_height(self):
        for lane, team in self.COMBOS:
            for s in plan_route(GD, lane, team, grid=GRID).stops:
                near = [b for b in GD["breakables"] if math.hypot(b["x"] - s.x, b["y"] - s.y) <= 200
                        and abs(b["z"] - s.z) <= 200 and (b["first_s"], b["respawn_s"]) == (s.first_s, s.respawn_s)]
                self.assertGreaterEqual(len(near), sum(s.kinds.values()), s.label())
                self.assertEqual((s.first_s, s.respawn_s), self.GROUP_TIMING[s.group], s.label())
                self.assertFalse(s.likely)

    def test_route_never_points_at_a_box_that_has_not_spawned(self):
        """the player's verdict after a real match: 'boxes weren't there'. Whatever is listed at time t
        must be made only of breakables whose spawn group is up at t."""
        for lane, team in self.COMBOS:
            tr = RouteTracker(plan_route(GD, lane, team, grid=GRID))
            self.assertEqual(tr.next(179.0, 50), [])
            for t in (180.0, 240.0, 299.0, 300.0, 420.0, 599.0, 600.0, 900.0):
                for s in tr.next(t, 50):
                    self.assertLessEqual(s.first_s, t, (lane, team, t, s.label()))
            self.assertTrue(all(s.group == 0 for s in tr.next(299.0, 50)))

    def test_late_groups_are_labelled_and_ground_level_5min_boxes_exist(self):
        stops = [s for lane, team in self.COMBOS for s in plan_route(GD, lane, team, grid=GRID).stops]
        g1 = [s for s in stops if s.group == 1]
        self.assertTrue(any(s.z >= ROUTE_POLICY["tunnel_z"] for s in g1))     # what the heuristic missed
        for s in g1:
            self.assertIn("from 5:00)", s.label())
            self.assertEqual("tunnel" in s.label(), s.z < ROUTE_POLICY["tunnel_z"])
        mid = [s for s in stops if s.group == 2]
        self.assertTrue(mid)
        for s in mid:
            self.assertIn("mid room, from 10:00)", s.label())
        self.assertTrue(all("from" not in s.label() for s in stops if s.group == 0))

    def test_mixed_timing_neighbours_are_separate_stops(self):
        gd = dict(GD, breakables=[
            {"x": 0.0, "y": -1500.0, "z": 300.0, "kind": "crate", "group": 0, "first_s": 180.0, "respawn_s": 180.0},
            {"x": 40.0, "y": -1500.0, "z": 300.0, "kind": "crate", "group": 1, "first_s": 300.0, "respawn_s": 300.0},
            {"x": 80.0, "y": -1500.0, "z": 300.0, "kind": "crate", "group": 1, "first_s": 300.0, "respawn_s": 300.0}])
        stops = plan_route(gd, "Broadway", 0).stops
        self.assertEqual(sorted((s.first_s, sum(s.kinds.values())) for s in stops), [(180.0, 1), (300.0, 2)])

    def test_unknown_group_is_likely_and_loses_to_a_confirmed_box(self):
        known = {"x": 0.0, "y": -1500.0, "z": 300.0, "kind": "crate", "group": 0, "first_s": 180.0, "respawn_s": 180.0}
        unknown = {"x": 0.0, "y": -1900.0, "z": 300.0, "kind": "crate"}          # map changed: not in the table
        gd = dict(GD, breakables=[known, unknown])
        plan = plan_route(gd, "Broadway", 0)
        by = {s.likely: s for s in plan.stops}
        self.assertEqual(set(by), {False, True})
        self.assertTrue(by[True].label().startswith("likely 1 crate"))
        self.assertFalse(by[False].label().startswith("likely"))
        self.assertIsNone(by[True].group)
        self.assertEqual((by[True].first_s, by[True].respawn_s), (180.0, 180.0))
        self.assertAlmostEqual(by[True].value, ROUTE_POLICY["unknown_group"]["value_frac"] * by[False].value)
        tr = RouteTracker(plan)
        tr.next(600.0)                                    # replan: the discount survives value growth
        self.assertAlmostEqual(by[True].value, ROUTE_POLICY["unknown_group"]["value_frac"] * by[False].value)

    def test_box_broken_by_someone_is_off_the_route_until_its_own_respawn(self):
        """Detector box event (took_at): the stop leaves the route and returns after ITS respawn
        (5:00 boxes take 300 s, not 180)."""
        plan = plan_route(GD, "Broadway", 0, grid=GRID)
        s = next(s for s in RouteTracker(plan).next(310.0, 100) if s.group == 1)
        tr = RouteTracker(plan)
        self.assertIsNone(tr.took_at(s.x, s.y, 200.0, 200.0, radius=50))   # not spawned yet: nothing to take
        self.assertEqual(tr.took_at(s.x, s.y, 310.0, 311.0).id, s.id)
        self.assertNotIn(s.id, [o.id for o in tr.next(310.0 + 181, 100)])
        self.assertIn(s.id, [o.id for o in tr.next(310.0 + 301, 100)])

    # ---- regression: every detector 'box' row logged in the player's two matches of 2026-11-28
    # (failures.sqlite detect/box): (match, kind, x, y, at, gain, confidence). The detector then
    # named the nearest crate whether or not it existed; the game files say when each one does.
    LOGGED = [
        (1, 'crate', 96.0, 1345.7, 50.9, 56, 0.47),
        (1, 'crate', 136.0, 1340.0, 58.0, 56, 0.51),
        (1, 'crate', 136.0, 1340.0, 79.3, 26, 0.12),
        (1, 'crate', 136.0, 1340.0, 88.3, 56, 0.52),
        (1, 'crate', 136.0, 1340.0, 91.4, 56, 0.27),
        (1, 'crate', -592.0, -192.0, 140.8, 52, 0.14),
        (1, 'crate', -592.0, -192.0, 142.8, 52, 0.12),
        (1, 'crate', 96.0, 1345.7, 156.8, 54, 0.39),
        (1, 'tough_crate', 432.0, 936.0, 164.9, 55, 0.33),
        (1, 'statue', 0.0, 634.9, 193.0, 0, 0.3),
        (1, 'tough_crate', -272.0, 691.0, 199.0, 58, 0.41),
        (1, 'crate', -48.0, 944.0, 200.9, 58, 0.49),
        (1, 'statue', 232.0, 968.0, 229.1, 0, 0.3),
        (1, 'statue', 768.0, 2192.0, 245.1, 0, 0.3),
        (2, 'crate', -48.0, -944.0, 79.8, 56, 0.12),
        (2, 'crate', -48.0, -944.0, 93.9, 56, 0.46),
        (2, 'crate', -48.0, -944.0, 95.9, 26, 0.23),
        (2, 'crate', -48.0, -944.0, 97.9, 26, 0.12),
        (2, 'tough_crate', 272.0, -700.0, 106.0, 82, 0.4),
        (2, 'tough_crate', -272.0, 691.0, 134.3, 58, 0.35),
        (2, 'crate', 584.0, 192.0, 167.6, 26, 0.44),
        (2, 'tough_crate', 592.5, -308.0, 171.6, 58, 0.12),
        (2, 'crate', 48.0, 944.0, 173.5, 52, 0.12),
        (2, 'crate', 48.0, 944.0, 175.5, 56, 0.49),
        (2, 'crate', 56.0, 1348.0, 177.5, 28, 0.2),
        (2, 'statue', -339.3, 4060.0, 199.6, 0, 0.3),
        (2, 'statue', 232.0, 968.0, 210.8, 0, 0.3),
        (2, 'statue', 114.6, -100.5, 225.8, 0, 0.3),
        (2, 'crate', -48.0, -944.0, 231.0, 58, 0.12),
        (2, 'statue', 0.0, -634.9, 231.9, 0, 0.3),
        (2, 'tough_crate', 592.0, 352.0, 235.0, 58, 0.2),
        (2, 'statue', 184.4, 245.3, 237.1, 0, 0.3),
        (2, 'statue', -184.4, -245.3, 241.0, 0, 0.3),
        (2, 'tough_crate', 592.5, -308.0, 262.3, 60, 0.24),
        (2, 'statue', 187.6, -240.5, 263.2, 0, 0.3),
        (2, 'statue', -187.6, 240.5, 320.7, 0, 0.3),
        (2, 'statue', -232.0, -968.0, 348.0, 0, 0.3),
        (2, 'crate', -48.0, -944.0, 370.3, 42, 0.32),
        (2, 'statue', 1776.0, 1496.0, 401.4, 0, 0.3),
        (2, 'statue', -112.0, 96.0, 416.7, 0, 0.3),
        (2, 'tough_crate', -480.0, -944.0, 430.8, 126, 0.28),
        (2, 'statue', -184.4, -245.3, 448.8, 0, 0.3),
        (2, 'statue', 187.6, -240.5, 454.8, 0, 0.3),
        (2, 'statue', 114.6, -100.5, 464.9, 0, 0.3),
        (2, 'crate', 584.0, 192.0, 470.0, 62, 0.16),
        (2, 'statue', 184.4, 245.3, 470.9, 0, 0.3),
        (2, 'statue', -187.6, 240.5, 522.4, 0, 0.3),
        (2, 'tough_crate', 272.0, -700.0, 529.5, 116, 0.45),
        (2, 'statue', -7008.0, 0.0, 783.6, 0, 0.3),
]

    def _box(self, kind, x, y):
        return min((b for b in GD["breakables"] if b["kind"] == kind),
                   key=lambda b: math.hypot(b["x"] - x, b["y"] - y))

    def test_logged_events_most_pointed_at_boxes_that_did_not_exist(self):
        self.assertEqual(len(self.LOGGED), 49)
        up = [r for r in self.LOGGED if r[4] >= self._box(r[1], r[2], r[3])["first_s"]]
        down = [r for r in self.LOGGED if r not in up]
        self.assertEqual((len(up), len(down)), (11, 38))
        mid = [r for r in down if self._box(r[1], r[2], r[3])["group"] == 2]
        self.assertEqual(len(mid), 24)                       # 10:00 mid room, 'broken' at 1:45-8:50
        self.assertEqual(sum(1 for r in down if r[4] < 180), 20)      # before ANY box exists

    def test_replay_logged_events_take_only_existing_boxes_and_all_of_those_on_the_route(self):
        from deadlock_timers.detect.income import IncomeTracker
        inc = IncomeTracker(GD)
        for team in (0, 1):
            plan = plan_route(GD, "Broadway", team, grid=GRID)
            for match in (1, 2):
                tr = RouteTracker(plan)
                for m, kind, x, y, at, _gain, _conf in self.LOGGED:
                    if m != match:
                        continue
                    b = self._box(kind, x, y)
                    on_route = [s for s in plan.stops if s.dist2d(x, y) <= ROUTE_POLICY["take_r"]]
                    was_up = [s for s in on_route if tr.available(s, at)]
                    got = tr.took_at(x, y, at, at)
                    if not inc.box_up(b, at):                 # the fixed detector would not even report it
                        self.assertIsNone(got, (kind, x, y, at))
                    elif was_up:                              # a real box on the route: the route moves on
                        self.assertIsNotNone(got, (kind, x, y, at))
                        self.assertIn(got.id, [s.id for s in was_up])
                        self.assertNotIn(got.id, [s.id for s in tr.next(at, 100)])
                    else:
                        self.assertIsNone(got)

    # ---- arrival (position-only progress)
    def _ground_trip_stop(self, tr, t):
        return next(s for s in tr.current_trip(t) if abs(s.z - tr.plan.anchor[2]) <= ROUTE_POLICY["roof_dz"])

    def test_arrive_needs_a_dwell_on_a_current_trip_stop(self):
        tr = RouteTracker(plan_route(GD, "York", 0, grid=GRID))
        s = self._ground_trip_stop(tr, 200.0)
        at = (s.members[0][0] + 50, s.members[0][1])
        self.assertIsNone(tr.arrive(at, 200.0))                       # just got here
        self.assertIsNone(tr.arrive(at, 201.0))
        self.assertEqual(tr.arrive(at, 201.6).id, s.id)               # stood 1.5 s: visited
        self.assertEqual(tr.taken_at[s.id], 201.6)
        self.assertNotIn(s.id, [o.id for o in tr.next(202.0, 100)])   # the route moved on at once
        self.assertIn(s.id, [o.id for o in tr.next(201.6 + s.respawn_s + 1, 100)])

    def test_arrive_ignores_walking_past_marker_gaps_and_other_trips(self):
        tr = RouteTracker(plan_route(GD, "York", 0, grid=GRID))
        s = self._ground_trip_stop(tr, 200.0)
        at, far = (s.members[0][0], s.members[0][1]), (s.x + 3000.0, s.y)
        tr.arrive(at, 200.0)
        tr.arrive(far, 200.8)                                         # left: dwell starts over
        self.assertIsNone(tr.arrive(at, 201.6))
        tr.arrive(None, 202.0)
        self.assertIsNone(tr.arrive(at, 206.0))                       # marker lost > 3 s: starts over
        self.assertFalse(tr.taken_at)
        trip = {o.id for o in tr.current_trip(206.0)}
        other = next(o for o in tr.plan.stops if o.id not in trip and o.first_s <= 180)
        for k in range(6):
            self.assertIsNone(tr.arrive((other.members[0][0], other.members[0][1]), 210.0 + k))
        self.assertFalse(tr.taken_at)

    def test_arrive_never_takes_another_level_from_the_street(self):
        """The marker has no height: a tunnel / roof stop is not 'visited' from the lane above/below."""
        for lane, team in self.COMBOS:
            tr = RouteTracker(plan_route(GD, lane, team, grid=GRID))
            for s in tr.plan.stops:
                if abs(s.z - tr.plan.anchor[2]) <= ROUTE_POLICY["roof_dz"] or s.first_s > 600:
                    continue
                tr.queue, tr.trip_of, tr._seen = [s], {s.id: 0}, frozenset(o.id for o in tr.plan.stops)
                for k in range(5):
                    self.assertIsNone(tr.arrive((s.x, s.y), 700.0 + k), s.label())
                break

    def test_took_at_matches_any_box_of_the_cluster(self):
        plan = plan_route(GD, "Broadway", 0, grid=GRID)
        s = max((s for s in plan.stops if s.group == 0), key=lambda s: len(s.members))
        self.assertGreater(len(s.members), 1)
        for i, (x, y) in enumerate(s.members):
            tr = RouteTracker(plan)
            self.assertEqual(tr.took_at(x, y, 200.0 + i, 200.0 + i).id, s.id)

    COMBOS = [(lane, team) for lane in ("York", "Broadway", "Greenwich") for team in (0, 1)]
    # planned value (8 trips, minute 3) with the old zipline-z anchor + symmetric climb cost
    BEFORE = {("York", 0): 342, ("York", 1): 406, ("Broadway", 0): 483, ("Broadway", 1): 440,
              ("Greenwich", 0): 403, ("Greenwich", 1): 371}

    def test_anchor_on_the_ground_and_value_up(self):
        for lane, team in self.COMBOS:
            r = plan_route(GD, lane, team, grid=GRID)
            near = [b["z"] for b in GD["breakables"] if b["z"] >= ROUTE_POLICY["tunnel_z"]
                    and math.hypot(b["x"] - r.anchor[0], b["y"] - r.anchor[1]) <= 1500]
            self.assertLess(abs(r.anchor[2] - statistics.median(near)), 300, (lane, team))
            value = sum(s.value for t in r.trips for s in t)
            self.assertGreater(value, 1.2 * self.BEFORE[(lane, team)], (lane, team))

    def test_climbing_costs_more_than_dropping(self):
        m = Metric(1.5)
        lo, hi = (0.0, 0.0, 0.0), (0.0, 0.0, 500.0)
        self.assertGreater(m(lo, hi), 4 * m(hi, lo))

    def test_labels_unique_and_compass_matches_minimap(self):
        for lane, team in self.COMBOS:
            r = plan_route(GD, lane, team, grid=GRID)
            labels = [s.label() for t in r.trips[:8] for s in t]
            self.assertEqual(len(labels), len(set(labels)), (lane, team, labels))
        a = (0.0, 0.0, 0.0)
        self.assertEqual(bearing(a, (0, 100, 0), 0), "N")
        self.assertEqual(bearing(a, (100, 100, 0), 0), "NE")
        self.assertEqual(bearing(a, (0, -100, 0), 1), "N")      # Archmother: map rotated 180
        self.assertEqual(bearing(a, (100, 0, 0), 1), "W")

    def test_far_landmarks_dropped(self):
        camps = GD["camps"]
        for lane, team in self.COMBOS:
            for s in plan_route(GD, lane, team, grid=GRID).stops:
                if s.landmark:
                    self.assertLessEqual(min(math.hypot(c["x"] - s.x, c["y"] - s.y) for c in camps),
                                         ROUTE_POLICY["landmark_max_r"])

    def test_next_replans_when_queue_has_nothing_available(self):
        tr = RouteTracker(plan_route(GD, "Broadway", 0, grid=GRID))
        tr.next(200)
        for s in tr.queue:                    # leftovers that are all down
            tr.taken_at[s.id] = 199
        tr._last_rebuild = -1e9
        nxt = tr.next(200, 50)
        self.assertTrue(nxt)
        self.assertTrue(all(tr.available(s, 200) for s in nxt))

    def test_undo_never_duplicates(self):
        tr = RouteTracker(plan_route(GD, "Broadway", 0, grid=GRID))
        a = tr.took(200)
        tr.undo()
        tr.took(201)
        tr.undo()
        ids = [s.id for s in tr.queue]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(tr.next(202)[0].id, a.id)

    def test_took_never_lost_to_throttle(self):
        tr = RouteTracker(plan_route(GD, "Greenwich", 1, grid=GRID))
        t = 200.0
        for _ in range(len(tr.plan.stops)):   # hammer took faster than the throttle
            if tr.took(t) is None:
                break
            t += 0.5
        reachable = {s.id for s in tr.plan.stops
                     if tr.plan.dist(tr.plan.anchor, s.p) + tr.plan.dist(s.p, tr.plan.anchor) + s.dwell_u
                     <= ROUTE_POLICY["trip_budget"] and s.first_s <= 200}
        self.assertTrue(reachable <= set(tr.taken_at), reachable - set(tr.taken_at))

    def test_skip_lasts_one_respawn_cycle(self):
        tr = RouteTracker(plan_route(GD, "York", 1, grid=GRID))
        s = tr.skip(200)
        for t in (205, 211, 240, 300, 200 + s.respawn_s - 1):
            tr.took(t)                         # rebuilds happen; skip must hold
            self.assertNotIn(s.id, [o.id for o in tr.next(t, 100)], t)
        self.assertIn(s.id, [o.id for o in tr.next(200 + s.respawn_s + 1, 100)])

    def test_respawned_stop_replanned_at_trip_boundary(self):
        tr = RouteTracker(plan_route(GD, "Broadway", 1, grid=GRID))
        best = tr.took(200)                    # head of the best trip
        while tr._active is not None:          # finish that trip -> boundary replan
            tr.took(201)
        self.assertNotIn(best.id, [s.id for s in tr.queue])
        t = 200 + best.respawn_s + 1           # best is back; most others still up
        tr.next(t)
        self.assertIn(tr.trip_of.get(best.id), (0, 1))   # back near the front, not after the cycle
        self.assertTrue(all(tr.eligible(s, t) for s in tr.next(t, 50)))

    def test_replan_is_fast(self):
        r = plan_route(GD, "Broadway", 0, grid=GRID)
        t0 = time.perf_counter()
        for _ in range(10):
            plan_trips(r.stops, r.anchor, ROUTE_POLICY, r.dist)
        self.assertLess((time.perf_counter() - t0) / 10, 0.05)

    def test_took_nearest_marks_kth(self):
        tr = RouteTracker(plan_route(GD, "Broadway", 0, grid=GRID))
        second = tr.next(200, 3)[1]
        self.assertEqual(tr.took_nearest(200, 2).id, second.id)
        self.assertIn(second.id, tr.taken_at)
        self.assertIsNone(tr.took_nearest(200, 999))

    def test_value_grows_with_time(self):
        from deadlock_timers.routes import stop_value
        self.assertGreater(stop_value({"crate": 1}, 20), stop_value({"crate": 1}, 3))
        self.assertAlmostEqual(stop_value({"tough_crate": 1}, 3), 48.0)


class IntelTests(unittest.TestCase):
    ITEMS = {1: {"name": "Good", "tier": 1, "cost": 800}, 2: {"name": "Bad", "tier": 2, "cost": 1600},
             3: {"name": "Rare", "tier": 3, "cost": 3200}, 4: {"name": "Neutral", "tier": 1, "cost": 800}}

    def rows(self, spec):
        return [{"item_id": i, "wins": w, "matches": n} for i, (w, n) in spec.items()]

    def test_lift_cancels_wealth_bias_and_ranks(self):
        # hero 50% overall, 45% in matchup. Item 4 is +5% in both (pure wealth bias) -> ~0 lift
        base = self.rows({1: (5000, 10000), 2: (5500, 10000), 3: (60, 100), 4: (5500, 10000)})
        vs = self.rows({1: (5200, 10000), 2: (4000, 10000), 3: (150, 200), 4: (5000, 10000)})
        picks = score_items(base, vs, 0.50, 0.45, self.ITEMS, hero_matches=100000)
        by = {p.name: p for p in picks}
        self.assertAlmostEqual(by["Neutral"].lift, 0.0, delta=0.002)
        self.assertGreater(by["Good"].lb, 0)                     # +7% lift, big n
        self.assertLess(by["Bad"].ub, 0)
        self.assertNotIn("Rare", by)                             # pick rate 0.1% < 2%
        self.assertEqual(picks[0].name, "Good")

    def test_small_sample_never_beats_solid_one(self):
        items = {1: {"name": "Solid", "tier": 1, "cost": 1}, 2: {"name": "Lucky", "tier": 1, "cost": 1}}
        base = self.rows({1: (5000, 10000), 2: (1000, 2000)})
        # lucky: 60% on 160 games (raw lift +10%, but within noise); a huge, significant
        # edge (e.g. 75%/160, z~6) SHOULD win - that is real signal, not luck
        vs = self.rows({1: (5300, 10000), 2: (96, 160)})
        picks = score_items(base, vs, 0.5, 0.5, items, hero_matches=20000)
        self.assertEqual([p.name for p in picks if p.lb > 0][0], "Solid")

    def test_enemy_spikes_pick_common_tier3plus_before_cap_sorted_by_time(self):
        from deadlock_timers.intel import enemy_spikes
        items = {1: {"name": "Cheap", "tier": 1}, 2: {"name": "Core", "tier": 2}, 3: {"name": "Big", "tier": 3},
                 4: {"name": "Rare", "tier": 3}, 5: {"name": "Huge", "tier": 4}, 6: {"name": "Late", "tier": 4}}
        rows = [{"item_id": 1, "matches": 900, "avg_buy_time_s": 60},
                {"item_id": 2, "matches": 600, "avg_buy_time_s": 500},
                {"item_id": 3, "matches": 400, "avg_buy_time_s": 900},
                {"item_id": 4, "matches": 50, "avg_buy_time_s": 200},
                {"item_id": 5, "matches": 300, "avg_buy_time_s": 700},
                {"item_id": 6, "matches": 800, "avg_buy_time_s": 2100}]   # too late for a lane spike
        sp = enemy_spikes(rows, "Haze", 1000, items)
        self.assertEqual([x.item for x in sp], ["Huge", "Big"])      # tier>=3, >=25%, <=25:00, by time
        self.assertEqual(enemy_spikes(rows, "Haze", None, items), [])

    def test_offline_uses_stale_cache_then_none(self):
        with tempfile.TemporaryDirectory() as d:
            calls = []

            def ok(url):
                calls.append(url)
                return [{"x": 1}]

            def boom(url):
                raise OSError("offline")
            pol = dict(INTEL_POLICY, cache_ttl_s=0)
            self.assertEqual(Api(fetch=ok, pol=pol, cache_dir=d).get("a"), [{"x": 1}])
            self.assertEqual(Api(fetch=boom, pol=pol, cache_dir=d).get("a"), [{"x": 1}])  # stale
            self.assertIsNone(Api(fetch=boom, pol=pol, cache_dir=d).get("b"))

    def test_service_degrades_offline(self):
        with tempfile.TemporaryDirectory() as d:
            def boom(url):
                raise OSError("offline")
            s = IntelService(GD, api=Api(fetch=boom, cache_dir=d))
            r = s.analyze(s.hero_id("Haze"), [s.hero_id("Abrams")])
            self.assertFalse(r.ok)
            self.assertTrue(r.lines())

    def test_pure_noise_rarely_yields_buy(self):
        """42 null items (true WR identical everywhere): Bonferroni + min effect
        must keep false BUYs out of >=90% of queries."""
        import random
        from deadlock_timers.intel import classify
        rng = random.Random(1234)

        def binom(n, p):  # normal approx is exact enough at n>=150 and keeps the test fast
            return min(n, max(0, round(rng.gauss(n * p, (n * p * (1 - p)) ** 0.5))))
        items = {i: {"name": f"I{i}", "tier": 1 + i % 3, "cost": 800} for i in range(42)}
        hits = weak_hits = 0
        for _ in range(50):
            base, vs = [], []
            for i in range(42):
                p = rng.uniform(0.44, 0.56)
                nb, nv = rng.randint(3000, 40000), rng.randint(150, 4000)
                base.append({"item_id": i, "matches": nb, "wins": binom(nb, p)})
                vs.append({"item_id": i, "matches": nv, "wins": binom(nv, p)})
            buy, weak = classify(score_items(base, vs, 0.5, 0.5, items, hero_matches=100000))
            hits += bool(buy)
            weak_hits += bool(weak)
        self.assertLessEqual(hits, 5)
        self.assertLessEqual(weak_hits, 5)

    def test_high_tier_and_tiny_effects_excluded(self):
        from deadlock_timers.intel import classify
        items = {1: {"name": "T4", "tier": 4, "cost": 6400}, 2: {"name": "Tiny", "tier": 1, "cost": 800}}
        base = self.rows({1: (50000, 100000), 2: (500000, 1000000)})
        vs = self.rows({1: (60000, 100000), 2: (503000, 1000000)})      # T4 +10%, Tiny +0.3% (significant)
        picks = score_items(base, vs, 0.5, 0.5, items, hero_matches=2000000)
        self.assertEqual([p.name for p in picks], ["Tiny"])           # tier 4 never a candidate
        self.assertGreater(picks[0].lb, 0)
        self.assertEqual(classify(picks)[0], [])                       # below min_effect

    def test_stale_cache_age_cap_and_note(self):
        import os
        import time
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            pol = dict(INTEL_POLICY, cache_ttl_s=0)
            Api(fetch=lambda url: [1], pol=pol, cache_dir=d).get("a")
            f = next(p for p in Path(d).iterdir() if p.name.endswith(".json"))
            old = time.time() - 3 * 86400
            os.utime(f, (old, old))

            def boom(url):
                raise OSError("offline")
            api = Api(fetch=boom, pol=pol, cache_dir=d)
            self.assertEqual(api.get("a"), [1])
            self.assertTrue(api.last_stale)
            self.assertAlmostEqual(api.last_age_s / 86400, 3, delta=0.01)
            old = time.time() - 8 * 86400
            os.utime(f, (old, old))
            self.assertIsNone(api.get("a"))                            # > max_stale_s
            os.utime(f, None)
            f.write_text("{corrupt")
            self.assertIsNone(Api(fetch=boom, pol=dict(pol, cache_ttl_s=3600), cache_dir=d).get("a"))
            self.assertFalse([p for p in os.listdir(d) if p.endswith(".tmp")])

    def _service(self, counters_for):
        """IntelService over a fake API: counters_for = enemy ids with a counter row."""
        s = IntelService(GD, api=None)
        hid, calls = s.hero_id("Haze"), []
        item = next(i for i in GD["items"] if i["tier"] == 1)

        class FakeApi:
            def get_meta(self, path, **kw):
                calls.append((path, kw))
                if path == "analytics/hero-counter-stats":
                    return [dict(hero_id=hid, enemy_hero_id=e, wins=500, matches_played=1000, networth=1,
                                 enemy_networth=1) for e in counters_for], 5 * 86400, True
                if path == "analytics/hero-stats":
                    return [dict(hero_id=hid, wins=5000, matches=10000)], 0.0, False
                return [dict(item_id=item["id"], wins=600, matches=1000, avg_buy_time_s=300)], 0.0, False
        s.api = FakeApi()
        return s, calls

    def test_vs_query_uses_only_enemies_with_counter_rows(self):
        s_id, other = GD["heroes"][0]["id"], GD["heroes"][1]
        s, calls = self._service([s_id])
        r = s.analyze(s.hero_id("Haze"), [s_id, other["id"]])
        vs_q = [kw for p, kw in calls if p == "analytics/item-stats" and "enemy_hero_ids" in kw]
        self.assertEqual(vs_q[0]["enemy_hero_ids"], str(s_id))
        self.assertIn(other["name"], r.note)
        self.assertIn("cached 5d ago (offline)", r.note)
        spike_q = [kw for p, kw in calls if p == "analytics/item-stats" and kw.get("hero_ids") != s.hero_id("Haze")]
        self.assertTrue(spike_q and all("max_bought_at_s" not in kw for kw in spike_q))
        self.assertTrue(any("WR when laning vs" in line for line in r.lines()))
        self.assertTrue(r.scored)

    def test_no_survivors_says_so(self):
        from deadlock_timers.intel import Intel
        self.assertIn("no clear counter items", Intel("Haze", scored=True).lines())
        self.assertNotIn("no clear counter items", Intel("Haze").lines())

    def test_resolve_reports_unknown_names(self):
        s = IntelService(GD, api=Api(fetch=lambda u: None, cache_dir=tempfile.mkdtemp()))
        ids, unknown = s.resolve(["Abrams", " haze ", "", "Abram", None])
        self.assertEqual(ids, [s.hero_id("Abrams"), s.hero_id("Haze")])
        self.assertEqual(unknown, ["Abram"])


if __name__ == "__main__":
    unittest.main()


class TripLifecycleTests(unittest.TestCase):
    """player feedback: "Could it also make sure it closes when i have walked the route". A scripted walk (player
    positions over time + takes), ticking like the app: arrive() then shown() every 0.5 s."""

    def setUp(self):
        self.tr = RouteTracker(plan_route(GD, "York", 0, grid=GRID))
        self.a = self.tr.plan.anchor[:2]
        self.t = 200.0
        self.events = []

    def tick(self, xy, dt=0.5):
        self.t += dt
        self.tr.arrive(xy, self.t)
        trip, ev = self.tr.shown(self.t, xy)
        if ev:
            self.events.append(ev)
        return trip

    def walk(self, frm, to, steps=6):
        for k in range(1, steps + 1):
            f = k / steps
            trip = self.tick((frm[0] + f * (to[0] - frm[0]), frm[1] + f * (to[1] - frm[1])))
        return trip

    def far(self, d=3500.0):
        """A point d units from the anchor, on the side away from the trip (towards your base)."""
        trip = self.tr.current_trip(self.t)
        cx = sum(s.x for s in trip) / len(trip)
        cy = sum(s.y for s in trip) / len(trip)
        L = math.hypot(cx - self.a[0], cy - self.a[1]) or 1.0
        return (self.a[0] - (cx - self.a[0]) / L * d, self.a[1] - (cy - self.a[1]) / L * d)

    def walk_the_trip(self, trip):
        pos, seen = self.a, []
        while trip:
            s = trip[0]
            seen.append({o.id for o in trip})
            spot = s.members[0]
            self.walk(pos, spot)
            pos = spot
            if abs(s.z - self.tr.plan.anchor[2]) > ROUTE_POLICY["roof_dz"]:
                self.tr.took_at(spot[0], spot[1], self.t, self.t)       # other level: the detector's box event
            trip = self.tick(pos)
            for _ in range(5):                                       # stand there: arrival dwell
                if not trip or trip[0].id != s.id:
                    break
                trip = self.tick(pos)
        return pos, seen

    def test_shows_advances_closes_holds_and_reopens_only_on_a_new_trip(self):
        trip = self.tick(self.a)
        self.assertEqual(self.events, ["open"])
        first = {s.id for s in trip}
        self.assertTrue(first)
        pos, seen = self.walk_the_trip(trip)
        self.assertEqual(seen[0], first)
        for a, b in zip(seen, seen[1:]):                             # advances: one stop fewer each time
            self.assertLess(b, a)
        self.assertEqual(self.events, ["open", "done"])
        self.assertTrue(all(i in self.tr.taken_at for i in first))
        # leftovers are up, but nothing pops: he stays out in the jungle past the hold
        self.assertTrue(self.tr.current_trip(self.t))
        out = self.far()
        self.walk(pos, out)
        while self.t < 299.0:
            self.assertEqual(self.tick(out), [])
        self.assertGreater(self.t - 230.0, ROUTE_POLICY["post_trip_hold_s"])
        self.assertEqual(self.events, ["open", "done"])
        # 5:00: the group-1 boxes spawn -> a genuinely new trip, with a new box in it
        trip = self.walk(out, out, 4)
        self.assertEqual(self.events[-1], "new")
        self.assertTrue(any(s.first_s == 300.0 for s in trip))

    def test_back_in_lane_after_the_hold_opens_the_next_trip(self):
        pos, _ = self.walk_the_trip(self.tick(self.a))
        self.assertEqual(self.events, ["open", "done"])
        done_at = self.t
        trip = self.walk(pos, self.a)                                # walking back: still closed
        self.assertEqual(trip, [])
        while self.t < done_at + ROUTE_POLICY["post_trip_hold_s"] - 0.6:
            self.assertEqual(self.tick(self.a), [])
        for _ in range(3):
            trip = self.tick(self.a)
        self.assertEqual(self.events[-1], "again")
        self.assertTrue(trip)
        self.assertFalse({s.id for s in trip} & set(self.tr.taken_at))

    def test_waiting_for_the_wave_in_lane_never_closes_it(self):
        trip = self.tick(self.a)
        ids = {s.id for s in trip}
        for k in range(80):                                          # 40 s pacing up and down the lane
            dx = 600.0 * math.sin(k / 5.0)
            trip = self.tick((self.a[0] + dx, self.a[1] - dx))
            self.assertEqual({s.id for s in trip}, ids)
        self.assertEqual(self.events, ["open"])

    def test_walking_away_closes_skips_and_undo_restores(self):
        trip = self.tick(self.a)
        ids = {s.id for s in trip}
        out = self.far(6000.0)
        trip = self.walk(self.a, out, 20)                            # 10 s walking away (recall / rotate)
        self.assertEqual(trip, [])
        self.assertEqual(self.events, ["open", "abandon"])
        self.assertTrue(ids <= set(self.tr.skipped))
        self.assertEqual(self.tick(out), [])                         # stays closed
        self.tr.undo()                                               # Num0
        self.assertFalse(ids & set(self.tr.skipped))
        self.assertEqual({s.id for s in self.tick(out)}, ids)        # the same trip is back
        self.assertEqual({s.id for s in self.tick(out)}, ids)        # ... and not abandoned again at once

    def test_undo_of_the_last_take_reopens_that_stop(self):
        pos, _ = self.walk_the_trip(self.tick(self.a))
        self.assertEqual(self.events[-1], "done")
        s = self.tr.undo()
        trip = self.tick(self.far())
        self.assertEqual([o.id for o in trip], [s.id])

    def test_skips_close_it_too(self):
        trip = self.tick(self.a)
        for _ in trip:
            self.tr.skip(self.t)
        self.assertEqual(self.tick(self.a), [])
        self.assertEqual(self.events, ["open", "done"])


class ChainModeTests(unittest.TestCase):
    """player feedback: "show a box route as a long line, not some optimal 15s trip. It should chain boxes like the
    pros go get them, no matter what. Also, only show routes for boxes when i have broken boxes within
    15 s or some." -> RouteTracker.chain: only while boxing, known chain first, else greedy nearest-next."""

    def setUp(self):
        self.tr = RouteTracker(plan_route(GD, "York", 0, grid=GRID))
        self.tr.known = []                                   # greedy unless a test sets a known chain

    def first_break(self, t=200.0):
        a = self.tr.plan.anchor
        s = min((o for o in self.tr.plan.stops if self.tr.available(o, t)),
                key=lambda o: o.dist2d(a[0], a[1]))
        self.assertIsNotNone(self.tr.took_at(s.members[0][0], s.members[0][1], t, t))
        return s

    def test_trigger_window(self):
        a = self.tr.plan.anchor[:2]
        self.assertEqual(self.tr.chain(200.0, a), [])         # boxes up, but you are not boxing: hidden
        s = self.first_break(200.0)
        self.assertTrue(self.tr.chain(201.0, (s.x, s.y)))
        self.assertTrue(self.tr.chain(200.0 + ROUTE_POLICY["box_active_s"] - 0.5, (s.x, s.y)))
        self.assertEqual(self.tr.chain(200.0 + ROUTE_POLICY["box_active_s"] + 0.5, (s.x, s.y)), [])   # lapsed
        nxt = self.tr.chain(201.0, (s.x, s.y))                # a new break reopens it at once
        self.tr.took_at(nxt[0].members[0][0], nxt[0].members[0][1], 230.0, 230.0)
        self.assertTrue(self.tr.chain(231.0, (nxt[0].x, nxt[0].y)))

    def test_greedy_chain_is_long_and_nearest_next(self):
        s = self.first_break()
        xy = (s.x, s.y)
        ch = self.tr.chain(201.0, xy)
        self.assertGreater(len(ch), ROUTE_POLICY["max_stops_per_trip"])     # not a 4-stop 20 s trip
        self.assertNotIn(s.id, [o.id for o in ch])                            # broken: off the line
        d = self.tr.plan.dist
        walk = self.tr._walk_from(xy, [o for o in self.tr.plan.stops if self.tr.available(o, 201.0)])
        self.assertEqual(ch[0].id, min(walk, key=lambda i: (walk[i], i)))     # nearest walk from you first
        left = {o.id: o for o in self.tr.plan.stops if self.tr.available(o, 201.0)}
        left.pop(ch[0].id)
        for a, b in zip(ch, ch[1:]):                                          # then nearest-next
            best = min(left.values(), key=lambda o: (d(a.p, o.p), o.id))
            self.assertEqual(b.id, best.id)
            left.pop(b.id)
        self.assertLessEqual(len(ch), ROUTE_POLICY["chain_max"])
        self.assertLessEqual(self.tr.chain_eta_s(ch[1:], None), ROUTE_POLICY["chain_max_s"])

    def test_known_chain_is_preferred_from_its_point_nearest_you(self):
        import sys
        import types
        s = self.first_break()
        up = [o for o in self.tr.plan.stops if self.tr.available(o, 201.0)]
        far_first = sorted(up, key=lambda o: -o.dist2d(s.x, s.y))[:3]          # a deliberately non-greedy order
        near = min(up, key=lambda o: o.dist2d(s.x, s.y))
        order = far_first + [near] + [o for o in up if o not in far_first and o is not near][:2]
        fake = types.ModuleType("deadlock_timers.known_routes")
        fake.chain_for = lambda lane, team: [{"x": o.members[0][0], "y": o.members[0][1]} for o in order]
        old = sys.modules.get("deadlock_timers.known_routes")
        sys.modules["deadlock_timers.known_routes"] = fake
        import deadlock_timers as pkg
        had = getattr(pkg, "known_routes", None)
        pkg.known_routes = fake
        try:
            self.tr.known = None
            ch = self.tr.chain(201.0, (s.x, s.y))
        finally:
            if old is None:
                sys.modules.pop("deadlock_timers.known_routes", None)
            else:
                sys.modules["deadlock_timers.known_routes"] = old
            if had is None:
                delattr(pkg, "known_routes")
            else:
                pkg.known_routes = had
        self.assertEqual(self.tr.known, [o.id for o in order])
        self.assertEqual(ch[0].id, near.id)                    # starts at the known point nearest you ...
        k = order.index(near)
        known_tail = [o.id for o in order[k + 1:]]
        got = [o.id for o in ch[1:1 + len(known_tail)]]
        self.assertEqual(got, known_tail[:len(got)])           # ... and follows the known order

    def test_takes_drop_off_and_the_chain_re_extends(self):
        s = self.first_break()
        ch = self.tr.chain(201.0, (s.x, s.y))
        n0 = len(ch)
        same = self.tr.chain(202.0, (s.x + 40, s.y))           # walking along it: same line (sticky)
        self.assertEqual([o.id for o in same], [o.id for o in ch])
        nxt = ch[0]
        self.tr.took_at(nxt.members[0][0], nxt.members[0][1], 205.0, 205.0)
        ch2 = self.tr.chain(205.5, (nxt.x, nxt.y))
        self.assertNotIn(nxt.id, [o.id for o in ch2])          # gone at once
        self.assertGreaterEqual(len(ch2), min(n0, len(ch) - 1))   # and re-extended from there
        self.assertTrue(self.tr.active(219.0))                 # the window restarts at every break

    def test_arrival_on_the_line_counts_as_a_break(self):
        s = self.first_break()
        ch = self.tr.chain(201.0, (s.x, s.y))
        g = next(o for o in ch if abs(o.z - self.tr.plan.anchor[2]) <= ROUTE_POLICY["roof_dz"])
        at = (g.members[0][0] + 30, g.members[0][1])
        self.assertIsNone(self.tr.arrive(at, 210.0, among=ch))
        self.assertEqual(self.tr.arrive(at, 211.6, among=ch).id, g.id)
        self.assertEqual(self.tr.last_break[1], g.id)

    def test_nearby_lists_up_boxes_around_you_nearest_first(self):
        a = self.tr.plan.anchor[:2]
        near = self.tr.nearby(200.0, a)
        self.assertTrue(near)
        ws = [w for _, w in near]
        self.assertEqual(ws, sorted(ws))
        for s, _ in near:
            self.assertLessEqual(s.dist2d(*a), ROUTE_POLICY["nearby_r"])
        s0 = near[0][0]
        self.tr.took_at(s0.members[0][0], s0.members[0][1], 200.0, 200.0)
        self.assertNotIn(s0.id, [s.id for s, _ in self.tr.nearby(200.5, a)])
        self.assertEqual(self.tr.nearby(150.0, a), [])          # nothing spawned yet
