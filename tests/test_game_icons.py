"""Camp cooldown markers + the game's own icons (game_icons.py, minimap_layer.draw_camps, hud_render.icon).

player feedback 2026-11-29: "Why does a sinner cooldown look like a tier 1?" and "a sinners is a triangle in our
overlay when its supposed to look like the icon in the actual game". Every in-game thing is drawn with
the game's OWN icon, read at runtime from the install (never committed); fallback = the game's shapes
redrawn. Game art is never in the repo: these tests use synthetic icons, plus the real install when
one is present (py.exe on the player's PC).
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from deadlock_timers import game_icons as GI  # noqa: E402

try:
    from PIL import Image, ImageDraw  # noqa: F401
    import numpy as np  # noqa: F401
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

KINDS = ("small", "medium", "large", "sinner")
SQ = (200.0, 200.0, 378.0)          # a 1080p minimap square, own canvas
RAD = 10752.0


class Rec:
    def __init__(self):
        self.rows = []

    def record(self, comp, kind, **d):
        self.rows.append((comp, kind, d))


def camp(rule, rem, period=200.0, x=0.0, y=0.0, warn=20):
    return {"rule": rule, "raw": f"{rule}_1", "x": x, "y": y, "remaining": rem, "warn": warn, "period": period}


def synthetic_icons():
    """Stand-ins with the game's layout (64 px box, glyph centred in 20 x 34) - not game art."""
    out = {}
    for i, rule in enumerate(KINDS + ("mid", "urn")):
        im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        h = {"small": 18, "medium": 26, "large": 34}.get(rule, 24)
        d.rectangle([22, 32 - h // 2, 41, 32 + h // 2], fill=(40 + 30 * i, 200, 255 - 30 * i, 255))
        out[rule] = im
    return out


class NoGameArtInRepo(unittest.TestCase):
    def test_no_game_art_tracked(self):
        try:
            files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        except Exception:
            self.skipTest("git unavailable")
        stems = [fn.replace("_psd.vtex_c", "").replace("_png.vtex_c", "") for fn in GI.ICON_POLICY["files"].values()]
        for line in files.splitlines():
            name = line.rsplit("/", 1)[-1].lower()
            self.assertFalse(name.endswith(".vtex_c"), line)
            self.assertFalse(any(name.startswith(s) for s in stems), f"game art committed: {line}")

    def test_cache_lives_outside_the_package_and_is_ignored(self):
        d = GI.cache_dir(None)
        self.assertNotIn(str(ROOT / "deadlock_timers"), str(d))
        if str(d).startswith(str(ROOT)):                     # Linux dev fallback: <repo>/.cache -> gitignored
            r = subprocess.run(["git", "check-ignore", "-q", str(d / "x.png")], cwd=ROOT)
            self.assertEqual(r.returncode, 0, d)

    def test_every_rule_has_a_registry_entry_or_fallback(self):
        for rule in KINDS + ("mid", "urn", "powerup", "rift", "boxes"):
            self.assertIn(rule, GI.ICON_POLICY["files"])


@unittest.skipUnless(HAVE_PIL, "Pillow")
class LoaderTests(unittest.TestCase):
    def tearDown(self):
        GI.set_icons({})

    def test_no_install_is_a_failure_row_not_a_crash(self):
        log = Rec()
        self.assertEqual(GI.load_icons(vpk_path=Path("/nonexistent/pak01_dir.vpk"), root=tempfile.mkdtemp(), log=log), {})
        self.assertTrue(log.rows)

    def test_cached_pngs_load_without_touching_the_vpk(self):
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td) / "pak01_dir.vpk"
            fake.write_bytes(b"not a vpk")                   # would fail to parse: proves the cache is used
            d = GI.cache_dir(fake, root=td)
            d.mkdir(parents=True)
            for rule, im in synthetic_icons().items():
                if rule in GI.ICON_POLICY["files"]:
                    im.save(d / (GI.ICON_POLICY["files"][rule].replace(".vtex_c", "") + ".png"))
            got = GI.load_icons(vpk_path=fake, root=td, log=Rec())
            self.assertEqual(set(got), set(KINDS + ("mid", "urn")))

    def test_generation_changes_when_icons_change(self):
        g0 = GI.generation()
        GI.set_icons(synthetic_icons())
        self.assertNotEqual(GI.generation(), g0)
        self.assertIsNotNone(GI.fitted("medium", 16))
        GI.set_icons({})
        self.assertIsNone(GI.fitted("medium", 16))

    def test_fitted_keeps_the_family_scale(self):
        GI.set_icons(synthetic_icons())
        hs = [GI.fitted(r, 32).getchannel("A").getbbox() for r in ("small", "medium", "large")]
        heights = [b[3] - b[1] for b in hs]
        self.assertEqual(heights, sorted(heights))           # same crop box: tiers keep the game's sizes
        self.assertLess(heights[0], heights[2])

    def test_control_center_route_whitelists_rules(self):
        from deadlock_timers.control import game_icon_png
        GI.set_icons(synthetic_icons())
        self.assertIsNone(game_icon_png("../../secrets"))
        png = game_icon_png("medium", "32")
        self.assertTrue(png and png.startswith(b"\x89PNG"))


@unittest.skipUnless(HAVE_PIL, "Pillow")
class MarkerTests(unittest.TestCase):
    def setUp(self):
        from deadlock_timers import minimap_layer as M
        self.M = M

    def tearDown(self):
        GI.set_icons({})

    def marker(self, c, s=1.0, bg=(40, 44, 36, 255)):
        M = self.M
        cx, cy, L = SQ
        im = Image.new("RGBA", (int(L + 40), int(L + 40)), bg)
        out = M.draw_camps(im, [c], 0, RAD, SQ, s, int(cx - L / 2 - 20), int(cy - L / 2 - 20))
        x = int(cx - (cx - L / 2 - 20))
        r = int(14 * s)
        return np.asarray(out.crop((x - r, x - r, x + r, x + 2 * r)).convert("RGB")).astype(float)

    def distinct(self):
        pats = {k: self.marker(camp(k, 120, 300)) for k in KINDS}
        for i, a in enumerate(KINDS):
            for b in KINDS[i + 1:]:
                diff = int((np.abs(pats[a] - pats[b]).max(2) > 40).sum())     # clearly different pixels
                self.assertGreaterEqual(diff, 8, f"{a} vs {b} look alike at 1080p ({diff} px differ)")
        return pats

    def test_kinds_are_distinct_with_fallback_glyphs(self):
        GI.set_icons({})
        self.distinct()
        hs = []
        for k in ("small", "medium", "large"):
            a = np.asarray(self.M.fallback_icon(k, 84, (200, 200, 200)).getchannel("A"))
            ys = np.nonzero(a.max(1) > 60)[0]
            hs.append(ys.max() - ys.min())
        self.assertLess(hs[0], hs[1])
        self.assertLess(hs[1], hs[2])                       # tiers grow like the game's (bars add height)

    def test_kinds_are_distinct_with_game_icons(self):
        GI.set_icons(synthetic_icons())
        self.distinct()

    def test_real_install_icons_are_distinct(self):
        icons = GI.load_icons(log=Rec())
        if not all(k in icons for k in KINDS):
            self.skipTest("no Deadlock install here")
        GI.set_icons(icons)
        self.distinct()

    def test_sinner_has_its_own_silhouette(self):
        GI.set_icons({})
        sq = self.marker(camp("sinner", 120, 300))
        rd = self.marker(camp("small", 120, 300))
        r = 14
        # dial corner region (outside a disc, inside the rounded square): dark only for Sinner's plate
        corner = (slice(r - 6, r - 4), slice(r - 6, r - 4))
        self.assertLess(sq[corner].mean(), rd[corner].mean() - 5)

    def test_wipe_fraction(self):
        M = self.M
        self.assertAlmostEqual(M.wipe_fraction(camp("medium", 150, 200)), 0.25)
        self.assertEqual(M.wipe_fraction(camp("medium", 300, 200)), 0.0)
        self.assertEqual(M.wipe_fraction(camp("medium", -1, 200)), 1.0)
        self.assertIsNone(M.wipe_fraction(dict(camp("medium", 50), period=None)))

    def test_dial_fills_as_respawn_approaches(self):
        GI.set_icons({})
        lit = []
        for rem in (190, 140, 90, 61):
            p = self.marker(camp("medium", rem, 200), s=2.0)
            lit.append((p.mean(2) > 120).sum())
        self.assertEqual(lit, sorted(lit), lit)
        self.assertGreater(lit[-1], lit[0] * 1.5)

    def test_digits_only_inside_the_last_minute(self):
        M = self.M
        self.assertFalse(M.show_text(camp("small", 75), "wait"))
        self.assertTrue(M.show_text(camp("small", 45), "wait"))
        self.assertTrue(M.show_text(camp("small", 15), "warn"))
        self.assertFalse(M.show_text(camp("small", -1), "flash"))

    def test_ring_only_state_rerenders_on_wipe_steps_not_seconds(self):
        M = self.M
        a = M.camps_sig([camp("medium", 145.0, 290)])
        b = M.camps_sig([camp("medium", 144.0, 290)])
        self.assertEqual(a, b)                               # 1 s of a 290 s dial < one 3 deg step
        c = M.camps_sig([camp("medium", 45.0, 290)])
        d = M.camps_sig([camp("medium", 44.0, 290)])
        self.assertNotEqual(c, d)                            # digits: 1 Hz
        GI.set_icons({})
        self.assertNotEqual(M.camps_sig([camp("medium", 45.0, 290)]), c)   # icon set changed -> re-render

    def test_band_selection(self):
        M = self.M
        cases = {300: "far", 61: "far", 60: "soon", 21: "soon", 20: "warn", 0.5: "warn", 0: "flash", -1.9: "flash"}
        for rem, band in cases.items():
            self.assertEqual(M.camp_band(camp("medium", rem)), band, rem)
        self.assertIsNone(M.camp_band(camp("medium", -2.5)))
        self.assertEqual([M.camp_state(camp("medium", r)) for r in (90, 45, 10, -1)], ["wait", "wait", "warn", "flash"])
        rgb = M.MM_POLICY["band_rgb"]
        self.assertTrue(all(r[1] >= r[0] - 70 for r in rgb.values()), rgb)   # no red band (red = a problem)

    def band_hue(self, rem, quiet=False, rule="medium"):
        """Mean colour of the dial rim (top 12 o'clock area, which is filled once the dial passes 50 %)."""
        GI.set_icons({})
        c = dict(camp(rule, rem, 200), quiet=quiet)
        px = self.marker(c, s=3.0)
        return px

    def test_dial_colour_follows_the_band_and_icon_stays(self):
        far, soon, warn = (self.band_hue(r) for r in (90, 45, 12))
        def warmth(px):                                   # yellow / amber: R+G high vs B
            lit = px[(px.sum(2) > 330)]
            return (lit[:, 0] + lit[:, 1] - 2 * lit[:, 2]).mean() if len(lit) else 0
        self.assertGreater(warmth(soon), warmth(far) + 20)    # cream -> yellow
        self.assertGreater(warmth(warn), warmth(far) + 20)    # amber

    def test_quiet_camp_never_glows_or_flashes(self):
        loud = self.band_hue(10, quiet=False)
        quiet = self.band_hue(10, quiet=True)
        r = loud.shape[1] // 2
        self.assertGreater(loud.sum(), quiet.sum())             # glow ring + crisp ring missing when quiet
        fl, fq = self.band_hue(-0.5, quiet=False), self.band_hue(-0.5, quiet=True)
        self.assertGreater(fl.sum(), fq.sum())                  # no spawn flash when quiet

    def test_marker_sits_on_the_game_icon_spot(self):
        """The game icon centre = minimap_square projection + MM_POLICY camp_dx/dy (measured on 31
        camps: median 0,0 px against the live icons)."""
        GI.set_icons(synthetic_icons())
        M = self.M
        pol = dict(M.MM_POLICY, camp_ink=(0, 0, 0, 0), camp_wipe_a=0, camp_rim_a=0, camp_track_a=0,
                   camp_wait_icon_a=1.0, camp_wait_sat=1.0)
        cx, cy, L = SQ
        left, top = int(cx - L / 2 - 20), int(cy - L / 2 - 20)
        im = Image.new("RGBA", (int(L + 40), int(L + 40)), (0, 0, 0, 0))
        out = M.draw_camps(im, [camp("medium", 120, 300)], 0, RAD, SQ, 1.0, left, top, pol)
        a = np.asarray(out.getchannel("A"))
        ys, xs = np.nonzero(a > 100)
        gx = (xs.min() + xs.max() + 1) / 2 + left
        gy = (ys.min() + ys.max() + 1) / 2 + top
        self.assertAlmostEqual(gx, cx + pol["camp_dx"], delta=0.8)
        self.assertAlmostEqual(gy, cy + pol["camp_dy"], delta=0.8)


@unittest.skipUnless(HAVE_PIL, "Pillow")
class CardIconTests(unittest.TestCase):
    def tearDown(self):
        GI.set_icons({})

    def test_card_row_uses_the_game_icon_when_available(self):
        from deadlock_timers.hud_render import Painter, icon
        GI.set_icons(synthetic_icons())
        p = Painter(20, 20, 1.0)
        icon(p, "sinner", 10, 10, (169, 161, 144, 255))
        px = np.asarray(p.im)
        col = synthetic_icons()["sinner"].getpixel((32, 32))[:3]
        hit = (np.abs(px[..., :3].astype(int) - col).sum(2) < 30) & (px[..., 3] > 200)
        self.assertGreater(hit.sum(), 20)

    def test_card_fallback_sinner_is_not_a_tier_triangle(self):
        from deadlock_timers.hud_render import Painter, icon
        GI.set_icons({})
        shots = {}
        for r in ("small", "sinner"):
            p = Painter(20, 20, 1.0)
            icon(p, r, 10, 10, (255, 255, 255, 255))
            shots[r] = np.asarray(p.im.getchannel("A")).astype(float)
        self.assertGreater(np.abs(shots["small"] - shots["sinner"]).mean(), 20)


if __name__ == "__main__":
    unittest.main()
