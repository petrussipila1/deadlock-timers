"""Known (creator / pro) box routes: data validity, chain_for behaviour, preference + fallback."""
import json
import math
import tempfile
import unittest
from pathlib import Path

from deadlock_timers import known_routes as K
from deadlock_timers import routes as R

ROOT = Path(__file__).resolve().parents[1]
GD = R.load_gamedata()
DATA = K.load()
LANES = [(lane, team) for lane in ("York", "Broadway", "Greenwich") for team in (0, 1)]


class TestData(unittest.TestCase):
    def test_file_loads_and_every_lane_side_has_a_long_route(self):
        self.assertTrue(K.status()["ok"], K.status())
        for lane, team in LANES:
            rs = K.routes_for(lane, team)
            self.assertTrue(rs, (lane, team))
            self.assertEqual(rs[0]["kind"], "long", (lane, team))        # the long line goes first
            self.assertGreaterEqual(rs[0]["n"], 20)

    def test_every_stop_is_a_game_breakable_with_its_spawn_timing(self):
        self.assertEqual(K.validate(GD), [])
        self.assertEqual(DATA["game_build"], GD["client_version"])

    def test_validate_reports_moved_boxes_and_timing_changes(self):
        gd = {"breakables": [dict(b) for b in GD["breakables"]]}
        s = K.routes_for("York", 0)[0]["stops"][0]
        for b in gd["breakables"]:
            if (b["x"], b["y"], b["z"]) == (s["x"], s["y"], s["z"]):
                b["x"] += 500.0
        rows = K.validate(gd)
        self.assertTrue(any(r["problem"] == "no breakable here" for r in rows))
        gd = {"breakables": [dict(b, first_s=300.0) for b in GD["breakables"]]}
        self.assertTrue(any(r["problem"] == "spawn timing changed" for r in K.validate(gd)))

    def test_routes_are_ordered_on_own_side_and_in_their_lane(self):
        for r in DATA["routes"]:
            if not r["stops"]:
                self.assertIn("status", r)                               # a gap is said, not hidden
                continue
            ts = [s["at_s"] for s in r["stops"]]
            self.assertEqual(ts, sorted(ts), r["id"])
            self.assertLessEqual(ts[-1], r["duration_s"] + 0.5, r["id"])
            own = sum(1 for s in r["stops"] if R.depth(s["y"], r["team"]) >= 0)
            self.assertGreaterEqual(own, 0.9 * len(r["stops"]), r["id"])
            # mostly its own lane's boxes (mid routes reach into the neighbouring lane's blocks)
            self.assertGreaterEqual(r["lane_check"].get(r["lane"], 0), 0.4 * len(r["stops"]), r["id"])
            self.assertTrue(all(s["pass_u"] <= DATA["policy"]["pass_r"] for s in r["stops"]))

    def test_first_wave_timing(self):
        # the routes are taught for the 3:00 spawn: the long ones are all first-wave boxes
        for lane, team in LANES:
            r = K.routes_for(lane, team)[0]
            self.assertEqual(r["first_wave_n"], r["n"], r["id"])
            g0 = GD["breakable_groups"]["spawn_time_desc"][0]          # the 3:00 family (6895: respawn 165)
            self.assertTrue(all(s["first_s"] == 180.0 and s["respawn_s"] == g0["respawn_s"] for s in r["stops"]))

    def test_sources_recorded(self):
        for r in DATA["routes"]:
            src = DATA["sources"][r["source"]]
            for k in ("url", "author", "date", "credibility", "extraction"):
                self.assertTrue(src.get(k), (r["id"], k))
        for ids in DATA["primary"].values():
            known = {r["id"] for r in DATA["routes"]}
            self.assertTrue(set(ids) <= known)
        self.assertTrue(all(c.get("url") and c.get("date") for c in DATA["corroborating"]))
        self.assertTrue(all(g.get("confidence") for g in DATA["general"]))

    def test_packaged_copy_is_the_research_file(self):
        research = json.loads((ROOT / "research" / "box_routes.json").read_text())
        self.assertEqual(research, DATA)


class TestChainFor(unittest.TestCase):
    def test_whole_chain_long_route_first_no_duplicates(self):
        for lane, team in LANES:
            c = K.chain_for(lane, team)
            long = K.routes_for(lane, team)[0]
            self.assertEqual([(b["x"], b["y"], b["z"]) for b in c[:long["n"]]],
                             [(s["x"], s["y"], s["z"]) for s in long["stops"]])
            keys = [(b["x"], b["y"], b["z"]) for b in c]
            self.assertEqual(len(keys), len(set(keys)))
            self.assertEqual(c.label, f"standard {lane} route")
            self.assertIn("Leif", c.source)
            self.assertTrue(c.url.startswith("https://"))

    def test_time_gates_spawn_groups(self):
        self.assertEqual(K.chain_for("York", 0, t=179.0), [])
        full = K.chain_for("York", 1)
        at3 = K.chain_for("York", 1, t=180.0)
        self.assertTrue(at3 and all(b["first_s"] <= 180.0 for b in at3))
        self.assertLess(len(at3), len(full))                            # 'M Right Short' has 5:00 boxes
        self.assertEqual(len(K.chain_for("York", 1, t=300.0)), len(full))

    def test_starts_at_the_box_nearest_the_player_and_wraps(self):
        full = K.chain_for("Greenwich", 0)
        k = 17
        b = full[k]
        c = K.chain_for("Greenwich", 0, pos=(b["x"] + 20.0, b["y"] - 15.0, b["z"]))
        self.assertEqual((c[0]["x"], c[0]["y"]), (b["x"], b["y"]))
        self.assertEqual(list(c), full[k:] + full[:k])
        self.assertEqual(list(K.chain_for("Greenwich", 0, pos=(b["x"], b["y"], b["z"]), wrap=False)), full[k:])
        # the box just broken is a fine origin too (dict / object positions)
        self.assertEqual(K.chain_for("Greenwich", 0, pos={"x": b["x"], "y": b["y"]})[0]["x"], b["x"])

    def test_taken_and_up_boxes(self):
        full = K.chain_for("Broadway", 1)
        taken = [(full[0]["x"], full[0]["y"]), {"x": full[3]["x"], "y": full[3]["y"], "z": full[3]["z"]}]
        c = K.chain_for("Broadway", 1, taken=taken)
        gone = {(full[0]["x"], full[0]["y"], full[0]["z"]), (full[3]["x"], full[3]["y"], full[3]["z"])}
        self.assertFalse(gone & {(b["x"], b["y"], b["z"]) for b in c})
        self.assertEqual(len(c), len(full) - 2)                         # the neighbours of a stack stay
        up = [(b["x"], b["y"], b["z"]) for b in full[5:9]]
        self.assertEqual(list(K.chain_for("Broadway", 1, up_boxes=up)), full[5:9])
        self.assertEqual(K.chain_for("Broadway", 1, up_boxes=[]), [])   # nothing up -> planner

    def test_level_matters_when_z_is_given(self):
        b = K.chain_for("York", 0)[0]
        self.assertTrue(len(K.chain_for("York", 0, up_boxes=[(b["x"], b["y"], b["z"] + 1000.0)])) == 0)

    def test_fallback_no_known_route(self):
        for lane, team in (("Nowhere", 0), ("York", 7), ("York", "x"), (None, 0)):
            c = K.chain_for(lane, team)
            self.assertEqual(c, [])
            self.assertFalse(c)
            self.assertIsNone(K.label_for(lane, team))

    def test_fallback_missing_or_broken_file(self):
        with tempfile.TemporaryDirectory() as d:
            missing = Path(d) / "nope.json"
            self.assertEqual(K.chain_for("York", 0, path=missing), [])
            self.assertFalse(K.status(missing)["ok"])
            bad = Path(d) / "bad.json"
            bad.write_text("{not json")
            self.assertEqual(K.chain_for("York", 0, path=bad), [])
            self.assertIn("JSONDecodeError", K.status(bad)["error"])


@unittest.skipUnless(hasattr(R, "known_chain") and hasattr(R.RouteTracker, "_chain_build"),
                     "chain mode (routes.known_chain) not in this tree")
class TestPlannerPrefersKnown(unittest.TestCase):
    """The route tracker's chain follows the known route where its boxes are up, greedy otherwise."""

    def _tracker(self, lane, team):
        return R.RouteTracker(R.plan_route(GD, lane, team))

    def test_hook_reads_this_module(self):
        pts = R.known_chain("York", 0)
        full = K.chain_for("York", 0)
        self.assertEqual(pts, [(b["x"], b["y"]) for b in full])
        self.assertIsNone(R.known_chain("Nowhere", 0))

    def test_known_boxes_are_stops_even_outside_the_lane_corridor(self):
        pol = dict(R.ROUTE_POLICY, known_in_stops=False)
        for lane, team in LANES:
            def covered(stops):
                have = {m for s in stops for m in s.members}
                return sum((b["x"], b["y"]) in have for b in K.routes_for(lane, team)[0]["stops"])
            n = K.routes_for(lane, team)[0]["n"]
            self.assertEqual(covered(R.build_stops(GD, lane, team)), n, (lane, team))
            self.assertLessEqual(covered(R.build_stops(GD, lane, team, pol)), n)
        self.assertLess(len(R.build_stops(GD, "York", 0, pol)), len(R.build_stops(GD, "York", 0)))

    def test_chain_follows_known_order(self):
        for lane, team in LANES:
            tr = self._tracker(lane, team)
            known = tr._known_ids()
            self.assertGreaterEqual(len(known), 5, (lane, team))
            first = tr._by_id[known[0]]
            chain = tr._chain_build(180.0, (first.x, first.y))
            self.assertEqual(chain[0].id, known[0], (lane, team))
            pos = {i: n for n, i in enumerate(known)}
            # its head is known-route boxes, in the known order (legs the tracker refuses end the run)
            head = []
            for s in chain:
                if s.id not in pos:
                    break
                head.append(pos[s.id])
            self.assertGreaterEqual(len(head), 2, (lane, team))
            self.assertEqual(head, sorted(head), (lane, team))

    def test_fallback_to_greedy_when_known_boxes_are_down(self):
        tr = self._tracker("York", 0)
        for i in tr._known_ids():
            tr.taken_at[i] = 170.0
        rest = [s for s in tr.plan.stops if tr.available(s, 181.0)]
        if not rest:
            self.skipTest("known route covers every stop of this lane")
        chain = tr._chain_build(181.0, (rest[0].x, rest[0].y))
        self.assertTrue(chain)
        self.assertFalse({s.id for s in chain} & set(tr._known_ids()))

    def test_fallback_without_the_module_data(self):
        tr = self._tracker("York", 0)
        tr.known = []                                                    # as when known_routes has nothing
        s = tr.plan.stops[0]
        self.assertTrue(tr._chain_build(180.0, (s.x, s.y)))


if __name__ == "__main__":
    unittest.main()


class ProChainUncappedTests(unittest.TestCase):
    """player feedback: 'chain boxes like the pros go get them, no matter what' - a known chain isn't cut at 60 s or
    at the pros' own long hops; only chain_known_max boxes are shown at once."""
    def test_known_chain_runs_past_the_greedy_caps(self):
        import sys
        sys.path.insert(0, "tests")
        from test_app import make
        from deadlock_timers.routes import ROUTE_POLICY
        app, clock, wall = make(0, "York")
        clock.set(185)
        tr = app.tracker
        a = tr.plan.anchor
        ch = tr._chain_build(185, (a[0], a[1]))
        if not tr._known_ids():
            self.skipTest("no known route for this lane")
        self.assertGreater(len(ch), ROUTE_POLICY["chain_max"])
        self.assertLessEqual(len(ch), ROUTE_POLICY["chain_known_max"])
        import math
        self.assertTrue(math.isfinite(tr.chain_eta_s(ch, (a[0], a[1]))))
