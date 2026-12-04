"""Zoomed real-map route view (route_view.py) + walking polylines (navgrid.path) + trip re-ordering.

player feedback: "box routes still need serious work ... a zoomed up map view with a little more exact lines
drawn for them. Also, use the real map but capture and zoom it."
"""
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from deadlock_timers import attention as A  # noqa: E402
from deadlock_timers import config as C  # noqa: E402
from deadlock_timers import route_view as V  # noqa: E402
from deadlock_timers import routes as R  # noqa: E402
from deadlock_timers.app import View  # noqa: E402
from deadlock_timers.detect.geometry import world_to_minimap  # noqa: E402
from deadlock_timers.navgrid import BUILDING, OUT, WALK, NavGrid, load_grid  # noqa: E402
from deadlock_timers.placement import card_layout, hud_obstacles, overlaps  # noqa: E402

try:
    from test_resolutions import SCREENS, TALL_CARD  # noqa: E402
except Exception:                                     # run from another cwd
    from tests.test_resolutions import SCREENS, TALL_CARD  # noqa: E402

try:
    import PIL  # noqa: F401
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

GD = R.load_gamedata()
GRID = load_grid()
RAD = GD["map_radius"]


def samples(grid, pl, per_cell=4):
    for a, b in zip(pl, pl[1:]):
        d = math.hypot(b[0] - a[0], b[1] - a[1])
        n = max(1, int(d / grid.unit * per_cell))
        for i in range(n + 1):
            t = i / n
            yield grid.kind_at(a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))


def tiny_grid(rows):
    n = len(rows)
    return NavGrid({"cells": n, "rows": rows}, radius=n * 50.0)


class WalkingPaths(unittest.TestCase):
    def test_wall_forces_a_detour(self):
        # a vertical off-map wall with a gap at the bottom: the path must go through the gap
        rows = ["1" * 12] * 2 + ["111110111111"] * 8 + ["1" * 12] * 2
        g = tiny_grid(rows)
        a, b = g.to_world((2, 4)), g.to_world((9, 4))
        pl = g.path(a, b)
        self.assertIsNotNone(pl)
        self.assertEqual(pl[0], a)
        self.assertEqual(pl[-1], b)
        self.assertNotIn(OUT, list(samples(g, pl, 8)))
        straight = math.hypot(b[0] - a[0], b[1] - a[1])
        self.assertGreater(sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(pl, pl[1:])), straight * 1.3)

    def test_open_ground_is_one_straight_segment(self):
        g = tiny_grid(["1" * 10] * 10)
        pl = g.path(g.to_world((1, 1)), g.to_world((8, 6)))
        self.assertEqual(len(pl), 2)

    def test_buildings_cost_more_so_the_path_goes_around_when_cheap(self):
        rows = ["1" * 12] + ["1" + "2" * 10 + "1"] * 10 + ["1" * 12]
        g = tiny_grid(rows)
        pl = g.path(g.to_world((0, 5)), g.to_world((11, 5)))
        # through = 11 cells x3; around = ~11 + 2 x 5 detour on street: cheaper, so no building cells
        self.assertEqual(sum(1 for k in samples(g, pl) if k == BUILDING), 0)

    def test_real_trip_legs_never_cross_off_map(self):
        n = 0
        for lane in GD["lane_paths"]:
            for team in (0, 1):
                plan = R.plan_route(GD, lane, team, grid=GRID)
                for trip in plan.trips[:4]:
                    pts = [plan.anchor] + [s.p for s in trip] + [plan.anchor]
                    for a, b in zip(pts, pts[1:]):
                        pl = GRID.path(a[:2], b[:2])
                        self.assertIsNotNone(pl, (lane, team))
                        inner = pl[1:-1]
                        for p in inner:                       # waypoints sit on walkable / building cells
                            self.assertNotEqual(GRID.kind_at(*p), OUT)
                        # between the snapped end cells (a box may sit on a wall edge) nothing is off-map
                        cells = GRID.smooth(GRID.path_cells(a[:2], b[:2]))
                        ks = list(samples(GRID, [GRID.to_world(c) for c in cells], 8))
                        self.assertEqual(ks.count(OUT), 0, (lane, team, a, b))
                        n += 1
        self.assertGreater(n, 50)

    def test_smoothing_never_costs_more_than_the_grid_path(self):
        plan = R.plan_route(GD, "Broadway", 0, grid=GRID)
        for s in plan.stops[:25]:
            cells = GRID.path_cells(plan.anchor[:2], s.p[:2])
            sm = GRID.smooth(cells)
            raw = sum(GRID._seg_cost(a, b) for a, b in zip(cells, cells[1:]))
            new = sum(GRID._seg_cost(a, b) for a, b in zip(sm, sm[1:]))
            self.assertLessEqual(new, raw * 1.03 + 1e-6)

    def test_planned_eta_matches_the_drawn_path(self):
        import route_audit as RA
        rows = RA.report(GD, GRID, times=(180, 630))
        bad = [(r[0], r[1], r[2], r[5]["issues"]) for r in rows if r[5]["issues"]]
        self.assertEqual(bad, [])


class Placement(unittest.TestCase):
    def frames(self):
        for W, H, inset in SCREENS:
            for ox, oy in ((0, 0), (1920, 0), (-W, 120)):       # primary, second monitor, left monitor
                lay = card_layout((ox, oy, W, H), clamp=inset)
                yield (W, H, inset, ox, oy), lay

    def test_zoom_never_overlaps_capture_or_minimap_layer(self):
        for key, lay in self.frames():
            fr = lay["frame"]
            zr = V.zoom_rect(fr)
            self.assertFalse(overlaps(zr, V.capture_box(fr)), key)
            self.assertFalse(overlaps(zr, V.exclusion_box(fr)), key)
            # the minimap layer window itself (minimap_layer pads the square by MM_POLICY pad)
            cx, cy, L = V.minimap_square_screen(fr)
            p = 12 * fr[3] / 1080
            self.assertFalse(overlaps(zr, (cx - L / 2 - p, cy - L / 2 - p, cx + L / 2 + p, cy + L / 2 + p)), key)

    def test_zoom_inside_the_game_and_clear_of_hud_and_card(self):
        for key, lay in self.frames():
            W, H, inset, ox, oy = key
            zr = V.zoom_rect(lay["frame"])
            self.assertGreaterEqual(zr[0], ox, key)
            self.assertLessEqual(zr[2], ox + W, key)
            self.assertGreaterEqual(zr[1], oy, key)
            self.assertLessEqual(zr[3], oy + H, key)
            for name, box in hud_obstacles((ox, oy, W, H), inset).items():
                self.assertFalse(overlaps(zr, box), (key, name))
            card = (lay["x"], lay["y"], lay["x"] + 296 * lay["s"], lay["y"] + TALL_CARD * lay["s"])
            self.assertFalse(overlaps(zr, card), key)
            side = zr[2] - zr[0]
            self.assertEqual(side, zr[3] - zr[1])
            self.assertAlmostEqual(side, V.RV_POLICY["win"] * H / 1080, delta=1)

    def test_1080p_spot_is_above_the_minimap(self):
        zr = V.zoom_rect((0, 0, 1920, 1080))
        cb = V.capture_box((0, 0, 1920, 1080))
        self.assertLessEqual(zr[3], cb[1])
        self.assertLessEqual(zr[2], 1920)


class CropMath(unittest.TestCase):
    def test_covers_points_with_margin_and_caps_zoom(self):
        pts = [(100, 100), (130, 110), (120, 140)]
        x0, y0, side = V.crop_for(pts, (386, 386), 330, 9)
        for x, y in pts:
            self.assertGreaterEqual(x - x0, 9 - 1e-9)
            self.assertGreaterEqual(x0 + side - x, 9 - 1e-9)
            self.assertGreaterEqual(y - y0, 9 - 1e-9)
            self.assertGreaterEqual(y0 + side - y, 9 - 1e-9)
        self.assertGreaterEqual(side, 330 / V.RV_POLICY["zoom_max"] - 1e-9)
        self.assertLessEqual(330 / side, V.RV_POLICY["zoom_max"] + 1e-9)

    def test_wide_trip_zooms_out(self):
        x0, y0, side = V.crop_for([(10, 10), (210, 50)], (386, 386), 330, 9)
        self.assertAlmostEqual(side, 218)

    def test_slides_inside_the_capture(self):
        x0, y0, side = V.crop_for([(2, 380)], (386, 386), 330, 9)
        self.assertGreaterEqual(x0, 0)
        self.assertLessEqual(y0 + side, 386 + 1e-9)

    def test_sticky_while_points_stay_inside(self):
        c1 = V.crop_for([(100, 100), (140, 120)], (386, 386), 330, 9)
        c2 = V.crop_for([(103, 101), (141, 122)], (386, 386), 330, 9, prev=c1, inner=5)
        self.assertEqual(c1, c2)
        c3 = V.crop_for([(103, 101), (200, 122)], (386, 386), 330, 9, prev=c1, inner=5)
        self.assertNotEqual(c1, c3)

    def test_empty(self):
        self.assertIsNone(V.crop_for([], (386, 386), 330, 9))


class Spread(unittest.TestCase):
    def test_stacked_discs_are_pushed_apart_and_stay_inside(self):
        pts = [(50, 50), (52, 51), (50, 50), (300, 300)]
        out = V.spread(pts, [10, 10, 10, 10], 330)
        for i in range(4):
            for j in range(i + 1, 4):
                self.assertGreaterEqual(math.hypot(out[i][0] - out[j][0], out[i][1] - out[j][1]), 20.0, (i, j))
            self.assertTrue(10 <= out[i][0] <= 320 and 10 <= out[i][1] <= 320)
        self.assertEqual(out[3], (300, 300))                     # nothing near it: untouched

    def test_separate_discs_do_not_move(self):
        pts = [(50, 50), (100, 50)]
        self.assertEqual(V.spread(pts, [10, 10], 330), pts)


class TeamRotation(unittest.TestCase):
    def test_team1_is_the_180_rotation_in_image_px(self):
        fr = (0, 0, 1920, 1080)
        sq = V.minimap_square_screen(fr)
        cb = V.capture_box(fr)
        cx, cy = sq[0] - cb[0], sq[1] - cb[1]
        for x, y in ((3000, -2000), (-7228, 1500), (0, 0)):
            a = V.to_img((x, y), 0, RAD, sq, cb)
            b = V.to_img((x, y), 1, RAD, sq, cb)
            self.assertAlmostEqual(a[0] - cx, -(b[0] - cx), places=6)
            self.assertAlmostEqual(a[1] - cy, -(b[1] - cy), places=6)

    def test_own_base_is_at_the_bottom_for_both_teams(self):
        fr = (0, 0, 1920, 1080)
        sq = V.minimap_square_screen(fr)
        for team in (0, 1):
            plan = R.plan_route(GD, "Broadway", team, grid=GRID)
            base = R.point_at_depth(GD["lane_paths"]["Broadway"], 6000, team)
            enemy = R.point_at_depth(GD["lane_paths"]["Broadway"], -6000, team)
            self.assertGreater(world_to_minimap(base[0], base[1], team, RAD, sq)[1],
                               world_to_minimap(enemy[0], enemy[1], team, RAD, sq)[1])
            self.assertTrue(plan.trips)


def map_for(plan, trip, player=None, taken=()):
    return {"anchor": plan.anchor, "trip": [s.p for s in trip], "stops": [R.stop_meta(s) for s in trip],
            "taken": list(taken), "team": plan.team, "player": player, "eta_s": plan.eta_s(trip)}


class Scene(unittest.TestCase):
    def test_legs_start_at_player_and_end_back_in_lane(self):
        plan = R.plan_route(GD, "York", 1, grid=GRID)
        trip = plan.trips[0]
        pl = (plan.anchor[0] + 300, plan.anchor[1] - 200)
        sc = V.build_scene(map_for(plan, trip, player=pl), V.PathCache(GRID))
        self.assertTrue(sc["from_player"])
        self.assertEqual(len(sc["legs"]), len(trip) + 1)
        self.assertEqual(sc["legs"][0][0][0], pl)
        self.assertEqual(sc["legs"][-1][1], "back")
        self.assertEqual(sc["legs"][-1][0][-1], tuple(plan.anchor[:2]))
        self.assertEqual([s["n"] for s in sc["stops"]], list(range(1, len(trip) + 1)))

    def test_far_player_falls_back_to_the_lane_anchor(self):
        plan = R.plan_route(GD, "York", 1, grid=GRID)
        sc = V.build_scene(map_for(plan, plan.trips[0], player=(0.0, 0.0)), V.PathCache(GRID))
        self.assertFalse(sc["from_player"])
        self.assertEqual(sc["start"], tuple(plan.anchor[:2]))

    def test_no_trip_no_scene(self):
        self.assertIsNone(V.build_scene({}, V.PathCache(GRID)))
        self.assertIsNone(V.build_scene({"anchor": (0, 0, 0), "trip": []}, V.PathCache(GRID)))

    def test_tunnel_and_roof_flags(self):
        plan = R.plan_route(GD, "Broadway", 0, grid=GRID)
        tun = [s for s in plan.stops if s.z < R.ROUTE_POLICY["tunnel_z"] and not s.zone]
        self.assertTrue(tun)
        self.assertTrue(R.stop_meta(tun[0])["tunnel"])
        roof = [s for s in plan.stops if s.roof]
        self.assertTrue(R.stop_meta(roof[0])["roof"])


class ChainScene(unittest.TestCase):
    def test_chain_is_one_line_from_you_with_no_way_back_and_the_crop_follows_you(self):
        plan = R.plan_route(GD, "York", 0, grid=GRID)
        stops = plan.trips[0] + plan.trips[1]
        pl = (stops[0].x + 400, stops[0].y)
        m = dict(map_for(plan, stops, player=pl), mode="chain", eta_s=41)
        sc = V.build_scene(m, V.PathCache(GRID))
        self.assertEqual(len(sc["legs"]), min(len(stops), V.RV_POLICY["chain_draw_legs"]))   # next legs only, no back leg
        self.assertTrue(all(k == "go" for _, k, _ in sc["legs"]))
        self.assertEqual([st["n"] for st in sc["stops"]], list(range(1, len(stops) + 1)))
        self.assertNotIn(sc["anchor"], V.scene_points(sc))
        self.assertEqual(sc["chip"], "\u224841 s chain")

    def test_nearby_has_no_order_only_the_nearest_path(self):
        plan = R.plan_route(GD, "York", 0, grid=GRID)
        stops = plan.trips[0]
        m = dict(map_for(plan, stops, player=(stops[0].x + 300, stops[0].y)), mode="nearby", eta_s=None)
        sc = V.build_scene(m, V.PathCache(GRID))
        self.assertEqual(len(sc["legs"]), 1)
        self.assertTrue(all(st["n"] is None for st in sc["stops"]))
        self.assertEqual([st["hl"] for st in sc["stops"]], [True] + [False] * (len(stops) - 1))

    def test_box_view_config(self):
        self.assertEqual(C.DEFAULTS["box_view"], "chain")
        for ok in ("chain", "nearby", "route", "off"):
            self.assertTrue(C.CONFIG_POLICY["box_view"](ok))
        self.assertFalse(C.CONFIG_POLICY["box_view"]("trip"))

    def test_zoom_window_is_smaller(self):
        self.assertLessEqual(V.RV_POLICY["win"], 260)                 # player feedback: "a little smaller"


class Reorder(unittest.TestCase):
    def test_player_near_the_far_end_reverses_the_trip(self):
        plan = R.plan_route(GD, "York", 1, grid=GRID)
        tr = R.RouteTracker(plan)
        now = 200
        trip = tr.current_trip(now)
        self.assertGreaterEqual(len(trip), 3)
        before = [s.id for s in trip]
        last = trip[-1]
        changed = tr.reorder_from((last.x, last.y), now)
        after = [s.id for s in tr.current_trip(now)]
        self.assertEqual(sorted(before), sorted(after))          # same stops, only the order
        if changed:
            self.assertEqual(after[0], last.id)
        self.assertEqual(tr.next(now, 1)[0].id, after[0])         # hotkey 'took' follows the new order

    def test_no_flicker_at_the_anchor(self):
        plan = R.plan_route(GD, "Greenwich", 0, grid=GRID)
        tr = R.RouteTracker(plan)
        before = [s.id for s in tr.current_trip(200)]
        tr.reorder_from(plan.anchor[:2], 200)
        self.assertEqual(before, [s.id for s in tr.current_trip(200)])   # planned from the anchor already

    def test_none_position_is_a_no_op(self):
        plan = R.plan_route(GD, "York", 0, grid=GRID)
        self.assertFalse(R.RouteTracker(plan).reorder_from(None, 200))


class Gate(unittest.TestCase):
    def _v(self, **kw):
        base = dict(header="", health=[], toast=[], rows=[], items=[], intel=[], hidden=False, alerts=[],
                    clock="5:00", source="locked", toast_kinds=[],
                    route=["Boxes · 17 s trip, after your wave", "1. 2 crates", "2. 1 buff box"],
                    map={"anchor": (0, 0, 0), "trip": [(1, 1, 0), (2, 2, 0)], "team": 0})
        base.update(kw)
        return View(**base)

    def test_shows_only_when_the_card_shows_a_trip(self):
        on = A.card_view(self._v(), A.Facts(now=200, trip_up=True, trip_len=2), A.new_memory())
        self.assertTrue(V.visible(on))
        self.assertFalse(V.visible(on, "minimap"))
        self.assertFalse(V.visible(on, "off"))
        no_trip = A.card_view(self._v(), A.Facts(now=200, trip_up=False), A.new_memory())
        self.assertFalse(V.visible(no_trip))
        late = A.card_view(self._v(), A.Facts(now=900, trip_up=True, trip_len=2), A.new_memory())
        self.assertFalse(V.visible(late))                         # laning over (14:00)
        pre = A.card_view(self._v(), A.Facts(now=None), A.new_memory())
        self.assertFalse(V.visible(pre))

    def test_shop_and_hidden_close_it(self):
        shop = A.card_view(self._v(), A.Facts(now=200, trip_up=True, trip_len=2, shop_open=True), A.new_memory())
        self.assertFalse(V.visible(shop))
        hid = A.card_view(self._v(hidden=True), A.Facts(now=200, trip_up=True, trip_len=2), A.new_memory())
        self.assertFalse(V.visible(hid))
        self.assertFalse(V.visible(None))

    def test_config_values(self):
        self.assertIs(C.DEFAULTS["hide_overlay_from_recordings"], True)     # clean OBS montages by default
        self.assertEqual(C.DEFAULTS["route_view"], "zoom")
        self.assertTrue(C.CONFIG_POLICY["route_view"]("minimap"))
        self.assertFalse(C.CONFIG_POLICY["route_view"]("big"))


class TextureFit(unittest.TestCase):
    def test_fit_square_scales_with_the_hud(self):
        for H in (1080, 1440, 2160):
            fr = (0, 0, H * 16 // 9, H)
            cx, cy, L = V.minimap_square_screen(fr)
            fx, fy, fl = V.fit_square(fr)
            s = H / 1080
            self.assertAlmostEqual(fl - L, V.RV_POLICY["fit_dl"] * s)
            self.assertAlmostEqual(fx - cx, V.RV_POLICY["fit_dx"] * s)

    def test_tex_box_maps_the_map_square_onto_the_whole_texture(self):
        fr = (0, 0, 1920, 1080)
        sq = V.fit_square(fr)
        cb = V.capture_box(fr)
        crop = (sq[0] - sq[2] / 2 - cb[0], sq[1] - sq[2] / 2 - cb[1], sq[2])
        b = V.tex_box(crop, cb, sq, V.TEX_N)
        P = V.TEX_PAD
        for got, want in zip(b, (P, P, P + V.TEX_N, P + V.TEX_N)):
            self.assertAlmostEqual(got, want, places=6)

    def test_zoom_cap(self):
        self.assertLessEqual(V.RV_POLICY["zoom_max"], 4.0)        # crisp: ~1.5x of the 1024 px texture


@unittest.skipUnless(HAVE_PIL, "Pillow")
class CrispBase(unittest.TestCase):
    def synth_capture(self, team, fr, dot=None):
        """A capture drawn FROM the texture in a known palette (+ an optional 'hero' dot)."""
        from PIL import Image, ImageDraw
        cb = V.capture_box(fr)
        sq = V.fit_square(fr)
        W, H = cb[2] - cb[0], cb[3] - cb[1]
        mb = V.MapBase(dict(V.RV_POLICY, pal_street=(10, 10, 10), pal_building=(70, 76, 70)))
        a, _ = V._texture(team)
        box = V.tex_box((0, 0, W), cb, sq, V.TEX_N)
        rgb, _ = mb._static(team, box, (W, H))
        im = Image.fromarray(rgb.clip(0, 255).astype("uint8"), "RGB")
        if dot:
            ImageDraw.Draw(im).ellipse([dot[0] - 6, dot[1] - 6, dot[0] + 6, dot[1] + 6], fill=(240, 220, 190))
        return im, cb, sq

    def test_prewarm_fills_the_texture_cache(self):
        V._texture.cache_clear()
        V.prewarm_textures()
        self.assertEqual(V._texture.cache_info().currsize, 2)    # first zoom frame: no 0.5 s flood fill

    def test_palette_refit_from_the_capture(self):
        fr = (0, 0, 1920, 1080)
        cap, cb, sq = self.synth_capture(1, fr)
        mb = V.MapBase(dict(V.RV_POLICY, pal_ema=1.0))
        mb.refit(cap, cb, sq, 1, 0.0)
        street, bld = mb.pal
        self.assertLess(abs(street - 10).max(), 8)
        self.assertLess(abs(bld - (70, 76, 70)).max(), 10)

    def test_dynamic_pixels_come_from_the_live_capture_only(self):
        fr = (0, 0, 1920, 1080)
        cap, cb, sq = self.synth_capture(0, fr, dot=(190, 190))
        mb = V.MapBase(dict(V.RV_POLICY, pal_street=(10, 10, 10), pal_building=(70, 76, 70)))
        crop = (150.0, 150.0, 80.0)
        out = mb.render(cap, cb, sq, 0, crop, 320)
        z = 320 / 80
        hero = out.getpixel((round((190 - 150) * z), round((190 - 150) * z)))
        self.assertGreater(min(hero), 180)                         # the live 'hero' is in the zoom
        static = mb.render(cap, cb, sq, 0, crop, 320, dynamic=False)
        self.assertLess(max(static.getpixel((round((190 - 150) * z), round((190 - 150) * z)))), 120)

    def test_camps_inside_the_zoom_capture_are_dropped(self):
        from deadlock_timers.minimap_layer import camps_outside
        fr = (0, 0, 1920, 1080)
        sq = V.minimap_square_screen(fr)
        c_in = {"x": 0.0, "y": 0.0}
        c_out = {"x": 9000.0, "y": 9000.0}
        x, y = world_to_minimap(0, 0, 0, RAD, sq)
        kept = camps_outside([c_in, c_out], (x - 20, y - 20, x + 20, y + 20), 0, RAD, sq)
        self.assertEqual(kept, [c_out])


@unittest.skipUnless(HAVE_PIL, "Pillow")
class SelfIndicator(unittest.TestCase):
    """player feedback: "edits a smaller icon for my character" - the game's own self indicator, found in the live
    capture, cut out of the ~4x layer and drawn at ~native size on its exact centre, pointer included."""
    synth_capture = CrispBase.synth_capture

    def with_self(self, team, fr, c, facing_deg):
        from PIL import ImageDraw
        cap, cb, sq = self.synth_capture(team, fr)
        d = ImageDraw.Draw(cap)
        a = math.radians(facing_deg)
        tip = (c[0] + 19.5 * math.cos(a), c[1] + 19.5 * math.sin(a))
        b1 = (c[0] + 11 * math.cos(a + 0.9), c[1] + 11 * math.sin(a + 0.9))
        b2 = (c[0] + 11 * math.cos(a - 0.9), c[1] + 11 * math.sin(a - 0.9))
        d.polygon([tip, b1, b2], fill=(1, 90, 50), outline=(226, 214, 168))
        d.ellipse([c[0] - 12, c[1] - 12, c[0] + 12, c[1] + 12], fill=(140, 140, 100))   # tan ring
        d.ellipse([c[0] - 8, c[1] - 8, c[0] + 8, c[1] + 8], fill=(37, 200, 113))       # green eye
        d.ellipse([c[0] - 3, c[1] - 3, c[0] + 3, c[1] + 3], fill=(0, 0, 0))            # pupil
        return cap, cb, sq

    def test_centre_and_facing_are_found(self):
        fr = (0, 0, 1920, 1080)
        for deg in (100, -60, 150, 10):
            cap, cb, sq = self.with_self(0, fr, (190.0, 200.0), deg)
            c = V.find_self(cap, 1.0, hint=(194.0, 197.0))
            self.assertLess(math.hypot(c[0] - 190.5, c[1] - 200.5), 1.0)
            f = V.self_facing(cap, c, 1.0)
            self.assertIsNotNone(f)
            self.assertLess(abs((math.degrees(f) - deg + 180) % 360 - 180), 10, deg)
        self.assertIsNone(V.find_self(cap, 1.0, hint=(60.0, 60.0)))            # nothing near the hint

    def test_magnified_icon_is_replaced_by_a_native_size_one_on_its_centre(self):
        import numpy as np
        fr = (0, 0, 1920, 1080)
        c = (190.0, 200.0)
        cap, cb, sq = self.with_self(0, fr, c, 100)
        pol = dict(V.RV_POLICY, pal_street=(10, 10, 10), pal_building=(70, 76, 70))
        mb = V.MapBase(pol)
        crop, side_px = (150.0, 160.0, 80.0), 320                              # 4x
        hint = (c[0] + 2, c[1] - 2)
        cut, me = V.self_icon(mb, cap, cb, sq, 0, crop, side_px, 1.0, hint, pol)
        self.assertIsNotNone(cut)
        big = np.asarray(mb.render(cap, cb, sq, 0, crop, side_px), np.int32)
        small = np.asarray(mb.render(cap, cb, sq, 0, crop, side_px, cut=cut), np.int32)

        def green(a):
            return int(((a[..., 1] >= 160) & (a[..., 0] <= 85) & (a[..., 1] - a[..., 0] >= 110)).sum())
        self.assertGreater(green(big), 2500)                                    # ~16 px eye at 4x
        self.assertLess(green(small), 40)                                       # cut out of the zoom layer
        patch, (px, py) = me
        self.assertLessEqual(patch.size[0], 2 * pol["self_r"] * pol["self_scale"] + 4)   # ~native size
        z = side_px / crop[2]
        cx, cy = (cut[0] - crop[0]) * z, (cut[1] - crop[1]) * z
        self.assertLess(abs(px + patch.size[0] / 2 - cx), 1.5)                   # on the exact centre
        self.assertLess(abs(py + patch.size[1] / 2 - cy), 1.5)
        pa = np.asarray(patch, np.int32)
        self.assertGreater(green(pa[..., :3] * (pa[..., 3:] > 128)), 80)       # the eye is in the patch
        a = math.radians(100)                                                    # ... and the pointer
        tx, ty = patch.size[0] / 2 + 15 * 1.3 * math.cos(a), patch.size[1] / 2 + 15 * 1.3 * math.sin(a)
        self.assertGreater(pa[int(ty), int(tx), 3], 128)
        self.assertLess(pa[int(patch.size[1] / 2 - 18 * 1.3), int(patch.size[0] / 2), 3], 40)   # not behind

    def test_overlay_skips_the_start_ring_at_the_player(self):
        plan = R.plan_route(GD, "York", 1, grid=GRID)
        sc = V.build_scene(map_for(plan, plan.trips[0], player=plan.anchor[:2]), V.PathCache(GRID))
        self.assertTrue(sc["from_player"])
        fr = (0, 0, 1920, 1080)
        cb = V.capture_box(fr)
        sq = V.fit_square(fr)
        crop = V.scene_crop(sc, RAD, sq, cb, 330, 1.0)
        hint = V.self_hint(sc, RAD, sq, cb)
        self.assertIsNotNone(hint)
        on = V.overlay_image(sc, crop, 330, RAD, sq, cb, 1.0)
        off = V.overlay_image(sc, crop, 330, RAD, sq, cb, 1.0, dict(V.RV_POLICY, self_icon=False))
        self.assertNotEqual(on.tobytes(), off.tobytes())


@unittest.skipUnless(HAVE_PIL, "Pillow")
class Render(unittest.TestCase):
    def test_frame_size_corners_and_route_pixels(self):
        from PIL import Image
        fr = (0, 0, 1920, 1080)
        cb = V.capture_box(fr)
        mm = Image.new("RGB", (cb[2] - cb[0], cb[3] - cb[1]), (30, 34, 28))
        plan = R.plan_route(GD, "York", 1, grid=GRID)
        sc = V.build_scene(map_for(plan, plan.trips[0], taken=[plan.trips[1][0].p]), V.PathCache(GRID))
        img, crop = V.render_zoom(mm, cb, fr, sc, RAD)
        zr = V.zoom_rect(fr)
        self.assertEqual(img.size, (zr[2] - zr[0], zr[3] - zr[1]))
        self.assertEqual(img.getpixel((0, 0))[3], 0)               # rounded corner
        raw = img.tobytes()
        px = [tuple(raw[i:i + 4]) for i in range(0, len(raw), 4)]
        brand = sum(1 for p in px if abs(p[0] - 105) < 30 and abs(p[1] - 231) < 30 and abs(p[2] - 153) < 30)
        self.assertGreater(brand, 200)                              # the path + stop discs are drawn


if __name__ == "__main__":
    unittest.main()


class AdaptiveRateTests(unittest.TestCase):
    def test_slow_frames_lower_the_rate(self):
        from deadlock_timers.route_view import RV_POLICY
        cost = 0.12                                    # a 4K frame
        interval = max(1.0 / RV_POLICY["hz"], cost / RV_POLICY["max_duty"])
        self.assertGreater(interval, 0.7)              # <= ~15% of the Tk thread
        self.assertAlmostEqual(max(1.0 / RV_POLICY["hz"], 0.02 / RV_POLICY["max_duty"]), 0.2)   # 1080p keeps 5 Hz


class ChainProgressiveTests(unittest.TestCase):
    """player feedback: draw the lines as I proceed - only the next legs, later boxes faint without a line."""
    def test_chain_scene_draws_next_legs_only(self):
        from deadlock_timers.route_view import build_scene, RV_POLICY

        class P:
            def leg(self, a, b):
                return [tuple(a[:2]), tuple(b[:2])], True
        trip = [(i * 300.0, 0.0) for i in range(1, 8)]
        m = {"trip": trip, "mode": "chain", "anchor": (0.0, 0.0, 0.0), "player": (0.0, 0.0), "team": 0}
        sc = build_scene(m, P())
        k = RV_POLICY["chain_draw_legs"]
        self.assertEqual(len(sc["legs"]), k)
        self.assertEqual([s["faint"] for s in sc["stops"]], [i >= k for i in range(len(trip))])
