"""Live lane push state from the minimap trooper dots (detect/waves.py).

Synthetic tests (pure numpy) + the real calib minimaps (tests/fixtures/waves: crops + hand-checked
truth). `python3 tests/test_wave_detect.py --report` prints the accuracy table."""
import json
import math
import sys
import time
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from deadlock_timers import waves as W  # noqa: E402
from deadlock_timers.detect import geometry as G  # noqa: E402
from deadlock_timers.detect import waves as DW  # noqa: E402
from deadlock_timers.detect.policy import DETECT_POLICY as P  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "waves"
R = 10752
SQ = G.minimap_square(1920, 1080)
OFF = (1507, 659)                         # crop origin of minimaps.npz (client px, 1080p)
SHAPE = (386, 386, 3)
LANES = ("Broadway", "Greenwich", "York")


def _paint_dot(a, x, y, rgb, r=2.6):
    yy, xx = np.mgrid[0:a.shape[0], 0:a.shape[1]]
    a[(xx - x) ** 2 + (yy - y) ** 2 <= r * r] = rgb


def _crop_xy(lane, team, side, dist, perp=0.0):
    """Crop px of a trooper of `side` at `dist` from its own base (+ perp px sideways)."""
    g = W.lane_geom(lane)
    side_team = team if side == "own" else 1 - team
    d0 = dist if side_team == 0 else g.length - dist
    x, y, _ = g.at(d0)
    px, py = G.world_to_minimap(x, y, team, R, SQ)
    x2, y2, _ = g.at(d0 + 50)
    qx, qy = G.world_to_minimap(x2, y2, team, R, SQ)
    n = math.hypot(qx - px, qy - py) or 1.0
    return px - OFF[0] + perp * -(qy - py) / n, py - OFF[1] + perp * (qx - px) / n


def _blank():
    return np.full(SHAPE, 12, np.uint8)


def _lut(team):
    return DW.lane_lut(team, SQ, OFF, SHAPE, R)


class Synthetic(unittest.TestCase):
    def test_lut_maps_lane_points_back_to_their_distance(self):
        for team in (0, 1):
            lut = _lut(team)
            for lane in LANES:
                for dist in (4000, 9000, 14000):
                    x, y = _crop_xy(lane, team, "own", dist)
                    li = lut["lane"][int(round(y)), int(round(x))]
                    self.assertEqual(lut["names"][li], lane)
                    g = W.lane_geom(lane)
                    d0 = lut["dist0"][int(round(y)), int(round(x))]
                    own = d0 if team == 0 else g.length - d0
                    self.assertLess(abs(own - dist), 120, (team, lane, dist))

    def test_bases_are_not_read(self):
        lut = _lut(1)
        for lane in LANES:
            x, y = _crop_xy(lane, 1, "own", 600)
            self.assertEqual(lut["lane"][int(round(y)), int(round(x))], -1)

    def test_dots_found_with_side_lane_and_distance(self):
        a = _blank()
        want = [("York", "own", 8000), ("York", "enemy", 9000), ("Broadway", "enemy", 7000),
                ("Greenwich", "own", 12000)]
        for lane, side, dist in want:
            _paint_dot(a, *_crop_xy(lane, 1, side, dist), P["wave_cream"] if side == "own" else P["wave_red"])
        dots = DW.trooper_dots(a, _lut(1), 1080)
        got = sorted((d["lane"], d["side"]) for d in dots)
        self.assertEqual(got, sorted((ln, sd) for ln, sd, _ in want))
        for lane, side, dist in want:
            d = next(d for d in dots if d["lane"] == lane and d["side"] == side)
            self.assertLess(abs(d["dist"] - dist), 120)

    def test_lines_icons_and_filled_shapes_are_not_dots(self):
        a = _blank()
        lut = _lut(0)
        # a 2 px lane line in the enemy dot colour along York
        for dist in range(3000, 20000, 20):
            x, y = _crop_xy("York", 0, "own", dist)
            a[int(y):int(y) + 2, int(x):int(x) + 2] = P["wave_red"]
        # a hero icon on Greenwich: 4 px cream rim, colourful portrait inside
        cx, cy = _crop_xy("Greenwich", 0, "own", 9000)
        yy, xx = np.mgrid[0:SHAPE[0], 0:SHAPE[1]]
        rr = np.hypot(xx - cx, yy - cy)
        a[(rr <= 12) & (rr >= 8)] = P["wave_cream"]
        a[rr < 8] = (40, 150, 200)
        a[(np.abs(xx - cx) <= 2) & (np.abs(yy - cy - 3) <= 2)] = P["wave_cream"]   # cream speck in the art
        # a filled diamond on Broadway
        dx, dy = _crop_xy("Broadway", 0, "own", 7000)
        a[np.abs(xx - dx) + np.abs(yy - dy) <= 9] = P["wave_cream"]
        self.assertEqual(DW.trooper_dots(a, lut, 1080), [])

    def test_dot_just_outside_a_hero_icon_is_kept(self):
        a = _blank()
        cx, cy = _crop_xy("Greenwich", 0, "own", 9000)
        yy, xx = np.mgrid[0:SHAPE[0], 0:SHAPE[1]]
        rr = np.hypot(xx - cx, yy - cy)
        a[(rr <= 12) & (rr >= 8)] = P["wave_cream"]
        a[rr < 8] = (40, 150, 200)
        _paint_dot(a, *_crop_xy("Greenwich", 0, "own", 10400), P["wave_cream"])
        dots = DW.trooper_dots(a, _lut(0), 1080)
        self.assertEqual(len(dots), 1)
        self.assertLess(abs(dots[0]["dist"] - 10400), 120)

    def test_excluded_window_drops_dots(self):
        a = _blank()
        x, y = _crop_xy("York", 1, "own", 8000)
        _paint_dot(a, x, y, P["wave_cream"])
        lut = _lut(1)
        self.assertEqual(len(DW.trooper_dots(a, lut, 1080)), 1)
        self.assertEqual(DW.trooper_dots(a, lut, 1080, excluded=lambda sx, sy: True), [])

    def test_riding_string_is_riding_and_reanchors(self):
        team, mt = 1, 9 * 60 + 26.5                     # 10.5 s after the 9:16 spawn
        a = _blank()
        lane = "York"
        lead_t = mt - W.spawn_time(W.wave_index_at(mt))
        lead = None
        for k in range(4):                              # 4 troopers 0.4 s apart, lead first
            t = lead_t - 0.4 * k
            d = 0.0
            while W.zip_time(lane, team, d) < t:
                d += 10
            lead = lead or d
            _paint_dot(a, *_crop_xy(lane, team, "own", d), P["wave_cream"])
        dots = DW.trooper_dots(a, _lut(team), 1080)
        lanes, rides = DW.lane_push(dots, team, mt)
        self.assertTrue(lanes[lane]["riding"])
        self.assertLess(abs(lanes[lane]["riding_own"] - lead), 250)
        self.assertIsNone(lanes[lane]["own_front"])     # riding troopers are not a ground front
        tr = DW.PushTracker()
        for i in range(P["wave_anchor_min"]):
            tr.observe(dots, team, mt, 1000.0 + i)
        self.assertIsNotNone(tr.anchor)
        self.assertLess(abs(tr.phase_err), 1.0)
        self.assertLess(abs(tr.anchor - W.spawn_time(W.wave_index_at(mt))), 1.0)

    def test_ground_fronts_and_offset_sign(self):
        team = 0
        a = _blank()
        lane = "Greenwich"
        meet = DW.meet_dist(lane, team)
        g = W.lane_geom(lane)
        own_at = meet + 1500                            # our troopers 1500 past the meeting point
        for k in range(3):
            _paint_dot(a, *_crop_xy(lane, team, "own", own_at - 330 * k, perp=2.5), P["wave_cream"])
        enemy_own_coords = own_at + 500
        _paint_dot(a, *_crop_xy(lane, team, "enemy", g.length - enemy_own_coords, perp=2.5), P["wave_red"])
        _paint_dot(a, *_crop_xy(lane, team, "enemy", g.length - enemy_own_coords - 330, perp=2.5), P["wave_red"])
        lanes, _ = DW.lane_push(DW.trooper_dots(a, _lut(team), 1080), team, None)
        st = lanes[lane]
        self.assertLess(abs(st["own_front"] - own_at), 150)
        self.assertTrue(st["contact"])
        self.assertGreater(st["front_offset"], 1000)    # + = pushed toward the enemy base
        self.assertLess(abs(st["front"] - (own_at + enemy_own_coords) / 2), 200)
        self.assertGreater(st["conf"], 0.5)
        self.assertIsNone(lanes["York"]["front"])
        self.assertEqual(lanes["York"]["conf"], 0.0)

    def test_tracker_holds_a_front_briefly(self):
        tr = DW.PushTracker()
        dots = [{"side": "enemy", "lane": "York", "dist": 15000, "dist0": 0, "perp": 3.0, "x": 0, "y": 0,
                 "px": 9}, {"side": "enemy", "lane": "York", "dist": 14700, "dist0": 0, "perp": 3.0,
                            "x": 0, "y": 0, "px": 9}]
        tr.observe(dots, 1, None, 100.0)
        st = tr.observe([], 1, None, 101.0)["York"]
        self.assertEqual(st["enemy_front"], 15000)
        self.assertTrue(st["held"])
        st = tr.observe([], 1, None, 100.0 + P["wave_hold_s"] + 1)["York"]
        self.assertIsNone(st["enemy_front"])

    def test_public_state_is_json(self):
        tr = DW.PushTracker()
        tr.observe([], 0, 100.0, 1.0)
        out = json.loads(json.dumps(tr.public()))
        self.assertEqual(sorted(out), sorted(LANES))
        for st in out.values():
            for k in ("own_front", "enemy_front", "front_offset", "riding", "conf", "at"):
                self.assertIn(k, st)


class DetectorHook(unittest.TestCase):
    """MatchDetector publishes lanes_push / wave_anchor from its minimap grab (no I/O here)."""

    def _det(self):
        from deadlock_timers.detect import MatchDetector
        gd = json.loads((ROOT / "deadlock_timers" / "data" / "gamedata.json").read_text())

        class Log:
            rows = []

            def record(self, *a, **k):
                self.rows.append((a, k))
        return MatchDetector(log=Log(), gamedata=gd, source=object(), hero_index=[])

    def _crop(self, team):
        """A synthetic minimap box exactly as _minimap grabs it (G.minimap_box at 1080p)."""
        mb = G.minimap_box(1920, 1080)
        a = np.full((mb[3] - mb[1], mb[2] - mb[0], 3), 12, np.uint8)
        g = W.lane_geom("York")
        for k in range(3):
            d0 = 15000 + 330 * k              # past the drop point: ground troopers
            x, y, _ = g.at(d0 if team == 0 else g.length - d0)
            px, py = G.world_to_minimap(x, y, team, R, SQ)
            _paint_dot(a, px - mb[0], py - mb[1], P["wave_cream"])
        return a, mb

    def test_state_has_lanes_push(self):
        d = self._det()
        a, mb = self._crop(1)
        with d._lock:
            d._wave_push(a, (0, 0, 1920, 1080), 1, mb, None, 100.0)
        d._publish([], time.thread_time())
        st = d.state()
        self.assertEqual(sorted(st["lanes_push"]), sorted(LANES))
        self.assertLess(abs(st["lanes_push"]["York"]["own_front"] - 15660), 150)
        self.assertIn("wave_anchor", st)

    def test_own_window_over_the_minimap_hides_dots(self):
        d = self._det()
        d.set_exclusions([(1500, 600, 1920, 1080)])
        a, mb = self._crop(1)
        with d._lock:
            d._wave_push(a, (0, 0, 1920, 1080), 1, mb, None, 100.0)
        d._publish([], time.thread_time())
        self.assertIsNone(d.state()["lanes_push"]["York"]["own_front"])

    def test_failure_is_a_row_not_a_crash(self):
        d = self._det()
        with d._lock:
            d._wave_push(np.zeros((5, 5, 3), np.uint8), (0, 0, 1920, 1080), 1, (0, 0, 5, 5), None, 100.0)
        self.assertTrue(any(a[1] == "wave_push_error" for a, _ in d.log.rows))

    def test_cadence(self):
        d = self._det()
        a, mb = self._crop(0)
        with d._lock:
            d._wave_push(a, (0, 0, 1920, 1080), 0, mb, None, 100.0)
            d.push.state = {}
            d._wave_push(a, (0, 0, 1920, 1080), 0, mb, None, 100.5)     # < wave_every_s: skipped
        self.assertEqual(d.push.state, {})


# ---------- real calib minimaps -----------------------------------------------------
def evaluate(policy=P):
    """Run the detector on every fixture crop and score it against truth.json."""
    truth = json.loads((FIX / "truth.json").read_text())
    crops = np.load(FIX / "minimaps.npz")
    rows, ms = [], []
    res = {"ride_tp": 0, "ride_fn": 0, "ride_fp": 0, "ground_tp": 0, "ground_fn": 0, "ground_fp": 0,
           "ground_err": [], "phase_res": [], "lead_err_u": [], "false_dots_nomatch": 0}
    for key, sh in truth["shots"].items():
        team, mt = sh["team"], sh["clock"] + 0.5        # the HUD clock floors: +0.5 s on average
        a = crops[key]
        lut = DW.lane_lut(team, SQ, OFF, a.shape, R, policy)
        t0 = time.perf_counter()
        dots = DW.trooper_dots(a, lut, 1080, policy)
        lanes, rides = DW.lane_push(dots, team, mt, None, policy)
        ms.append((time.perf_counter() - t0) * 1000)
        for r in rides:
            res["phase_res"].append(r["implied"] - r["scheduled"])
            side_team = team if r["side"] == "own" else 1 - team
            pos = 0.0                                   # model lead position now
            first = r["k"] == 0
            while W.zip_time(r["lane"], side_team, pos, first) < mt - r["scheduled"] and pos < 30000:
                pos += 10
            res["lead_err_u"].append(r["lead"] - pos)
        for lane, exp in sh["lanes"].items():
            st = lanes[lane]
            for side in ("own", "enemy"):
                e = exp[side]
                got_ride = st["riding_" + side] is not None
                if e["ride"] is True:
                    res["ride_tp" if got_ride else "ride_fn"] += 1
                elif e["ride"] is False and got_ride:
                    res["ride_fp"] += 1
                fr = st[side + "_front"]
                if isinstance(e["ground"], list):
                    lo, hi = e["ground"]
                    if fr is not None and lo - 1000 <= fr <= hi + 1000:
                        res["ground_tp"] += 1
                        res["ground_err"].append(0 if lo <= fr <= hi else min(abs(fr - lo), abs(fr - hi)))
                    else:
                        res["ground_fn"] += 1
                        if fr is not None:
                            res["ground_fp"] += 1
                elif e["ground"] is False and fr is not None:
                    res["ground_fp"] += 1
                    rows.append(f"false front {key} {lane} {side} {fr}")
        rows.append(f"{key} t={sh['clock']} " + "; ".join(
            f"{ln[:3]} ride {st['riding_own']}/{st['riding_enemy']} front {st['own_front']}/{st['enemy_front']}"
            for ln, st in lanes.items()))
    for key in truth["no_match"]:
        for team in (0, 1):
            res["false_dots_nomatch"] += len(DW.trooper_dots(crops["nomatch_" + key],
                                                             DW.lane_lut(team, SQ, OFF, SHAPE, R, policy),
                                                             1080, policy))
    res["ms_median"] = float(np.median(ms))
    res["ms_max"] = float(max(ms))
    return res, rows


@unittest.skipUnless((FIX / "minimaps.npz").exists(), "wave fixtures missing")
class RealMinimaps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res, cls.rows = evaluate()

    def test_riding_waves_found(self):
        r = self.res
        self.assertGreaterEqual(r["ride_tp"] / (r["ride_tp"] + r["ride_fn"]), 0.85, r)
        self.assertEqual(r["ride_fp"], 0, r)

    def test_riding_waves_match_the_schedule(self):
        res = np.abs(self.res["phase_res"])
        self.assertGreaterEqual(len(res), 30)
        self.assertLess(float(np.mean(res)), 1.0)       # research/waves.md: model error 0.4 s mean
        self.assertLess(float(np.max(res)), P["wave_ride_tol_s"] + 1e-6)

    def test_ground_fronts(self):
        r = self.res
        self.assertGreaterEqual(r["ground_tp"], 6, r)
        self.assertLessEqual(r["ground_fp"], 1, (r, [x for x in self.rows if x.startswith("false")]))
        self.assertLessEqual(max(r["ground_err"] or [0]), 600)

    def test_no_dots_outside_a_match(self):
        self.assertEqual(self.res["false_dots_nomatch"], 0)

    def test_cheap(self):
        self.assertLess(self.res["ms_median"], 8.0)     # measured: WSL ~2.5 ms, Windows ~3.8 ms (1 Hz)


if __name__ == "__main__":
    if "--report" in sys.argv:
        res, rows = evaluate()
        for x in rows:
            print(x)
        pr = np.abs(res["phase_res"])
        le = np.abs(res["lead_err_u"])
        print(f"\nriding strings: {res['ride_tp']} found, {res['ride_fn']} missed, {res['ride_fp']} false")
        print(f"  vs schedule: {len(pr)} strings, |implied - scheduled spawn| mean {pr.mean():.2f} s, "
              f"max {pr.max():.2f} s; lead vs model position mean {le.mean():.0f} u, max {le.max():.0f} u")
        print(f"ground fronts: {res['ground_tp']} found, {res['ground_fn']} missed, {res['ground_fp']} false; "
              f"error outside the hand range max {max(res['ground_err'] or [0]):.0f} u")
        print(f"dots on no-match screens: {res['false_dots_nomatch']}")
        print(f"cpu per minimap: median {res['ms_median']:.2f} ms, max {res['ms_max']:.2f} ms")
    else:
        unittest.main()
