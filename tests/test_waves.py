"""Trooper wave timing model (deadlock_timers/waves.py): schedule from the game files,
per-lane arrivals, the unpushed meeting point, the leave/return helper - and the two
validations research/waves.md reports (box-route research, minimap screenshots)."""
import copy
import json
import math
import unittest
from pathlib import Path

from deadlock_timers import waves as W

ROOT = Path(__file__).resolve().parent.parent
LANES = ("York", "Broadway", "Greenwich")

# Lead trooper dot of a wave on the zipline, read off the player's calibration screenshots
# (2026-11-28, build 6883): (file HHMMSS, HUD clock s, team of the wave as drawn with the
# viewer's base at the bottom = team 0 frame, lane, distance from that team's base).
# The HUD clock shows whole seconds, so the true time is clock + 0..1 s.
SHOTS = (
    ("190125", 79, 0, "York", 2861), ("190125", 79, 1, "Broadway", 3459),
    ("190125", 79, 1, "Greenwich", 2906), ("190125", 79, 1, "York", 2979),
    ("190205", 119, 1, "Greenwich", 11290),
    ("164044", 566, 0, "Broadway", 8939), ("164044", 566, 1, "York", 7548),
    ("164044", 566, 1, "Greenwich", 7617), ("164044", 566, 1, "Broadway", 9269),
    ("211644", 142, 0, "York", 4655), ("211644", 142, 1, "York", 4733),
    ("211644", 142, 1, "Broadway", 6423),
    ("211818", 236, 0, "Broadway", 9233), ("211818", 236, 1, "Broadway", 9211),
    ("232936", 172, 0, "York", 4590), ("232936", 172, 0, "Greenwich", 4791),
    ("232936", 172, 1, "Greenwich", 4627), ("232936", 172, 1, "York", 4685),
    ("232936", 172, 1, "Broadway", 6489),
)


class Schedule(unittest.TestCase):
    def test_first_wave_and_30s_cadence(self):
        self.assertEqual(W.wave_spawn_times(0, 130), [(0, 16.0), (1, 46.0), (2, 76.0), (3, 106.0)])
        self.assertEqual(W.spawn_time(5), 166.0)
        self.assertEqual(W.wave_index_at(15.9), -1)
        self.assertEqual(W.wave_index_at(16.0), 0)
        self.assertEqual(W.wave_index_at(75.9), 1)

    def test_interval_shortens_at_20_and_35_minutes(self):
        self.assertEqual([W.interval_at(t) for t in (0, 1199, 1200, 2099, 2100, 4000)],
                         [30.0, 30.0, 25.0, 25.0, 20.0, 20.0])
        ts = [t for _k, t in W.wave_spawn_times(1150, 1300)]
        self.assertEqual([b - a for a, b in zip(ts, ts[1:])], [30.0, 30.0, 25.0, 25.0, 25.0])
        ts = [t for _k, t in W.wave_spawn_times(2080, 2180)]
        self.assertEqual([b - a for a, b in zip(ts, ts[1:])], [25.0, 20.0, 20.0, 20.0])

    def test_range_is_inclusive_and_indices_are_stable(self):
        for k, t in W.wave_spawn_times(0, 3000):
            self.assertEqual(W.spawn_time(k), t)
            self.assertEqual(W.wave_index_at(t), k)
        self.assertEqual(W.wave_spawn_times(46, 46), [(1, 46.0)])
        self.assertEqual(W.wave_spawn_times(47, 75), [])

    def test_anchor_rephases_on_an_observed_spawn(self):
        self.assertEqual(W.wave_spawn_times(0, 80, anchor=48.5), [(0, 18.5), (1, 48.5), (2, 78.5)])
        self.assertEqual(W.spawn_time(3, anchor=104.0), 104.0)
        self.assertEqual(W.wave_index_at(47.0, anchor=48.5), 0)

    def test_composition_gets_a_melee_trooper_at_5_minutes(self):
        self.assertEqual(W.composition(0), {"ranged": 3, "medic": 1, "melee": 0})
        self.assertEqual(W.composition(300), {"ranged": 2, "medic": 1, "melee": 1})
        for t in (0, 299, 300, 2400):
            self.assertEqual(sum(W.composition(t).values()), W.WAVE_POLICY["troopers_per_wave"])

    def test_wave_value_matches_the_income_research(self):
        # research/strategy.md 2.1: one wave is ~210 souls for one laner of a duo, ~400 for the lane
        self.assertAlmostEqual(W.wave_value(0, players=1), 400.0)
        self.assertAlmostEqual(W.wave_value(180, players=2), 4 * 106 * 0.54)
        self.assertTrue(205 <= W.wave_value(180) <= 235)
        self.assertGreater(W.wave_value(600), W.wave_value(180))

    def test_bad_input_is_a_value_error(self):
        for call in (lambda: W.spawn_time(-1), lambda: W.lane_geom("Park"),
                     lambda: W.drop_dist("York", 2), lambda: W.drop_dist("York", 0, ["t9"]),
                     lambda: W.arrival_time("York", 0, 1), lambda: W.arrival_time("York", 0, 1, 5, (0, 0))):
            with self.assertRaises(ValueError):
                call()


class Geometry(unittest.TestCase):
    def test_each_teams_distances_add_up_to_the_lane(self):
        for lane in LANES:
            g = W.lane_geom(lane)
            self.assertAlmostEqual(W.center_dist(lane, 0) + W.center_dist(lane, 1), g.length)
            x, y, _z = g.at(g.center)
            self.assertAlmostEqual(y, 0.0, delta=1.0)
            self.assertAlmostEqual(g.project((x, y)), g.center, delta=1.0)

    def test_team_0_starts_at_the_southern_base_in_every_lane(self):
        for lane in LANES:
            g = W.lane_geom(lane)
            self.assertLess(g.pts[0][1], -10000)
            self.assertGreater(g.pts[-1][1], 10000)
        self.assertEqual(W.lane_geom("york").name, "York")

    def test_the_map_is_point_symmetric_so_the_long_lane_swaps_sides(self):
        # Hidden King's base sits west of centre: York is its short lane, Greenwich its long one
        self.assertLess(W.center_dist("York", 0), W.center_dist("Greenwich", 0))
        self.assertAlmostEqual(W.center_dist("York", 0), W.center_dist("Greenwich", 1), delta=300)
        self.assertAlmostEqual(W.center_dist("Greenwich", 0), W.center_dist("York", 1), delta=300)
        self.assertAlmostEqual(W.center_dist("Broadway", 0), W.center_dist("Broadway", 1), delta=50)

    def test_waves_leave_the_zipline_at_the_lane_centre(self):
        for lane in LANES:
            for team in (0, 1):
                gap = W.center_dist(lane, team) - W.drop_dist(lane, team)
                self.assertTrue(0 <= gap <= 400, (lane, team, gap))

    def test_towers_sit_between_base_and_centre_walker_behind_guardian(self):
        for lane in LANES:
            for team in (0, 1):
                t1, t2 = W.tower_dist(lane, team, 1), W.tower_dist(lane, team, 2)
                self.assertTrue(0 < t2 < t1 < W.center_dist(lane, team), (lane, team, t2, t1))
                self.assertTrue(1500 <= W.center_dist(lane, team) - t1 <= 2300)

    def test_dead_towers_move_the_drop_point_the_right_way(self):
        for lane in LANES:
            for team in (0, 1):
                base = W.drop_dist(lane, team)
                self.assertGreater(W.drop_dist(lane, team, ["enemy_t1"]), base)
                self.assertGreater(W.drop_dist(lane, team, ["enemy_t1", "enemy_t2"]),
                                   W.drop_dist(lane, team, ["enemy_t1"]))
                self.assertLess(W.drop_dist(lane, team, ["own_t1"]), base)
                self.assertLess(W.drop_dist(lane, team, ["own_t1", "own_t2"]),
                                W.drop_dist(lane, team, ["own_t1"]))


class Arrivals(unittest.TestCase):
    def test_zip_time_grows_with_distance_and_the_first_wave_is_faster(self):
        for lane in LANES:
            for team in (0, 1):
                ts = [W.zip_time(lane, team, d) for d in range(0, 16000, 500)]
                self.assertEqual(ts, sorted(ts))
                self.assertEqual(ts[0], 0.0)
                d = W.drop_dist(lane, team)
                self.assertLess(W.zip_time(lane, team, d, first_wave=True), W.zip_time(lane, team, d))

    def test_broadway_lands_first_the_long_outer_lane_last(self):
        z = {(lane, team): W.lane_summary(lane, team)["zip_s"] for lane in LANES for team in (0, 1)}
        self.assertTrue(13 <= z[("Broadway", 0)] <= 15.5)
        self.assertTrue(17 <= z[("York", 0)] <= 19)
        self.assertTrue(19 <= z[("Greenwich", 0)] <= 21)
        self.assertAlmostEqual(z[("York", 0)], z[("Greenwich", 1)], delta=0.5)
        self.assertAlmostEqual(z[("Greenwich", 0)], z[("York", 1)], delta=0.5)

    def test_arrival_on_the_zipline_then_on_foot(self):
        d = W.drop_dist("York", 0)
        a = W.arrival_time("York", 0, 3, dist=5000)
        self.assertEqual((a.mode, a.deterministic, a.wave), ("zip", True, 3))
        self.assertAlmostEqual(a.t, W.spawn_time(3) + W.zip_time("York", 0, 5000))
        b = W.arrival_time("York", 0, 3, dist=d + 1240)       # 1240 units past the drop point
        self.assertEqual((b.mode, b.deterministic), ("walk", False))
        self.assertAlmostEqual(b.t, W.land_time("York", 0, 3) + 1240 / 248.0)

    def test_point_and_distance_agree(self):
        g = W.lane_geom("Greenwich")
        p = g.at(9000.0)
        self.assertAlmostEqual(W.arrival_time("Greenwich", 0, 2, point=p).t,
                               W.arrival_time("Greenwich", 0, 2, dist=9000.0).t, places=3)
        self.assertAlmostEqual(W.arrival_time("Greenwich", 1, 2, point=p).t,
                               W.arrival_time("Greenwich", 1, 2, dist=g.length - 9000.0).t, places=3)

    def test_unpushed_waves_meet_at_the_centre_when_the_later_one_lands(self):
        for lane in LANES:
            for k in (0, 1, 7, 45):
                m = W.meeting(lane, k)
                self.assertLess(abs(m.offset), 300, (lane, k, m.offset))
                self.assertAlmostEqual(m.t, max(W.land_time(lane, 0, k), W.land_time(lane, 1, k)), delta=1.5)
                self.assertTrue(m.deterministic)
                self.assertLess(math.hypot(m.point[0] - W.lane_geom(lane).at(W.lane_geom(lane).center)[0],
                                           m.point[1]), 320)
        self.assertEqual(W.meeting_point("Broadway")[:2], W.meeting("Broadway", 1).point[:2])

    def test_meeting_is_the_same_whichever_team_asks(self):
        for lane in LANES:
            a = W.arrival_time(lane, 0, 4, dist=W.drop_dist(lane, 0))
            b = W.arrival_time(lane, 1, 4, dist=W.drop_dist(lane, 1))
            self.assertTrue(a.deterministic and b.deterministic)
            self.assertAlmostEqual(W.meeting(lane, 4).t, max(a.t, b.t), delta=1.5)

    def test_a_fallen_enemy_guardian_moves_the_meeting_point_forward(self):
        for lane in LANES:
            self.assertGreater(W.meeting(lane, 9, dead=["enemy_t1"]).offset, W.meeting(lane, 9).offset)
            self.assertLess(W.meeting(lane, 9, dead=["own_t1"]).offset, W.meeting(lane, 9).offset)

    def test_next_wave_in_lane_is_the_first_meet_not_before_t(self):
        for lane in LANES:
            for t in (0.0, 20.0, 150.0, 151.0, 599.9, 1230.0, 2500.0):
                m = W.next_wave_in_lane(lane, t)
                self.assertGreaterEqual(m.t, t)
                if m.wave:
                    self.assertLess(W.meeting(lane, m.wave - 1).t, t)

    def test_enemy_wave_needs_a_few_more_seconds_to_reach_the_guardian(self):
        for lane in LANES:
            for team in (0, 1):
                hit = W.next_wave_at_tower(lane, team, 100.0)
                self.assertFalse(hit.deterministic)                 # only if nothing stops it
                self.assertGreaterEqual(hit.t, 100.0)
                land = W.land_time(lane, 1 - team, hit.wave)
                self.assertTrue(4 <= hit.t - land <= 9, (lane, team, hit.t - land))
                walker = W.next_wave_at_tower(lane, team, hit.t, tier=2)      # same wave, walking on
                self.assertEqual(walker.wave, hit.wave)
                self.assertTrue(5 < walker.t - hit.t < 25, (lane, team, walker.t - hit.t))


class SafeWindow(unittest.TestCase):
    def test_a_short_trip_after_the_wave_costs_nothing(self):
        m = W.meeting("York", 5)                                    # the wave that meets ~3:05
        t = m.t - 20                                                # previous wave shoved, leaving
        w = W.safe_window("York", 0, t, 20)
        self.assertEqual((w.waves_missed, w.waves_lost, w.souls_at_risk), (0, 0.0, 0.0))
        self.assertAlmostEqual(w.next_meet, m.t)
        self.assertAlmostEqual(w.latest_return, m.t + W.WAVE_POLICY["grace_s"])
        self.assertAlmostEqual(w.max_trip_s, 25.0)
        self.assertAlmostEqual(w.hard_return, m.t + W.WAVE_POLICY["fight_s"])

    def test_a_minute_away_misses_a_wave_and_part_of_the_next(self):
        m = W.meeting("York", 5)
        w = W.safe_window("York", 0, m.t - 20, 60)
        self.assertEqual(w.waves_missed, 1)
        self.assertTrue(1.0 < w.waves_lost < 2.0)
        self.assertAlmostEqual(w.souls_at_risk, w.waves_lost * W.wave_value(166.0), delta=3.0)
        self.assertAlmostEqual(w.latest_return, m.t + 5.0)          # unchanged: when it WOULD be free

    def test_cost_grows_with_the_trip_and_never_with_returning_earlier(self):
        for lane in LANES:
            for t in (130.0, 147.0, 163.0, 400.0, 1500.0):
                lost = [W.safe_window(lane, 1, t, trip).waves_lost for trip in range(0, 200, 5)]
                self.assertEqual(lost, sorted(lost))
                self.assertEqual(lost[0], 0.0)
                w = W.safe_window(lane, 1, t, 300)
                n = 300 / W.interval_at(t)
                self.assertTrue(n - 2 <= w.waves_missed <= n, (lane, t, w.waves_missed))

    def test_trip_up_to_max_trip_is_free_and_one_past_hard_return_misses_it(self):
        for lane in LANES:
            for t in (100.0, 173.0, 912.0):
                w = W.safe_window(lane, 0, t, 0)
                self.assertGreater(w.max_trip_s, 0)
                self.assertLessEqual(w.max_trip_s, 35.0)
                self.assertEqual(W.safe_window(lane, 0, t, w.max_trip_s).waves_lost, 0.0)
                self.assertGreater(W.safe_window(lane, 0, t, w.max_trip_s + 5).waves_lost, 0.0)
                self.assertEqual(W.safe_window(lane, 0, t, w.hard_return - t + 0.1).waves_missed, 1)

    def test_leaving_mid_wave_is_charged_only_when_it_is_not_cleared(self):
        m = W.meeting("Broadway", 4)
        t = m.t + 8                                                 # troopers are dying right now
        self.assertEqual(W.safe_window("Broadway", 0, t, 10).waves_lost, 0.0)
        w = W.safe_window("Broadway", 0, t, 10, wave_cleared=False)
        self.assertAlmostEqual(w.waves_lost, 0.5)                   # 10 s of the 20 s window
        self.assertEqual(w.waves_missed, 0)

    def test_tower_hit_comes_with_it(self):
        w = W.safe_window("Greenwich", 1, 200.0, 30)
        self.assertEqual(w.tower_hit, W.next_wave_at_tower("Greenwich", 1, 200.0))
        self.assertGreater(w.tower_hit.t, w.next_meet)


class Validation(unittest.TestCase):
    """(a) the box-route research, (b) the minimap screenshots."""

    def test_the_2_30_wave_then_boxes_at_3_00(self):
        routes = json.loads((ROOT / "research" / "box_routes.json").read_text(encoding="utf-8"))
        claims = " ".join(c["claim"] for c in routes["general"])
        self.assertIn("2:30 wave", claims)                          # the claim we are checking
        k = W.wave_index_at(150.0)
        self.assertEqual(W.spawn_time(k), 136.0)
        for lane in LANES:
            m = W.meeting(lane, k)
            self.assertTrue(149 <= m.t <= 157, (lane, m.t))        # "the 2:30 wave"
            # shoved by ~2:45 (shove_s after it meets), a 20 s box run is back before the 3:00
            # wave loses a trooper; boxes spawn at 3:00 (gamedata breakables first_s = 180)
            leave = m.t + W.WAVE_POLICY["shove_s"]
            w = W.safe_window(lane, 0, leave, 20)
            self.assertEqual(w.waves_lost, 0.0, lane)
            self.assertTrue(20 <= w.max_trip_s <= 30, (lane, w.max_trip_s))   # "20-30 s, no miss"
            self.assertTrue(179 <= w.next_meet <= 187)
            # "about one minute per route: one laner skips a wave"
            self.assertEqual(W.safe_window(lane, 0, leave, 60).waves_missed, 1, lane)

    def test_coach_rule_of_thumb_is_the_average_of_this_model(self):
        # research/coach.md: missed waves = max(0, D - 25 s) / 30 s for a trip started after a wave
        for trip in (30, 60, 90, 150):
            t = W.meeting("York", 6).t + W.WAVE_POLICY["shove_s"]
            self.assertAlmostEqual(W.safe_window("York", 0, t, trip).waves_lost,
                                   max(0, trip - 25) / 30.0, delta=0.5)

    def test_screenshot_wave_positions_within_two_seconds(self):
        errs = []
        for shot, clock, team, lane, dist in SHOTS:
            k = W.wave_index_at(clock + 0.5)
            self.assertLess(dist, W.drop_dist(lane, team), shot)    # still on the zipline
            err = W.arrival_time(lane, team, k, dist=dist).t - (clock + 0.5)
            errs.append(err)
            self.assertLess(abs(err), W.WAVE_POLICY["error_s"], (shot, lane, team, err))
        self.assertLess(sum(abs(e) for e in errs) / len(errs), 0.6)
        self.assertLess(abs(sum(errs) / len(errs)), 0.3)            # no phase bias left

    def test_screenshots_reject_a_schedule_shifted_by_a_few_seconds(self):
        def mean_abs(anchor):
            return sum(abs(W.arrival_time(lane, team, W.wave_index_at(clock + 0.5, anchor=anchor),
                                          dist=dist, anchor=anchor).t - (clock + 0.5))
                       for _s, clock, team, lane, dist in SHOTS) / len(SHOTS)
        self.assertLess(mean_abs(None), 0.6)
        for shift in (-3.0, 3.0, 15.0):
            self.assertGreater(mean_abs(46.0 + shift), 2.5, shift)

    def test_first_wave_is_down_before_0_35(self):
        # screenshots at 0:35 and 0:39 show troopers fighting mid-lane and none on a zipline
        for lane in LANES:
            self.assertTrue(25 <= W.meeting(lane, 0).t <= 33, (lane, W.meeting(lane, 0).t))


class Health(unittest.TestCase):
    def test_packaged_gamedata_is_fine(self):
        self.assertEqual(W.validate(), [])
        for lane in LANES:
            self.assertTrue(W.lane_summary(lane, 0)["geometry_ok"])

    def test_a_changed_lane_path_is_reported_and_falls_back_to_the_centre(self):
        gd = copy.deepcopy(W._gamedata())
        gd["lane_paths"]["York"] = gd["lane_paths"]["York"][:-1] + [[-1400.0, -10000.0, 1500.0],
                                                                    gd["lane_paths"]["York"][-1]]
        problems = W.validate(gd)
        self.assertEqual(len(problems), 1)
        self.assertIn("York", problems[0])
        gap = W.center_dist("York", 0, gd=gd) - W.drop_dist("York", 0, gd=gd)
        self.assertAlmostEqual(gap, W.WAVE_POLICY["fallback_drop_before_center"])
        self.assertFalse(W.lane_summary("York", 0, gd=gd)["geometry_ok"])
        self.assertGreater(W.meeting("York", 2, gd=gd).t, W.spawn_time(2))

    def test_a_new_build_or_missing_lane_is_reported(self):
        gd = copy.deepcopy(W._gamedata())
        gd["client_version"] = 9999
        del gd["lane_paths"]["Broadway"]
        problems = W.validate(gd)
        self.assertTrue(any("Broadway" in p for p in problems))
        # a newer build is not a correctness problem, it is a re-verify reason (pipeline 'wave_facts')
        self.assertFalse(any("9999" in p for p in problems))
        self.assertTrue(any("9999" in r for r in W.stale_build(gd)))
        self.assertEqual(W.stale_build(dict(gd, client_version=W.verified_build())), [])

    def test_policy_is_versioned_and_sourced(self):
        pol = W.WAVE_POLICY
        self.assertRegex(pol["version"], r"^\d{4}-\d{2}-\d{2}[a-z]$")
        self.assertEqual(set(pol["sources"]), {"bin", "vdata", "map", "wiki", "shots"})
        self.assertEqual(set(pol["enemy_zip_from"]), set(LANES))
        for lane in LANES:
            for team in (0, 1):
                self.assertEqual(set(pol["enemy_zip_from"][lane][team]), {"base", *W.STATES})


if __name__ == "__main__":
    unittest.main()
