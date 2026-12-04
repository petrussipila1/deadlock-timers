"""Shop view: detector (tabs by colour, hysteresis, calibration capture), ring geometry, item search.

Synthetic frames are built from the Panorama geometry (detect/shop.py) and the tab colours measured
on the game's own tab textures. Real calibration screenshots (Windows, %LOCALAPPDATA%) are used as
NEGATIVES - none of them shows the shop - and, when the game is installed, a positive is composed
from the game's own shop textures over a real frame.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

from deadlock_timers.detect import MatchDetector, shop as S
from deadlock_timers.detect.policy import DETECT_POLICY as P
from deadlock_timers.shop_layer import shop_rings

try:
    from PIL import Image
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

CALIB = Path(os.environ.get("LOCALAPPDATA", "")) / "deadlock-timers" / "calib"
TAB_RGB = {"favorites": (110, 161, 165), "recommended": (222, 105, 72), "all": (175, 175, 170),
           "weapon": (217, 171, 18), "spirit": (174, 118, 182), "vitality": (164, 203, 60)}


def synth_shop(w=1920, h=1080, active="weapon", drop=(), order=S.TABS, seed=0):
    """Dark veil + beige catalogue + the tab column where the CSS puts it. -> (uint8 HxWx3, tab rects)."""
    rng = np.random.default_rng(seed)
    a = rng.integers(0, 30, (h, w, 3)).astype(np.uint8)                  # veil over a blurred world
    lay = S.shop_layout(w, h)
    l0, t0, r0, b0 = (int(v) for v in lay["lists"])
    a[t0:b0, l0:r0] = (146, 127, 100)                                     # paper
    rects = {}
    y = lay["tab_col"][1]
    s = h / 1080
    for name in order:
        hh = (200 if name == active else 75) * s
        x0, x1 = int(lay["tab_col"][0]), int(lay["tab_col"][0] + (60 if name in ("weapon", "spirit", "vitality") else 70) * s)
        if name not in drop:
            a[int(y):int(y + hh), x0:x1] = TAB_RGB[name]
            a[int(y + hh * 0.35):int(y + hh * 0.65), x0 + int(18 * s):x1 - int(18 * s)] = (40, 30, 30)   # icon
            rects[name] = (x0, int(y), x1, int(y + hh))
        y += hh + 8 * s
    return a, rects


class ArraySource:
    def __init__(self, arr):
        self.arr = arr

    def rect(self):
        return (0, 0, self.arr.shape[1], self.arr.shape[0])

    def foreground(self):
        return True

    def grab(self, box):
        l, t, r, b = (int(v) for v in box)
        return FakeImg(self.arr[t:b, l:r])


class FakeImg(np.ndarray):
    def __new__(cls, a):
        return np.asarray(a).view(cls)

    def save(self, path):
        Path(path).write_bytes(b"PNG?")


class NullLog:
    def __init__(self):
        self.rows = []

    def record(self, *a, **k):
        self.rows.append((a, k))


def detector(arr, calib_dir=None, log=None):
    gd = {"lane_paths": {}, "map_radius": 10752, "items": [], "camps": [], "timers": {}, "rifts": []}
    d = MatchDetector(log=log or NullLog(), gamedata=gd, source=ArraySource(arr), clock=lambda: 0.0,
                      calib_dir=calib_dir)
    d.calib = None if calib_dir is None else d.calib
    d._calib_default = False
    return d


class GeometryTests(unittest.TestCase):
    def test_layout_inside_screen_for_common_resolutions(self):
        for w, h in ((1920, 1080), (2560, 1440), (3840, 2160), (1680, 1050), (2560, 1080), (3440, 1440),
                     (1280, 720)):
            lay = S.shop_layout(w, h)
            l, t, r, b = lay["main"]
            self.assertGreaterEqual(l, 0, (w, h))
            self.assertLessEqual(r, w, (w, h))
            self.assertLessEqual(b, h, (w, h))
        lay = S.shop_layout(1920, 1080)
        self.assertAlmostEqual(lay["main"][0], 635.4, delta=1)               # (1920 - 2050.8) / 2 + 1900.8 - 1200

    def test_tier_boxes_follow_css_rows(self):
        lay = S.shop_layout(1920, 1080)
        b1 = S.tier_box(lay, "weapon", 1, 7)
        b3 = S.tier_box(lay, "weapon", 3, 19)
        self.assertLess(b1[1], b3[1])                                        # tier 3 below tier 1
        self.assertIsNone(S.tier_box(lay, "weapon", 5, 3))
        self.assertGreater(b3[2] - b3[0], 600)                               # 600 wide + padding


class TabDetectionTests(unittest.TestCase):
    def test_finds_tabs_and_active_tab(self):
        for res in ((1920, 1080), (2560, 1440), (1680, 1050), (3440, 1440)):
            a, rects = synth_shop(*res, active="spirit")
            s = res[1] / 1080
            tabs = S.find_tabs(a, s)
            score, active = S.score_tabs(tabs, s)
            self.assertEqual(score, 1.0, res)
            self.assertEqual(active, "spirit", res)
            for k in ("weapon", "vitality"):
                for got, want in zip(tabs[k], rects[k]):
                    self.assertAlmostEqual(got, want, delta=3 * s, msg=(res, k))

    def test_partial_wrong_order_and_noise(self):
        a, _ = synth_shop(drop=("favorites", "spirit"))
        self.assertEqual(S.score_tabs(S.find_tabs(a, 1.0), 1.0)[0], 0.5)    # ambiguous band
        order = ("vitality", "spirit", "weapon", "favorites", "all", "recommended")
        a, _ = synth_shop(order=order)
        self.assertEqual(S.score_tabs(S.find_tabs(a, 1.0), 1.0)[0], 0.0)    # not the game's order
        noise = np.random.default_rng(3).integers(0, 255, (1080, 600, 3)).astype(np.uint8)
        self.assertEqual(S.score_tabs(S.find_tabs(noise, 1.0), 1.0)[0], 0.0)

    def test_thin_amber_ring_is_not_a_tab(self):
        a = np.zeros((1080, 600, 3), np.uint8)
        a[200:300, 100:103] = (242, 181, 68)                                 # our own ring's stroke
        a[200:300, 170:173] = (242, 181, 68)
        a[200:203, 100:173] = (242, 181, 68)
        self.assertNotIn("weapon", S.find_tabs(a, 1.0))

    def test_subsampled_strip_matches_full(self):
        a, rects = synth_shop()
        tabs = S.find_tabs(a[::3, ::3], 1.0, step=3)
        self.assertEqual(S.score_tabs(tabs, 1.0)[0], 1.0)
        self.assertAlmostEqual(tabs["weapon"][1], rects["weapon"][1], delta=4)

    def test_hysteresis(self):
        tr = S.ShopTracker()
        self.assertEqual(tr.observe(1.0, "weapon"), [])
        self.assertEqual(tr.observe(1.0, "weapon"), ["opened"])
        self.assertTrue(tr.open)
        self.assertEqual(tr.tab, "weapon")
        self.assertEqual(tr.observe(0.0, None), [])                         # one bad read: still open
        self.assertTrue(tr.open)
        self.assertEqual(tr.observe(0.0, None), ["closed"])
        self.assertEqual(tr.observe(0.5, None), ["ambiguous"])


class DetectorShopTests(unittest.TestCase):
    def test_shop_tick_opens_closes_and_saves_calibration(self):
        a, rects = synth_shop(active="weapon")
        with tempfile.TemporaryDirectory() as td:
            log = NullLog()
            d = detector(a, calib_dir=td, log=log)
            d.shop_tick()
            st = d.shop_tick()
            self.assertTrue(st["open"])
            self.assertEqual(st["tab"], "weapon")
            self.assertTrue(d.state()["shop"]["open"])
            saved = sorted(Path(td).glob("*_shop-first_open.json"))
            self.assertEqual(len(saved), 1)
            meta = json.loads(saved[0].read_text())
            self.assertEqual(meta["score"], 1.0)
            d._source = ArraySource(np.zeros_like(a))
            d.shop_tick()
            self.assertFalse(d.shop_tick()["open"])
            self.assertTrue(any(r[0][1] == "shop_opened" for r in log.rows))

    def test_ambiguous_reads_are_saved_rate_limited(self):
        a, _ = synth_shop(drop=("favorites", "spirit"))
        with tempfile.TemporaryDirectory() as td:
            t = [0.0]
            d = detector(a, calib_dir=td)
            d.calib.clock = lambda: t[0]
            for i in range(20):
                t[0] = i * 5.0
                d.shop_tick()
            self.assertFalse(d.state()["shop"]["open"])
            n = len(list(Path(td).glob("*_shop-ambiguous.png")))
            self.assertEqual(n, 2)                                            # every 60 s over 95 s

    def test_not_foreground_is_closed(self):
        a, _ = synth_shop()
        d = detector(a)
        d._source.foreground = lambda: False
        self.assertFalse(d.shop_tick()["open"])


class RingTests(unittest.TestCase):
    def test_item_ring_when_found_tab_ring_otherwise(self):
        shop = {"open": True, "tab": "weapon", "tabs": {"weapon": [635, 269, 695, 469], "spirit": [635, 477, 695, 552]},
                "found": {"Close Quarters": {"box": [700, 180, 760, 240], "score": 0.8}}}
        picks = [{"name": "Close Quarters", "slot": "weapon"}, {"name": "Mystic Burst", "slot": "spirit"},
                 {"name": "Extra Health", "slot": "vitality"}]
        rings = shop_rings(shop, picks)
        self.assertEqual([(r["n"], r["kind"]) for r in rings], [(1, "item"), (2, "tab")])
        self.assertEqual(rings[1]["box"], [635, 477, 695, 552])            # vitality tab not found: no guess
        shop["found"] = {}
        self.assertEqual([r["kind"] for r in shop_rings(shop, picks[:1])], [])   # own tab open, card unseen
        self.assertEqual(shop_rings({"open": False}, picks), [])

    @unittest.skipUnless(HAVE_PIL, "needs Pillow")
    def test_render_places_ring_around_box(self):
        from deadlock_timers.shop_layer import render_rings
        img, (x, y) = render_rings([{"n": 1, "kind": "item", "box": [700, 180, 760, 240], "name": "x"}],
                                   (1920, 1080), 1.0)
        a = np.asarray(img)
        ys, xs = np.nonzero(a[..., 3] > 200)
        self.assertLess(x + xs.min(), 700)
        self.assertGreater(x + xs.max(), 760)
        self.assertLess(y + ys.min(), 180)
        self.assertGreater(y + ys.max(), 240)
        self.assertEqual(a[a.shape[0] // 2, a.shape[1] // 2, 3], 0)          # transparent inside: the card shows


@unittest.skipUnless(HAVE_PIL, "needs Pillow")
class IconSearchTests(unittest.TestCase):
    def test_locates_art_among_distractors(self):
        rng = np.random.default_rng(1)
        arts = [Image.fromarray(rng.integers(0, 255, (24, 24, 3)).astype(np.uint8)).resize((64, 64)).convert("RGBA")
                for _ in range(6)]
        region = Image.new("RGB", (520, 300), (146, 127, 100))
        spots = [(20 + 82 * i, 40) for i in range(6)]
        for art, xy in zip(arts, spots):
            region.paste(art.resize((30, 30)), xy)
        target = 4
        hit = S.locate_icon(region, arts[target], (26, 30, 34))
        self.assertIsNotNone(hit)
        x, y, n, sc, margin = hit
        self.assertEqual(n, 30)
        self.assertAlmostEqual(x, spots[target][0], delta=1)
        self.assertAlmostEqual(y, spots[target][1], delta=1)
        self.assertGreater(sc, 0.9)
        self.assertGreater(margin, 0.2)


@unittest.skipUnless(sys.platform == "win32" and HAVE_PIL and CALIB.exists(), "Windows + calib screenshots")
class RealFrameTests(unittest.TestCase):
    def _frames(self):
        return sorted(p for p in CALIB.glob("*.png") if "_shop" not in p.name and p.name.endswith(("_full.png",
                                                                                                    "_detect.png")))

    def test_real_frames_without_shop_stay_closed(self):
        frames = self._frames()
        self.assertTrue(frames)
        for f in frames:
            a = np.asarray(Image.open(f).convert("RGB"))
            d = detector(a)
            for _ in range(3):
                st = d.shop_tick()
            self.assertFalse(st["open"], f.name)
            self.assertLess(d.shop.score, P["shop_ambiguous"][0], f.name)

    def test_composed_shop_from_game_textures(self):
        """Game's own shop textures (tabs + weapon catalogue) composed at the CSS geometry over a real frame."""
        from deadlock_timers.detect.assets import Vpk, game_vpk_path, vtex_to_rgba
        vp = game_vpk_path()
        if not vp or not Path(vp).exists():
            self.skipTest("game not installed")
        v = Vpk(vp, "panorama/images/shop/catalog/")

        def tex(n):
            w, h, px = vtex_to_rgba(v.read(f"panorama/images/shop/catalog/{n}.vtex_c"))
            return Image.frombytes("RGBA", (w, h), bytes(px))
        base = Image.open(self._frames()[-1]).convert("RGBA")
        veil = Image.new("RGBA", base.size, (7, 11, 11, 232))
        base.alpha_composite(veil)
        lay = S.shop_layout(*base.size)
        l0, t0, r0, b0 = (int(x) for x in lay["lists"])
        base.alpha_composite(tex("catalog_shop_bg_weapon_psd").resize((r0 - l0, b0 - t0)), (l0, t0))
        y = int(lay["tab_col"][1])
        x0 = int(lay["tab_col"][0])
        for name, t in (("favorites", "catalog_shop_tab_builds_sm_psd"), ("recommended", None), ("all", None),
                        ("weapon", "catalog_shop_tab_weapon_sm_psd"), ("spirit", "catalog_shop_tab_spirit_sm_psd"),
                        ("vitality", "catalog_shop_tab_vitality_sm_psd")):
            hh = 200 if name == "weapon" else 75
            if t:
                base.alpha_composite(tex(t).resize((60, hh)), (x0, y))
            y += hh + 8
        # tier-1 weapon cards with the game's own item art, on the CSS card grid
        from deadlock_timers.detect.assets import load_item_index
        from deadlock_timers.routes import load_gamedata
        gd = load_gamedata()
        idx = load_item_index(client_version=gd.get("client_version"))
        t1 = [e for e in idx if e.get("slot") == "weapon" and e.get("tier") == 1][:7]
        if len(t1) < 5:
            self.skipTest("item art not cached")
        lx = lay["lists"][0] + 12 + 44 + 11 + 3
        ly = lay["lists"][1] + 120 + 44 + 22
        spots = {}
        for i, e in enumerate(t1):
            x, y = int(lx + (i % 5) * 82), int(ly + (i // 5) * 120)
            base.alpha_composite(Image.new("RGBA", (76, 114), (205, 190, 160, 255)), (x, y))
            base.alpha_composite(Image.open(e["img"]).convert("RGBA").resize((64, 64)), (x + 6, y + 8))
            spots[e["name"]] = (x + 6 + 32, y + 8 + 32)
        d = detector(np.asarray(base.convert("RGB")))
        d.gd = gd
        d._item_index = idx
        target = t1[3]["name"]
        d.set_shop_targets([{"name": target, "slot": "weapon", "tier": 1}])
        d.shop_tick()
        st = d.shop_tick()
        self.assertTrue(st["open"], d.shop.score)
        self.assertEqual(st["tab"], "weapon")
        self.assertIn(target, st["found"], st)
        b = st["found"][target]["box"]
        self.assertAlmostEqual((b[0] + b[2]) / 2, spots[target][0], delta=8)
        self.assertAlmostEqual((b[1] + b[3]) / 2, spots[target][1], delta=8)
        rings = shop_rings(dict(st, picks=None), [{"name": target, "slot": "weapon"},
                                                  {"name": "Mystic Burst", "slot": "spirit"}])
        self.assertEqual([(r["n"], r["kind"]) for r in rings], [(1, "item"), (2, "tab")])


if __name__ == "__main__":
    unittest.main()
