"""Real in-game shop screenshots (the player's first match with the shop view, Vindicta, 2026-11-28).

Fixtures: tests/fixtures/shop/*.jpg - full 1920x1080 frames saved by the detector's CalibSaver (they include
the old build's own ring + card, the hover tooltips and the game's "OWNED" stamps, i.e. the hard cases).
Expected ring centres were measured on the frames (the shop's card grid: 82 x 120 px pitch @1080p).

The item art is the game's own (cached by detect.assets in %LOCALAPPDATA%); these tests use the real user
cache even when LOCALAPPDATA points at a temp dir, and skip when it is absent (no network in tests).
"""
import os
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from deadlock_timers.detect import MatchDetector, ImageSource  # noqa: E402
from deadlock_timers.shop_layer import render_rings, shop_rings  # noqa: E402

try:
    from PIL import Image
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

FIX = Path(__file__).resolve().parent / "fixtures" / "shop"
ART_ROOT = Path(os.environ.get("USERPROFILE", "")) / "AppData" / "Local" / "deadlock-timers"

# frame -> (match time, my items (inventory), {target: expected ring centre (x, y) client px | None = must NOT
# be found (owned: greyed "OWNED" card)})
FRAMES = {
    "w_0151_rr_owned": ("1:51", ["Rapid Rounds"],
                        {"Swift Striker": (1315, 374), "Rapid Rounds": None, "Close Quarters": (747, 242)}),
    "w_0059_rr_owned_sell_tooltip": ("0:59", ["Rapid Rounds"],
                                     {"Swift Striker": (1319, 372), "Alchemical Fire": (749, 606),
                                      "Rapid Rounds": None}),
    "w_0435_alchfire_hover_ring": ("4:35", ["Rapid Rounds"],
                                   {"Alchemical Fire": (749, 604), "Kinetic Dash": (1481, 134),
                                    "Rapid Rounds": None}),
    "w_0757_swift_hover_ring": ("7:57", ["Rapid Rounds", "Alchemical Fire"],
                                {"Swift Striker": (1319, 372), "Burst Fire": (1077, 606),
                                 "Toxic Bullets": (995, 846), "Alchemical Fire": None, "Rapid Rounds": None}),
}


class NullLog:
    def __init__(self):
        self.rows = []

    def record(self, *a, **k):
        self.rows.append((a, k))


def _env():
    from deadlock_timers.detect.assets import load_item_index
    from deadlock_timers.routes import load_gamedata
    gd = load_gamedata()
    root = ART_ROOT / "items"
    if not root.exists() or not any(root.glob("items-*")):
        return gd, None
    return gd, load_item_index(root=ART_ROOT, client_version=gd.get("client_version")) or None


@unittest.skipUnless(sys.platform == "win32" and HAVE_PIL and FIX.exists(), "Windows + Pillow + fixtures")
class RealShopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gd, cls.idx = _env()
        if not cls.idx:
            raise unittest.SkipTest("game item art not cached")
        cls.meta = {e["name"]: e for e in cls.idx}

    def _det(self, name):
        im = Image.open(FIX / f"{name}.jpg").convert("RGB")
        d = MatchDetector(log=NullLog(), gamedata=self.gd, source=ImageSource(im), clock=lambda: 0.0,
                          item_index=self.idx, calib_dir=None)
        d._calib_default = False
        return d, im

    def test_shop_open_on_weapon_tab(self):
        """The active (tall) weapon tab was cut in half by tab-coloured tooltips/paper -> 'other' -> no search."""
        for name in FRAMES:
            d, _ = self._det(name)
            d.shop_tick()
            st = d.shop_tick()
            self.assertTrue(st["open"], name)
            self.assertEqual(st["tab"], "weapon", name)
            t = st["tabs"]["weapon"]
            self.assertGreater(t[3] - t[1], 180, name)

    def test_rings_land_on_the_cards(self):
        for name, (_t, _inv, want) in FRAMES.items():
            names = list(want)
            for i in range(0, len(names), 3):
                d, _ = self._det(name)
                d.set_shop_targets([{"name": n, "slot": self.meta[n]["slot"], "tier": self.meta[n]["tier"]}
                                    for n in names[i:i + 3]])
                d.shop_tick()
                st = d.shop_tick()
                for n in names[i:i + 3]:
                    hit = st["found"].get(n)
                    if want[n] is None:
                        self.assertIsNone(hit, f"{name}: owned {n} must not be ringed")
                        continue
                    self.assertIsNotNone(hit, f"{name}: {n} not found")
                    b = hit["box"]
                    self.assertAlmostEqual((b[0] + b[2]) / 2, want[n][0], delta=10, msg=f"{name} {n}")
                    self.assertAlmostEqual((b[1] + b[3]) / 2, want[n][1], delta=10, msg=f"{name} {n}")
                    self.assertGreater(b[2] - b[0], 60)

    def test_found_card_stays_ringed_while_hidden(self):
        """Hover tooltip / own ring over a found card: it stays found until the tab changes."""
        d, im = self._det("w_0151_rr_owned")
        d.set_shop_targets([{"name": "Swift Striker", "slot": "weapon", "tier": 2}])
        d.shop_tick()
        st = d.shop_tick()
        box = st["found"]["Swift Striker"]["box"]
        hidden = im.copy()
        hidden.paste((60, 40, 20), tuple(int(v) for v in box))          # something drawn over the card
        d._source = ImageSource(hidden)
        d._shop_icons_at = -1e18
        st = d.shop_tick()
        self.assertEqual(st["found"]["Swift Striker"]["box"], box)
        self.assertTrue(st["found"]["Swift Striker"].get("sticky"))

    def test_inventory_read_while_shop_open(self):
        """With the shop open the inventory sits 40 px higher: it used to read as empty slots, so the plan
        recommended Rapid Rounds while it was owned (0:59)."""
        for name, (_t, inv, _w) in FRAMES.items():
            d, im = self._det(name)
            d.shop_tick()
            d.shop_tick()
            d._ensure_items()
            for _ in range(2):
                d._read_items(d._source, (0, 0) + im.size)
            self.assertEqual(sorted(x for x in d.item_slots if x), sorted(inv), name)

    def test_preview_images(self):
        """Renders the rings the overlay would draw on each frame (DT_SHOP_PREVIEW=dir saves them)."""
        out = os.environ.get("DT_SHOP_PREVIEW")
        for name, (_t, _inv, want) in FRAMES.items():
            picks = [{"name": n, "slot": self.meta[n]["slot"], "tier": self.meta[n]["tier"]}
                     for n, v in want.items() if v is not None][:3]
            d, im = self._det(name)
            d.set_shop_targets(picks)
            d.shop_tick()
            st = d.shop_tick()
            rings = shop_rings(st, picks)
            self.assertEqual([r["n"] for r in rings], list(range(1, len(picks) + 1)), name)
            r = render_rings(rings, im.size, 1.0)
            self.assertIsNotNone(r)
            if out:
                img, (x, y) = r
                base = im.convert("RGBA")
                base.alpha_composite(img, (x, y))
                Path(out).mkdir(parents=True, exist_ok=True)
                base.convert("RGB").save(Path(out) / f"{name}_rings.jpg", quality=85)


if __name__ == "__main__":
    unittest.main()
