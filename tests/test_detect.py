"""Match detector: pure logic in WSL (numpy only); image tests on Windows."""
import math
import os
import sys
import time
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deadlock_timers.detect import MatchDetector, _slot_conf  # noqa: E402
from deadlock_timers.detect import geometry as G  # noqa: E402
from deadlock_timers.detect.lane import LaneTracker, LanerEvidence  # noqa: E402
from deadlock_timers.detect.minimap import box_sum, find_self_marker  # noqa: E402
from deadlock_timers.detect.policy import DETECT_POLICY as P  # noqa: E402
from deadlock_timers.detect.topbar import pick_self, team_from_box  # noqa: E402

import json  # noqa: E402
GD = json.loads((Path(__file__).resolve().parents[1] / "deadlock_timers" / "data" / "gamedata.json").read_text())
LANES = {k: [(a[0], a[1]) for a in v] for k, v in GD["lane_paths"].items()}
R = GD["map_radius"]

try:
    import PIL  # noqa: F401
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False


class Geometry(unittest.TestCase):
    def test_slot_centers_1080p_match_screenshots(self):
        xs = G.slot_centers(1920, 1080)
        measured = [373, 461, 549, 637, 725, 813, 1105, 1193, 1281, 1369, 1457, 1545]
        for a, b in zip(xs, measured):
            self.assertLessEqual(abs(a - b), 2)

    def test_slot_centers_scale_with_height(self):
        xs = G.slot_centers(2560, 1600)
        s = 1600 / 1080
        self.assertAlmostEqual(xs[0], 1280 + s * (-630 + 44), places=6)
        self.assertAlmostEqual(xs[-1] - 1280, 1280 - xs[0], places=6)   # symmetric

    def test_world_minimap_roundtrip_both_teams(self):
        sq = G.minimap_square(1920, 1080)
        for team in (0, 1):
            for x, y in [(0, 0), (5000, -3000), (-10000, 9000)]:
                px, py = G.world_to_minimap(x, y, team, R, sq)
                bx, by = G.minimap_to_world(px, py, team, R, sq)
                self.assertAlmostEqual(bx, x, places=6)
                self.assertAlmostEqual(by, y, places=6)

    def test_rotation_180_puts_own_base_at_bottom(self):
        sq = G.minimap_square(1920, 1080)
        cx, cy, _ = sq
        hk = GD["objectives"]["team0_core"]
        am = GD["objectives"]["team1_core"]
        # Hidden King (0) sees its own core below centre; Archmother (1) too.
        self.assertGreater(G.world_to_minimap(hk["x"], hk["y"], 0, R, sq)[1], cy)
        self.assertGreater(G.world_to_minimap(am["x"], am["y"], 1, R, sq)[1], cy)
        # 180 deg: team 1 = point reflection of team 0 through the centre
        p0 = G.world_to_minimap(3000, -2000, 0, R, sq)
        p1 = G.world_to_minimap(3000, -2000, 1, R, sq)
        self.assertAlmostEqual(p0[0] - cx, -(p1[0] - cx), places=6)
        self.assertAlmostEqual(p0[1] - cy, -(p1[1] - cy), places=6)

    def test_fixture_markers_are_broadway(self):
        # own marker centroids measured on the two 1080p calib screenshots (Archmother)
        sq = G.minimap_square(1920, 1080)
        for px, py in [(1728.5, 869.3), (1693.6, 900.3)]:
            wx, wy = G.minimap_to_world(px, py, 1, R, sq)
            self.assertEqual(G.nearest_lane(wx, wy, LANES)[0], "Broadway")

    def test_nearest_lane_none_when_far_or_ambiguous(self):
        self.assertIsNone(G.nearest_lane(10000, 10000, LANES)[0])      # off every lane
        # all three lanes start at the same base: ambiguous there
        b0 = LANES["Broadway"][0]
        self.assertIsNone(G.nearest_lane(b0[0], b0[1], LANES)[0])

    def test_lane_on_each_polyline_midpoint(self):
        for name, pl in LANES.items():
            x, y = pl[len(pl) // 2]
            self.assertEqual(G.nearest_lane(x, y, LANES)[0], name)


class Lanes(unittest.TestCase):
    def feed(self, tr, t0, secs, lane, mt=300):
        for k in range(secs):
            tr.observe(t0 + k, lane, mt + k)
        return t0 + secs

    def test_first_lane_needs_evidence(self):
        tr = LaneTracker()
        t = self.feed(tr, 0, int(P["lane_first_min_s"]) - 2, "York")
        self.assertIsNone(tr.lane)
        self.feed(tr, t, 5, "York")
        self.assertEqual(tr.lane, "York")
        self.assertIsNotNone(tr.changed_at)

    def test_short_excursion_does_not_swap(self):
        tr = LaneTracker()
        t = self.feed(tr, 0, 60, "York")
        changed = tr.changed_at
        t = self.feed(tr, t, 30, "Broadway")          # gank / box trip
        t = self.feed(tr, t, 30, "York")
        self.assertEqual(tr.lane, "York")
        self.assertEqual(tr.changed_at, changed)

    def test_sustained_swap_is_accepted(self):
        tr = LaneTracker()
        t = self.feed(tr, 0, 90, "York")
        t = self.feed(tr, t, int(P["lane_swap_min_s"]) + 2, "Greenwich")
        self.assertEqual(tr.lane, "Greenwich")
        self.assertGreaterEqual(tr.changed_at, 90 + P["lane_swap_min_s"] - 1)

    def test_no_marker_time_does_not_count(self):
        tr = LaneTracker()
        t = self.feed(tr, 0, 60, "York")
        t = self.feed(tr, t, 120, None)               # dead / marker hidden
        self.assertEqual(tr.lane, "York")

    def test_outside_laning_window_ignored(self):
        tr = LaneTracker()
        for k in range(100):
            tr.observe(k, "York", match_time=20 + k * 0.1)   # pre-1:00
        self.assertIsNone(tr.lane)
        for k in range(100):
            tr.observe(100 + k, "York", match_time=900 + k)  # after laning
        self.assertIsNone(tr.lane)

    def test_conf_grows_and_is_bounded(self):
        tr = LaneTracker()
        self.feed(tr, 0, 20, "York")
        c1 = tr.conf
        self.feed(tr, 20, 60, "York")
        self.assertGreater(tr.conf, c1)
        self.assertLessEqual(tr.conf, 1.0)

    def test_laner_evidence_persistent_beats_transient(self):
        ev = LanerEvidence()
        for t in range(60):
            hl = {"Haze", "Shiv"} | ({"Vyper"} if t % 10 == 0 else set())   # Vyper = noise
            ev.observe(t, hl)
        self.assertEqual(sorted(ev.laners({"Haze", "Shiv", "Vyper"}, 2)), ["Haze", "Shiv"])
        self.assertEqual(ev.laners({"Vyper"}, 2), [])

    def test_laner_evidence_reconverges_after_swap(self):
        ev = LanerEvidence()
        for t in range(120):
            ev.observe(t, {"Haze"})
        for t in range(120, 240):
            ev.observe(t, {"Wraith"})
        self.assertEqual(ev.laners({"Haze", "Wraith"}, 2), ["Wraith"])


class Gating(unittest.TestCase):
    def test_pick_self_needs_contrast_and_ratio(self):
        self.assertEqual(pick_self([10, 20, 30, 5, 5, 5] + [0] * 6), (None, 0.0))     # too weak
        self.assertEqual(pick_self([150, 140, 10, 5, 5, 5] + [0] * 6)[0], None)      # ambiguous
        i, c = pick_self([40, 30, 200, 5, 5, 5] + [0] * 6)
        self.assertEqual(i, 2)
        self.assertTrue(0 < c <= 1)

    def test_pick_self_ignores_enemy_half(self):
        i, _ = pick_self([5, 5, 5, 5, 5, 5, 300, 0, 0, 0, 0, 0])
        self.assertIsNone(i)

    def test_slot_conf_monotone(self):
        self.assertEqual(_slot_conf(0.9, 0.0, P), 0.0)
        self.assertLess(_slot_conf(0.55, 0.07, P), _slot_conf(0.8, 0.3, P))
        self.assertLessEqual(_slot_conf(1.0, 1.0, P), 1.0)

    def test_team_from_score_box(self):
        h, w = 1080, 1920
        arr = np.zeros((120, 1920, 3), np.uint8)
        x0, x1 = (int(w / 2 + v) for v in P["score_box_dx"])
        y0, y1 = P["score_box_y"]
        arr[y0:y1, x0:x1] = (65, 86, 160)       # sapphire
        self.assertEqual(team_from_box(arr, w, h)[0], 1)
        arr[y0:y1, x0:x1] = (225, 150, 30)      # amber
        self.assertEqual(team_from_box(arr, w, h)[0], 0)
        arr[y0:y1, x0:x1] = (40, 40, 40)        # no box (menu)
        self.assertIsNone(team_from_box(arr, w, h)[0])


class Marker(unittest.TestCase):
    def test_box_sum(self):
        m = np.zeros((10, 10), bool)
        m[4:7, 4:7] = True
        self.assertEqual(box_sum(m, 3)[5, 5], 9)
        self.assertEqual(box_sum(m, 3)[0, 0], 0)

    def test_finds_green_ring_not_tower_green(self):
        a = np.zeros((200, 200, 3), np.uint8)
        a[20:34, 20:34] = (108, 179, 72)                   # lane-tower green: rejected
        yy, xx = np.mgrid[:200, :200]
        ring = (np.hypot(yy - 120, xx - 80) <= 7) & (np.hypot(yy - 120, xx - 80) >= 4)
        a[ring] = (35, 198, 114)                           # player_marker_self green
        pos, st = find_self_marker(a, 1080, (1000, 500))
        self.assertIsNotNone(pos)
        self.assertAlmostEqual(pos[0], 1080, delta=1)
        self.assertAlmostEqual(pos[1], 620, delta=1)
        self.assertGreater(st, 0)

    def test_no_marker(self):
        self.assertEqual(find_self_marker(np.zeros((50, 50, 3), np.uint8), 1080), (None, 0.0))


class HudReads(unittest.TestCase):
    def test_parse_souls(self):
        from deadlock_timers.detect.souls import parse_souls
        cases = {"2,520 SOULS": 2520, "1,240 SOULS 43 HAUNTED SOUL S": 1240, "600 sous": 600,
                 "372": 372, "7 815 ДУШИ": 7815, "9815": None, "#372": None, "": None,
                 "1,24": None, None: None}
        for t, v in cases.items():
            self.assertEqual(parse_souls(t), v, t)

    def test_souls_box_scales_from_bottom_left(self):
        from deadlock_timers.detect.souls import souls_box
        self.assertEqual(souls_box(1920, 1080), (111, 860, 245, 935))
        l, t, r, b = souls_box(2560, 1440)
        self.assertEqual(l, 148)
        self.assertAlmostEqual(b, 1440 - 145 * 1440 / 1080, delta=1)

    def test_item_slot_grid(self):
        from deadlock_timers.detect.items import item_slot_boxes
        bx = item_slot_boxes(1920, 1080)
        self.assertEqual(len(bx), P["item_rows"] * P["item_cols"])
        self.assertEqual(tuple(round(v) for v in bx[0]), (26, 946, 80, 1000))      # measured
        self.assertEqual(tuple(round(v) for v in bx[P["item_cols"]])[:2], (26, 1008))

    def test_empty_slot(self):
        from deadlock_timers.detect.items import slot_is_empty
        flat = np.full((54, 54, 3), (70, 80, 95), np.uint8)
        self.assertTrue(slot_is_empty(flat))
        rng = np.random.default_rng(0)
        art = (rng.random((54, 54, 3)) * 255).astype(np.uint8)
        self.assertFalse(slot_is_empty(art))

    def test_tpl_mask_drops_badge(self):
        from deadlock_timers.detect.items import tpl_mask
        m = tpl_mask(27)
        self.assertFalse(m[1, 25])          # tier badge corner
        self.assertTrue(m[20, 5])

    def test_scoreboard_tell(self):
        d = MatchDetector(gamedata=GD, source=_NoGame(), hero_index=[])
        tb = G.topbar_box(1920, 1080)
        arr = np.zeros((tb[3], tb[2] - tb[0], 3), np.uint8)
        self.assertFalse(d._scoreboard_open(arr, 1920, 1080, tb))
        y0, y1 = P["sb_pip_y"]
        for cx in G.slot_centers(1920, 1080):
            x = int(cx - tb[0])
            arr[y0 + 2:y0 + 6, x - 25:x + 25] = (80, 190, 120)       # green pip rows
        self.assertTrue(d._scoreboard_open(arr, 1920, 1080, tb))


class Income(unittest.TestCase):
    def setUp(self):
        from deadlock_timers.detect.income import IncomeTracker
        self.tr = IncomeTracker(GD)
        self.weak = next(c for c in GD["camps"] if c["kind"] == "weak")
        self.strong = next(c for c in GD["camps"] if c["kind"] == "strong")

    def run_seq(self, seq):
        evs = []
        for t, souls, pos in seq:
            evs += self.tr.observe(t, souls, pos)
        return evs

    def at(self, c, dx=0):
        return (c["x"] + dx, c["y"])

    def test_weak_camp_clear(self):
        t0, c = 300, self.weak                          # 5:00, weak camps up since 2:00
        seq = [(t0, 1000, self.at(c)), (t0 + 2, 1046, self.at(c)), (t0 + 4, 1092, self.at(c)),
               (t0 + 6, 1092, self.at(c))] + [(t0 + 6 + k, 1092, self.at(c)) for k in range(1, 8)]
        evs = [e for e in self.run_seq(seq) if e["type"] == "camp_cleared"]
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["camp"], c["name"])
        self.assertEqual(evs[0]["at"], t0 + 4)
        self.assertGreater(evs[0]["confidence"], 0)
        # its respawn timer now blocks a second clear right away
        self.assertFalse(self.tr.sched.is_up(c, t0 + 30))

    def test_shop_drop_is_not_income(self):
        t0, c = 300, self.weak
        seq = [(t0, 3000, self.at(c)), (t0 + 2, 500, self.at(c)), (t0 + 4, 500, self.at(c))] + \
              [(t0 + 4 + k, 500, self.at(c)) for k in range(1, 15)]
        self.assertEqual([e for e in self.run_seq(seq) if e["type"] == "camp_cleared"], [])

    def test_income_away_from_camps_is_not_a_camp(self):
        far = (0.0, -10000.0)                           # own base
        seq = [(400 + 2 * k, 1000 + 80 * k, far) for k in range(6)] + [(420 + k, 1400, far) for k in range(10)]
        self.assertEqual([e for e in self.run_seq(seq) if e["type"] == "camp_cleared"], [])

    def test_camp_not_spawned_yet(self):
        c = self.strong                                 # strong camps first spawn at 8:00
        seq = [(300, 1000, self.at(c)), (302, 1300, self.at(c)), (304, 1600, self.at(c))] + \
              [(304 + k, 1600, self.at(c)) for k in range(1, 10)]
        self.assertEqual([e for e in self.run_seq(seq) if e["type"] == "camp_cleared"], [])
        self.assertFalse(self.tr.diag[-1]["camp_up"])

    def test_gain_out_of_range_logged_not_emitted(self):
        t0, c = 300, self.weak
        seq = [(t0, 1000, self.at(c)), (t0 + 2, 1900, self.at(c)), (t0 + 4, 2800, self.at(c))] + \
              [(t0 + 4 + k, 2800, self.at(c)) for k in range(1, 10)]
        self.assertEqual([e for e in self.run_seq(seq) if e["type"] == "camp_cleared"], [])
        self.assertEqual(self.tr.diag[-1]["gain"], 1800)

    def test_secure_delay_counts_gain_after_leaving(self):
        t0, c = 300, self.weak
        away = next((c["x"] + dx, c["y"] + dy) for dx in range(-6000, 6001, 500) for dy in range(-6000, 6001, 500)
                    if all(math.hypot(o["x"] - c["x"] - dx, o["y"] - c["y"] - dy) > P["camp_radius"] + 500
                           for o in GD["camps"]))
        seq = [(t0, 1000, self.at(c)), (t0 + 2, 1046, self.at(c)), (t0 + 5, 1092, away)] + \
              [(t0 + 5 + k, 1092, away) for k in range(1, 10)]
        evs = [e for e in self.run_seq(seq) if e["type"] == "camp_cleared"]
        self.assertEqual(len(evs), 1)

    def test_box_event_at_crate(self):
        crate = next(b for b in GD["breakables"] if b["kind"] == "crate" and
                     all(math.hypot(c["x"] - b["x"], c["y"] - b["y"]) > P["camp_radius"] for c in GD["camps"]))
        pos = (crate["x"], crate["y"])
        t = 600                                          # 10:00 -> 18 + 20 = 38 souls
        evs = self.run_seq([(t, 1000, pos), (t + 1.5, 1038, pos)])
        boxes = [e for e in evs if e["type"] == "box"]
        if any(math.hypot(c["x"] - pos[0], c["y"] - pos[1]) <= P["camp_radius"] for c in GD["camps"]):
            self.skipTest("first crate sits inside a camp radius")
        self.assertEqual(len(boxes), 1)
        self.assertEqual(boxes[0]["kind"], "crate")

    def _lone(self, group):
        return next(b for b in GD["breakables"] if b["kind"] == "crate" and b["group"] == group and
                    all(math.hypot(c["x"] - b["x"], c["y"] - b["y"]) > P["camp_radius"] for c in GD["camps"]) and
                    all(o["group"] == group or math.hypot(o["x"] - b["x"], o["y"] - b["y"]) > 2 * P["box_radius"]
                        for o in GD["breakables"] if o["kind"] != "statue"))

    def test_no_box_event_before_the_box_has_spawned(self):
        """Real match 2026-11-28: 20 'box' rows before 3:00 and 22 in the 10:00 mid room before 10:00 -
        lane income next to crates that did not exist. A box pays only once its spawn group is up."""
        early = self._lone(0)
        pos = (early["x"], early["y"])
        self.assertEqual([e for e in self.run_seq([(90, 1000, pos), (91.5, 1021, pos)]) if e["type"] == "box"], [])
        late = self._lone(1)                              # 5:00 box
        pos = (late["x"], late["y"])
        self.assertEqual([e for e in self.run_seq([(240, 1000, pos), (241.5, 1026, pos)]) if e["type"] == "box"], [])
        got = [e for e in self.run_seq([(330, 1000, pos), (331.5, 1029, pos)]) if e["type"] == "box"]
        self.assertEqual(len(got), 1)

    def test_broken_box_cannot_pay_again_before_its_respawn(self):
        b = self._lone(0)
        pos = (b["x"], b["y"])
        n_here = sum(1 for o in GD["breakables"] if o["kind"] != "statue"
                     and math.hypot(o["x"] - b["x"], o["y"] - b["y"]) <= P["box_radius"])
        seq = [(600 + 2 * k, 1000 + 38 * k, pos) for k in range(n_here + 3)]
        got = [e for e in self.run_seq(seq) if e["type"] == "box"]
        self.assertEqual(len(got), n_here)                # each crate in reach once, then nothing is left
        again = self.run_seq([(600 + 181 + 40, 2000, pos), (600 + 181 + 42, 2040, pos)])
        self.assertEqual(len([e for e in again if e["type"] == "box"]), 1)

    def test_statue_uses_its_own_group_timing(self):
        st = next(b for b in GD["breakables"] if b["kind"] == "statue" and b["group"] == 2)   # mid room, 10:00
        pos = (st["x"], st["y"])
        evs = self.run_seq([(400 + k, None, pos) for k in range(5)])
        self.assertEqual([e for e in evs if e["type"] == "box" and e["kind"] == "statue"], [])
        self.run_seq([(500, None, (pos[0] + 5000, pos[1]))])          # walked away, came back after 10:00
        evs = self.run_seq([(601 + k, None, pos) for k in range(5)])
        self.assertEqual(len([e for e in evs if e["type"] == "box" and e["kind"] == "statue"]), 1)

    def test_bounty_scaling(self):
        from deadlock_timers.detect.income import camp_range
        lo0, hi0 = camp_range("weak", 0)
        lo20, hi20 = camp_range("weak", 20)
        self.assertAlmostEqual(lo20 / lo0, 1 + 0.0108 * 20)


class Objectives(unittest.TestCase):
    def test_midboss_kill_transition_sets_respawn(self):
        from deadlock_timers.detect.objectives import MidbossTracker
        m = MidbossTracker(420)
        for t in range(100, 110):
            m.observe(t, False)
        self.assertTrue(m.up)
        for t in range(600, 605):
            m.observe(t, True)
        self.assertFalse(m.up)
        self.assertEqual(m.killed_at, 600)
        self.assertEqual(m.respawn_at, 1020)
        for t in range(1020, 1025):
            m.observe(t, False)
        self.assertTrue(m.up)
        self.assertIsNone(m.respawn_at)

    def test_midboss_started_mid_cooldown_has_unknown_respawn(self):
        from deadlock_timers.detect.objectives import MidbossTracker
        m = MidbossTracker(420)
        for t in range(700, 705):
            m.observe(t, True)
        self.assertFalse(m.up)
        self.assertIsNone(m.respawn_at)

    def test_midboss_flicker_needs_confirmation(self):
        from deadlock_timers.detect.objectives import MidbossTracker
        m = MidbossTracker(420)
        for t in range(10):
            m.observe(t, False)
        m.observe(10, True)                    # one noisy frame
        m.observe(11, False)
        self.assertTrue(m.up)

    def test_midboss_icon_score_synthetic(self):
        from deadlock_timers.detect.objectives import midboss_icon_score
        arr = np.zeros((140, 1920, 3), np.uint8)
        self.assertEqual(midboss_icon_score(arr, 1920, 1080), 0.0)
        arr[98:110, 955:966] = 220             # white glyph
        self.assertGreaterEqual(midboss_icon_score(arr, 1920, 1080), P["mb_present"])

    def test_rift_sustained_change_only(self):
        from deadlock_timers.detect.objectives import RiftWatch
        rw = RiftWatch(GD["rifts"])
        sq = G.minimap_square(1920, 1080)
        box = G.minimap_box(1920, 1080)
        base = np.full((box[3] - box[1], box[2] - box[0], 3), 30, np.uint8)
        for t in range(600, 640):
            rw.observe(base, t, 1, R, sq, box[:2])
        x, y = G.world_to_minimap(GD["rifts"][0]["x"], GD["rifts"][0]["y"], 1, R, sq)
        hot = base.copy()
        hot[int(y - box[1]) - 4:int(y - box[1]) + 5, int(x - box[0]) - 4:int(x - box[0]) + 5] = (200, 60, 220)
        self.assertFalse(rw.observe(hot, 640, 1, R, sq, box[:2]))          # 1 frame: no
        rw.observe(base, 641, 1, R, sq, box[:2])
        got = [rw.observe(hot, 642 + k, 1, R, sq, box[:2]) for k in range(P["rift_confirm_reads"])]
        self.assertTrue(got[-1])
        self.assertEqual(rw.side, "York" if GD["rifts"][0]["x"] < 0 else "Greenwich")


class CampIconTests(unittest.TestCase):
    def test_up_then_cleared(self):
        from deadlock_timers.detect.objectives import CampIcons
        c = next(x for x in GD["camps"] if x["kind"] == "weak")
        ci = CampIcons([c], GD["timers"])
        for t in range(200, 210):
            ci.observe({c["name"]: 0.25}, t)
        self.assertTrue(ci.public()[c["name"]]["up"])
        evs = []
        for t in range(300, 310):
            evs += ci.observe({c["name"]: 0.0}, t)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["at"], 300)
        self.assertFalse(ci.public()[c["name"]]["up"])

    def test_before_first_spawn_ignored(self):
        from deadlock_timers.detect.objectives import CampIcons
        c = next(x for x in GD["camps"] if x["kind"] == "strong")
        ci = CampIcons([c], GD["timers"])
        for t in range(100, 120):
            ci.observe({c["name"]: 0.0}, t)
        self.assertEqual(ci.public(), {})


class _BoomSource:
    def rect(self):
        raise RuntimeError("boom")


class _NoGame:
    def rect(self):
        return None


class _Log:
    def __init__(self):
        self.rows = []

    def record(self, comp, kind, **kw):
        self.rows.append((comp, kind, kw))


class DetectorRobustness(unittest.TestCase):
    def test_thread_never_crashes_and_logs(self):
        log = _Log()
        d = MatchDetector(log=log, hz=50, gamedata=GD, source=_BoomSource(), hero_index=[])
        d.start()
        time.sleep(0.2)
        d.stop()
        self.assertFalse(d._thread.is_alive())
        self.assertTrue(any(k == "tick_error" for _, k, _ in log.rows))

    def test_no_game_window_is_a_problem_not_an_error(self):
        d = MatchDetector(gamedata=GD, source=_NoGame(), hero_index=[])
        st = d.tick()
        self.assertIn("game window not found", st["problems"])
        for k in ("my_hero", "my_hero_conf", "team", "allies", "enemies", "lane", "lane_conf",
                  "lane_changed_at", "enemy_laners", "ally_laner", "seq", "problems"):
            self.assertIn(k, d.state())

    def test_seq_increments_only_on_change(self):
        d = MatchDetector(gamedata=GD, source=_NoGame(), hero_index=[])
        s1 = d.tick()["seq"]
        s2 = d.tick()["seq"]
        self.assertEqual(s1, s2)

    def test_clock_jump_back_resets_match(self):
        log = _Log()
        d = MatchDetector(log=log, gamedata=GD, source=_NoGame(), hero_index=[])
        d.set_match_time(1200)
        d.slots[0]["hero"] = "Haze"
        d.set_match_time(30)
        self.assertIsNone(d.slots[0]["hero"])
        self.assertTrue(any(k == "new_match" for _, k, _ in log.rows))


@unittest.skipUnless(HAVE_PIL, "needs Pillow")
class SyntheticMatcher(unittest.TestCase):
    def test_matcher_finds_its_own_template_and_gates_noise(self):
        from PIL import Image
        from deadlock_timers.detect.topbar import PortraitMatcher
        rng = np.random.default_rng(1)
        imgs = {}
        for name in ("A", "B", "C"):
            a = np.zeros((128, 128, 4), np.uint8)
            a[16:112, 16:112, :3] = (rng.random((12, 12, 3)) * 255).astype(np.uint8).repeat(8, 0).repeat(8, 1)
            a[16:112, 16:112, 3] = 255
            imgs[name] = Image.fromarray(a, "RGBA")
        idx = [{"name": n, "sm": [n]} for n in imgs]
        m = PortraitMatcher(idx, P, load=lambda p: imgs[p])
        frame = Image.new("RGB", (1920, 120), (30, 30, 30))
        cx = G.slot_centers(1920, 1080)[3]
        art = imgs["B"].resize((70, 70))
        frame.paste(art, (int(cx - 35 + 1), 42 - 35), art)
        sc = m.score_patch(m.slot_patch(frame, (0, 0), cx, 1080))
        hero, score, margin = m.rank(sc)
        self.assertEqual(hero, "B")
        self.assertGreater(score, 0.8)
        self.assertGreater(margin, P["hero_min_margin"])
        empty = m.score_patch(m.slot_patch(Image.new("RGB", (1920, 120), (30, 30, 30)), (0, 0), cx, 1080))
        self.assertLess(max(empty.values()), P["hero_min_score"])


CALIB = Path(os.environ.get("LOCALAPPDATA", "")) / "deadlock-timers" / "calib"


@unittest.skipUnless(sys.platform == "win32" and HAVE_PIL and
                     (CALIB / "20261128-163734_full.png").exists(), "Windows + calib fixtures")
class RealScreenshots(unittest.TestCase):
    def test_fixture_heroes_team_self_lane(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import detect_bench
        for fx in detect_bench.FIXTURES[:3]:
            st, _ = detect_bench.run_fixture(fx)
            self.assertEqual(st["team"], fx["team"])
            self.assertEqual(st["my_hero"], fx["my_hero"])
            right = sum(s["hero"] == (t or None) for s, t in zip(st["slots"], fx["slots"]))
            wrong = sum(s["hero"] is not None and s["hero"] != t for s, t in zip(st["slots"], fx["slots"]))
            self.assertEqual(wrong, 0, fx["file"])
            self.assertGreaterEqual(right, 10, fx["file"])
            if fx["lane"]:
                self.assertEqual(st["lane"], fx["lane"])


if __name__ == "__main__":
    unittest.main()


class IncomeWiring(unittest.TestCase):
    """Review 2026-11-28: IncomeTracker was built but never fed, so camp_cleared / box events never
    reached the app in a live match. _income_tick (called each detector tick) feeds it."""

    def test_detector_tick_turns_soul_income_at_a_camp_into_a_camp_event(self):
        d = MatchDetector(log=_Log(), gamedata=GD, source=_NoGame(), hero_index=[])
        c = next(c for c in GD["camps"] if c["kind"] == "weak")
        t = [300.0]
        d.match_time = lambda: t[0]
        d._pos_world = (c["x"], c["y"])
        d.souls_conf = 1.0
        for k, souls in enumerate([1000, 1046, 1092] + [1092] * 10):
            t[0] = 300.0 + 2 * k
            d.souls = souls
            d._income_tick()
        evs = d._compose([])["camp_events"]
        self.assertEqual([e["camp"] for e in evs if e["type"] == "camp_cleared"], [c["name"]])

    def test_no_match_time_no_events(self):
        d = MatchDetector(gamedata=GD, source=_NoGame(), hero_index=[])
        self.assertEqual(d._income_tick(), [])

    def test_event_logging_survives_the_kind_field(self):
        """camp_icon_cleared / camp_cleared / box events all carry 'kind': logging them must not raise
        (it did: TypeError 'multiple values for argument kind' -> detector tick error, batch lost)."""
        from deadlock_timers.failures import FailureLog
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            log = FailureLog(Path(td) / "f.db")
            d = MatchDetector(log=log, gamedata=GD, source=_NoGame(), hero_index=[])
            d._log_event({"type": "camp_icon_cleared", "camp": "x", "kind": "weak", "at": 1.0, "confidence": 0.5})
            log.db.close()
        d = MatchDetector(log=_Log(), gamedata=GD, source=_NoGame(), hero_index=[])
        d._log_event({"type": "box", "kind": "crate", "x": 1, "y": 2, "at": 3})
        self.assertEqual(d.log.rows[-1][1], "box")
        self.assertEqual(d.log.rows[-1][2]["camp_kind"], "crate")

    def test_failure_log_accepts_a_kind_detail(self):
        """The class fix: FailureLog.record(component, kind, /, **detail) - engine 'unknown_kind',
        control 'request_failed' and clock 'clock_unavailable' all pass kind=... as a detail."""
        from deadlock_timers.failures import FailureLog
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            log = FailureLog(Path(td) / "f.db")
            log.record("control", "request_failed", kind="settings", error="x")
            log.record("detect", "camp_icon_cleared", **{"type": "camp_icon_cleared", "kind": "weak"})
            rows = log.recent()
            log.db.close()
        self.assertEqual(len(rows), 2)
        self.assertIn('"kind": "settings"', rows[-1][3] if rows[-1][2] == "request_failed" else rows[0][3])


class FirstCampWaitTests(unittest.TestCase):
    """Live 2026-11-28: waiting at the first small camp before its 2:00 spawn rejected the clear."""
    def test_waiting_for_spawn_then_clearing_counts(self):
        from deadlock_timers.detect.income import IncomeTracker
        from deadlock_timers.routes import load_gamedata
        gd = load_gamedata()
        tr = IncomeTracker(gd)
        weak = next(c for c in gd["camps"] if c["kind"] == "weak")
        pos = (weak["x"], weak["y"])
        souls, evs = 500, []
        for t in range(110, 120):                 # arrive at 1:50, nothing yet
            evs += tr.observe(float(t), souls, pos)
        for t in range(121, 135, 3):              # 2:01.. creatures die: several rises
            souls += 30
            evs += tr.observe(float(t), souls, pos)
        for t in range(135, 150):                 # quiet: camp empty
            evs += tr.observe(float(t), souls, pos)
        cleared = [e for e in evs if e["type"] == "camp_cleared"]
        self.assertEqual(len(cleared), 1, tr.diag)
        self.assertEqual(cleared[0]["camp"], weak["name"])
        self.assertGreaterEqual(cleared[0]["confidence"], 0.38)
        self.assertTrue(tr.diag and tr.diag[-1]["camp_up"])
